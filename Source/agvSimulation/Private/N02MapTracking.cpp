#include "N02MapTracking.h"

#include "../AGVRobot.h"
#include "../WarehouseMapLoader.h"
#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "RiskMapManager.h"
#if WITH_DEV_AUTOMATION_TESTS
#include "Misc/AutomationTest.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#endif

namespace N02Tracking
{
bool Enabled()
{
    static const bool bEnabled = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_MAP_TRACKING")) == TEXT("1");
    return bEnabled;
}

struct FFix
{
    FString Node;
    FString Source;
    double X = 0;
    double Y = 0;
    TOptional<float> Yaw;
    double Deadline = 0;
};

static bool Number(const FJsonObject& Object, const TCHAR* Key, double Min, double Max, double& Value)
{
    return Object.HasTypedField<EJson::Number>(Key) && Object.TryGetNumberField(Key, Value) &&
        FMath::IsFinite(Value) && Value >= Min && Value <= Max;
}

static bool ReadFixes(const TSharedPtr<FJsonObject>& Data, double UnixNow, double Now,
    TMap<FString, FFix>& Out, FString& State)
{
    Out.Reset();
    State.Reset();
    const TSharedPtr<FJsonObject>* Map = nullptr;
    const TArray<TSharedPtr<FJsonValue>>* Robots = nullptr;
    FString MapId;
    if (!Data || !Data->TryGetObjectField(TEXT("tracking"), Map) || !Map || !Map->IsValid() ||
        !(*Map)->TryGetStringField(TEXT("map_id"), MapId) || !MapId.Equals(TEXT("warehouse_01"), ESearchCase::CaseSensitive) ||
        !(*Map)->TryGetStringField(TEXT("state"), State) || !State.Equals(TEXT("live"), ESearchCase::CaseSensitive) ||
        !(*Map)->TryGetArrayField(TEXT("robots"), Robots) || Robots->IsEmpty() || Robots->Num() > 2)
    {
        return false;
    }

    TSet<FString> Seen;
    TMap<FString, FFix> Parsed;
    for (const auto& Item : *Robots)
    {
        if (!Item || Item->Type != EJson::Object) return false;
        const auto Robot = Item->AsObject();
        FString Id;
        FFix Fix;
        double Captured;
        if (!Robot || !Robot->TryGetStringField(TEXT("agv_id"), Id) ||
            (!Id.Equals(TEXT("AGV_01"), ESearchCase::CaseSensitive) &&
             !Id.Equals(TEXT("AGV_02"), ESearchCase::CaseSensitive)) || Seen.Contains(Id) ||
            !Robot->TryGetStringField(TEXT("current_node"), Fix.Node) || Fix.Node.Len() != 3 ||
            !Robot->TryGetStringField(TEXT("source"), Fix.Source) ||
            (!Fix.Source.Equals(TEXT("node"), ESearchCase::CaseSensitive) &&
             !Fix.Source.Equals(TEXT("patch"), ESearchCase::CaseSensitive) &&
             !Fix.Source.Equals(TEXT("pose"), ESearchCase::CaseSensitive)) ||
            !Number(*Robot, TEXT("x"), 0, 1.982, Fix.X) || !Number(*Robot, TEXT("y"), 0, 1.016, Fix.Y) ||
            !Number(*Robot, TEXT("captured_at"), 0, 1.e11, Captured))
        {
            return false;
        }
        Seen.Add(Id);
        if (!Robot->HasTypedField<EJson::Null>(TEXT("yaw")))
        {
            double Yaw;
            if (!Number(*Robot, TEXT("yaw"), -180, 180, Yaw)) return false;
            Fix.Yaw = static_cast<float>(Yaw);
        }
        // The loopback server timestamps each Jetson report on receipt.
        // Repeated WS snapshots must not renew an old robot's lifetime.
        const double Age = UnixNow - Captured;
        if (Age < -0.25 || Age >= 1.2) continue;
        Fix.Deadline = Now + 1.2 - FMath::Max(0.0, Age);
        Parsed.Add(Id, MoveTemp(Fix));
    }
    Out = MoveTemp(Parsed);
    return true;
}

static void Hide(AAGVRobot* Actor)
{
    if (Actor->IsHidden()) return;
    Actor->SetActorHiddenInGame(true);
    Actor->ResetExternalPoseInitialization();
}

static bool MatchesMap(const AWarehouseMapLoader* Loader, const AAGVRobot* Actor, const FFix& Fix)
{
    if (!Loader || !Loader->bLoadedWarehouse01Meters || !Actor->IsRecoveryPoseValid() ||
        !FMath::IsNearlyEqual(Loader->MapScale * 100.f, Actor->GetExternalPositionScale(), 0.01f)) return false;
    const FWarehouseNode* Node = Loader->Nodes.FindByPredicate([&](const FWarehouseNode& Entry)
    {
        return Entry.Id.Equals(Fix.Node, ESearchCase::CaseSensitive);
    });
    if (!Node || Node->Position.ContainsNaN()) return false;
    if (Fix.Source == TEXT("pose")) return true;
    const double Scale = Actor->GetExternalPositionScale();
    return FMath::Abs(Node->Position.X / Scale - Fix.X) <= 0.001 &&
           FMath::Abs(Node->Position.Y / Scale - Fix.Y) <= 0.001;
}

FString Present(UWorld* World, const TSharedPtr<FJsonObject>& Data, TMap<FString, double>& Deadlines)
{
    Deadlines.Reset();
    const double UnixNow = (FDateTime::UtcNow() - FDateTime(1970, 1, 1)).GetTotalSeconds();
    TMap<FString, FFix> Fixes;
    FString State;
    const bool bValid = ReadFixes(Data, UnixNow, FPlatformTime::Seconds(), Fixes, State);
    AWarehouseMapLoader* Loader = nullptr;
    for (TActorIterator<AWarehouseMapLoader> It(World); It; ++It)
    {
        if (Loader) { Loader = nullptr; break; }
        Loader = *It;
    }
    TArray<AAGVRobot*> Actors;
    TMap<FString, int32> Counts;
    for (TActorIterator<AAGVRobot> It(World); It; ++It)
    {
        Actors.Add(*It);
        ++Counts.FindOrAdd(It->GetAGVId());
    }

    FString Labels;
    for (AAGVRobot* Actor : Actors)
    {
        const FString Id = Actor->GetAGVId();
        const FFix* Fix = Fixes.Find(Id);
        if (!Fix || Counts[Id] != 1 || !MatchesMap(Loader, Actor, *Fix))
        {
            Hide(Actor);
            continue;
        }
        Actor->ApplyMapObservation(static_cast<float>(Fix->X), static_cast<float>(Fix->Y),
            Fix->Yaw, Fix->Source != TEXT("pose"));
        Actor->SetActorHiddenInGame(false);
        Deadlines.Add(Id, Fix->Deadline);
        const TCHAR* Kind = Fix->Source == TEXT("pose") ? TEXT("경로 추정") :
            Fix->Source == TEXT("patch") ? TEXT("색 패치") : TEXT("최근 노드");
        Labels += FString::Printf(TEXT("   %s  %s · %s%s"), *Id, *Fix->Node, Kind,
            Fix->Yaw.IsSet() ? TEXT("") : TEXT(" · 방향 미확인"));
    }
    for (TActorIterator<ARiskMapManager> It(World); It; ++It)
    {
        It->RobotPoses.Reset();
        for (const auto& Pair : Deadlines)
        {
            const FFix& Fix = Fixes[Pair.Key];
            FRiskMapRobotPose& Pin = It->RobotPoses.Add(Pair.Key);
            Pin.Position = FVector2D(Fix.X, Fix.Y);
            Pin.bHasYaw = Fix.Yaw.IsSet();
            if (Pin.bHasYaw) Pin.Yaw = Fix.Yaw.GetValue();
        }
    }
    if (Fixes.Num() != Deadlines.Num()) Labels += TEXT("   지도 또는 AGV 설정 확인");
    if (!Labels.IsEmpty()) return Labels;
    if (State == TEXT("waiting")) return TEXT("AGV  |  위치 수신 대기");
    if (State == TEXT("disconnected")) return TEXT("AGV  |  연결 끊김");
    if (State == TEXT("stale") || bValid) return TEXT("AGV  |  위치 수신 지연");
    return TEXT("AGV  |  위치 정보 확인 불가");
}

bool Expire(UWorld* World, TMap<FString, double>& Deadlines, bool bConnected, double Now)
{
    if (Deadlines.IsEmpty()) return false;
    bool bChanged = false;
    for (auto Entry = Deadlines.CreateIterator(); Entry; ++Entry)
    {
        if (bConnected && Now < Entry.Value()) continue;
        for (TActorIterator<AAGVRobot> It(World); It; ++It)
        {
            if (It->GetAGVId() == Entry.Key()) Hide(*It);
        }
        for (TActorIterator<ARiskMapManager> It(World); It; ++It) It->RobotPoses.Remove(Entry.Key());
        Entry.RemoveCurrent();
        bChanged = true;
    }
    return bChanged;
}
}

#if WITH_DEV_AUTOMATION_TESTS
IMPLEMENT_SIMPLE_AUTOMATION_TEST(FJetsonTrackingTest, "AGV.Tracking.JetsonReports",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FJetsonTrackingTest::RunTest(const FString& Parameters)
{
    const FString Sample = TEXT(R"({"state":"offline","tracking":{"map_id":"warehouse_01","state":"live","robots":[{"agv_id":"AGV_01","current_node":"N01","source":"node","x":0.466,"y":0.148,"yaw":null,"captured_at":100.0},{"agv_id":"AGV_02","current_node":"J02","source":"pose","x":0.81,"y":0.148,"yaw":90,"captured_at":99.5}]}})");
    TMap<FString, N02Tracking::FFix> Fixes;
    auto Read = [&](const FString& Payload, double UnixNow)
    {
        TSharedPtr<FJsonObject> Data;
        FString State;
        return FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Payload), Data) &&
            N02Tracking::ReadFixes(Data, UnixNow, 10.0, Fixes, State);
    };
    if (!TestTrue(TEXT("Jetson reports survive shelf outage"), Read(Sample, 100.0)) ||
        !TestEqual(TEXT("Both robots"), Fixes.Num(), 2)) return false;
    TestFalse(TEXT("Unknown yaw"), Fixes[TEXT("AGV_01")].Yaw.IsSet());
    TestTrue(TEXT("Reported yaw"), Fixes[TEXT("AGV_02")].Yaw.IsSet());
    TestTrue(TEXT("Age independently"), Read(Sample, 101.0));
    TestEqual(TEXT("One fresh robot"), Fixes.Num(), 1);
    TestTrue(TEXT("Repeated snapshot preserves expiry"), Fixes.Contains(TEXT("AGV_01")) &&
        FMath::IsNearlyEqual(Fixes[TEXT("AGV_01")].Deadline, 10.2, 0.00001));
    TestTrue(TEXT("No future or expired fixes"), Read(Sample, 98.0) && Fixes.IsEmpty() &&
        Read(Sample, 102.0) && Fixes.IsEmpty());
    TestFalse(TEXT("Wrong map"), Read(Sample.Replace(TEXT("warehouse_01"), TEXT("warehouse_02")), 100.0));
    TestFalse(TEXT("Duplicate identity"), Read(Sample.Replace(TEXT("AGV_02"), TEXT("AGV_01")), 100.0));
    TestFalse(TEXT("Invalid bounds"), Read(Sample.Replace(TEXT("0.466"), TEXT("2.1")), 100.0));
    TestFalse(TEXT("Disconnected"), Read(Sample.Replace(TEXT("live"), TEXT("disconnected")), 100.0));
    return true;
}
#endif
