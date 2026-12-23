#include "ObjectInteractionHUD.h"

#include "AGVRobot.h"
#include "AGVNodeStyle.h"
#include "WarehouseMapLoader.h"
#include "EngineUtils.h"
#include "GameFramework/PlayerController.h"
#include "Engine/Canvas.h"
#include "Engine/Engine.h"
#include "Private/AGVLocalEndpoint.h"
#include "Async/Async.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "Misc/DateTime.h"
#include "Misc/Timespan.h"

void AObjectInteractionHUD::DrawHUD()
{
    Super::DrawHUD();

    if (!Canvas)
    {
        return;
    }

    DrawFloorDots();
    DrawObservation();

    APlayerController* PC = GetOwningPlayerController();

    if (!PC)
    {
        return;
    }

    AAGVRobot* Robot = Cast<AAGVRobot>(PC->GetPawn());

    if (!Robot)
    {
        return;
    }

    FString Message;

    if (Robot->IsHoldingObject())
    {
        Message = TEXT("Right Click : Release Object");
    }
    else if (Robot->CanGrabObject())
    {
        Message = TEXT("Left Click : Grab Object");
    }
    else
    {
        return;
    }

    UFont* Font = GEngine->GetMediumFont();

    if (!Font)
    {
        return;
    }

    float TextWidth = 0.0f;
    float TextHeight = 0.0f;

    GetTextSize(
        Message,
        TextWidth,
        TextHeight,
        Font,
        1.2f
    );

    const float X = (Canvas->SizeX - TextWidth) * 0.5f;
    const float Y = Canvas->SizeY * 0.85f;

    DrawText(
        Message,
        FLinearColor::White,
        X,
        Y,
        Font,
        1.2f,
        false
    );

    const float CenterX = Canvas->SizeX * 0.5f;
    const float CenterY = Canvas->SizeY * 0.5f;

    const FLinearColor CrosshairColor =
        FLinearColor(0.0f, 1.0f, 1.0f, 0.9f);

    // 가로선
    DrawLine(
        CenterX - 7.0f,
        CenterY,
        CenterX + 7.0f,
        CenterY,
        CrosshairColor,
        2.0f
    );

    // 세로선
    DrawLine(
        CenterX,
        CenterY - 7.0f,
        CenterX,
        CenterY + 7.0f,
        CrosshairColor,
        2.0f
    );
}

void AObjectInteractionHUD::BeginPlay()
{
    Super::BeginPlay();
#if PLATFORM_WINDOWS
    bShowObservation = AGVLocal::IsLiveInventory()
        && FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_SHOW_OBSERVATIONS")) == TEXT("1");
#endif
}

void AObjectInteractionHUD::DrawFloorDots()
{
    APlayerController* PC = GetOwningPlayerController();
    if (!PC) return;
    if (!FloorMap.IsValid())
    {
        for (TActorIterator<AWarehouseMapLoader> It(GetWorld()); It; ++It)
        {
            if (!It->Nodes.IsEmpty())
            {
                FloorMap = *It;
                break;
            }
        }
    }

    const AWarehouseMapLoader* Map = FloorMap.Get();
    if (!Map) return;

    // Only the small swatch is drawn in screen space so lighting cannot
    // darken the printed map colors. The lettering stays on the floor.
    const float Scale = FMath::Clamp(Canvas->SizeX / 1280.f, 0.80f, 1.55f);
    const FLinearColor Ink = FLinearColor::FromSRGBColor(FColor(22, 34, 51));
    for (const FWarehouseNode& Node : Map->Nodes)
    {
        FLinearColor Color;
        FVector2D Point;
        if (!AGVNodeStyle::FindColor(Node.Id, Color)
            || !PC->ProjectWorldLocationToScreen(Node.Position + FVector(0, 0, 2.5), Point, true)
            || Point.X < 0 || Point.Y < 0 || Point.X > Canvas->SizeX || Point.Y > Canvas->SizeY)
        {
            continue;
        }

        Canvas->K2_DrawPolygon(nullptr, Point, FVector2D(7, 7) * Scale, 32, Ink);
        Canvas->K2_DrawPolygon(nullptr, Point, FVector2D(6.25, 6.25) * Scale, 32, FLinearColor::White);
        Canvas->K2_DrawPolygon(nullptr, Point, FVector2D(5.25, 5.25) * Scale, 32, Color);
    }
}

static bool IsObservedJetson(const FString& Id)
{
    return Id.Equals(TEXT("AGV_01"), ESearchCase::CaseSensitive)
        || Id.Equals(TEXT("AGV_02"), ESearchCase::CaseSensitive);
}

void AObjectInteractionHUD::SelectObservedRobot(const FString& Id)
{
    if (ObservedId == Id) return;
    ObservedId = Id;
    ObservedRobot.Reset();
    LastObservedNode.Reset();
    bPositionSeen = false;
    NextRobotSearch = 0.0;
}

void AObjectInteractionHUD::DrawObservation()
{
#if PLATFORM_WINDOWS
    if (!bShowObservation || !GEngine) return;
    const double Now = FPlatformTime::Seconds();
    if (!bObservationPending && Now >= NextObservation)
    {
        bObservationPending = true;
        NextObservation = Now + 1.0;
        const TWeakObjectPtr<AObjectInteractionHUD> WeakHUD(this);
        Async(EAsyncExecution::ThreadPool, [WeakHUD]()
        {
            FString Body = AGVLocal::ReadControlStatus();
            AsyncTask(ENamedThreads::GameThread, [WeakHUD, Body = MoveTemp(Body)]()
            {
                if (WeakHUD.IsValid()) WeakHUD->UpdateObservation(Body);
            });
        });
    }

    UFont* Font = GEngine->GetMediumFont();
    if (!Font) return;
    const bool bFresh = Now < ObservationExpires;
    const bool bServerSample = bFresh && Now < ServerNodeExpires;
    // Use the matching actor, or a live socket if HTTP has no current sample.
    if (Now >= NextRobotSearch && (!ObservedRobot.IsValid()
        || (!bServerSample && !ObservedRobot->HasLivePose())))
    {
        NextRobotSearch = Now + 1.0;
        for (TActorIterator<AAGVRobot> It(GetWorld()); It; ++It)
        {
            const FString Id = It->GetAGVId();
            if (IsObservedJetson(Id) && (bServerSample ? Id == ObservedId : It->HasLivePose()))
            {
                SelectObservedRobot(Id);
                ObservedRobot = *It;
                break;
            }
        }
    }
    AAGVRobot* Unit = ObservedRobot.Get();
    const bool bLive = Unit && Unit->HasLivePose();
    const bool bPatch = bLive && Unit->GetLiveStatus() == TEXT("patch");
    const FString Slot = ObservedId.IsEmpty() ? FString(TEXT("--")) : ObservedId.Right(2);
    const bool bInSync = bLive && Unit->IsAtLiveTarget()
        && (!bServerSample || Unit->GetLiveNode() == ServerNode);
    const FLinearColor Accent = bInSync ? FLinearColor(0.29f, 1.0f, 0.74f) : FLinearColor(1.0f, 0.65f, 0.19f);
    FString Top;
    if (bLive)
    {
        bPositionSeen = true;
        LastObservedNode = Unit->GetLiveNode();
        static const TMap<FString, FString> PatchNames = {
            {TEXT("N01"), TEXT("ORANGE")}, {TEXT("N02"), TEXT("BLUE")},
            {TEXT("N03"), TEXT("RED")}, {TEXT("N04"), TEXT("PURPLE")},
            {TEXT("N05"), TEXT("GREEN")}, {TEXT("N06"), TEXT("YELLOW")},
            {TEXT("N07"), TEXT("PINK")}, {TEXT("N08"), TEXT("SKY BLUE")}
        };
        const FString Detail = bPatch ? PatchNames.FindRef(LastObservedNode) : Unit->GetLiveStatus().ToUpper();
        Top = FString::Printf(TEXT("JETSON %s   |   %s   |   %s  %s   |   %.1f s ago"),
            *Slot, bInSync ? TEXT("LIVE") : TEXT("UPDATING"), *LastObservedNode, *Detail, Unit->GetLivePoseAge());
    }
    else
    {
        const FString Last = LastObservedNode.IsEmpty() ? TEXT("-") : LastObservedNode;
        const TCHAR* Status = bServerSample ? TEXT("WAITING FOR TWIN")
            : bPositionSeen ? TEXT("STALE POSITION") : TEXT("NO LIVE POSITION");
        Top = FString::Printf(TEXT("JETSON %s   |   %s   |   Last seen: %s"), *Slot, Status, *Last);
    }
    FString Bottom;
    if (!bFresh) Bottom = TEXT("Control server: waiting for status");
    else if (!bBrokerReady) Bottom = TEXT("MQTT disconnected   |   Waiting for a new observation");
    else if (bServerSample && !bInSync) Bottom = FString::Printf(TEXT("Server: %s   |   Waiting for the displayed position"), *ServerNode);
    else if (bPatch) Bottom = TEXT("MQTT connected   |   Camera patch   |   Monitoring only");
    else if (bDriveEnabled) Bottom = TEXT("MQTT connected   |   Controller mode");
    else Bottom = TEXT("MQTT connected   |   Monitoring only");
    const float Scale = FMath::Clamp(Canvas->SizeX / 1024.0f, 0.70f, 1.15f);
    const bool bCamera = bFresh && Now < CameraExpires;
    float WidthA, HeightA, WidthB, HeightB, WidthC = 0, HeightC = 0;
    GetTextSize(Top, WidthA, HeightA, Font, Scale);
    GetTextSize(Bottom, WidthB, HeightB, Font, Scale);
    if (bCamera) GetTextSize(CameraLine, WidthC, HeightC, Font, Scale);
    const float BoxHeight = HeightA + HeightB + 24.0f + (bCamera ? HeightC + 6.0f : 0.0f);
    const float Y = FMath::Max(0.0f, Canvas->SizeY - BoxHeight - 16.0f);
    DrawRect(FLinearColor(0.005f, 0.013f, 0.03f, 0.92f), 12, Y, FMath::Max3(WidthA, WidthB, WidthC) + 28, BoxHeight);
    DrawText(Top, Accent, 26, Y + 8, Font, Scale);
    DrawText(Bottom, FLinearColor::White, 26, Y + HeightA + 14, Font, Scale);
    if (bCamera) DrawText(CameraLine, FLinearColor::White, 26, Y + HeightA + HeightB + 20, Font, Scale);
    APlayerController* OwnerPC = GetOwningPlayerController();
    FVector2D Screen;
    if (Unit && !LastObservedNode.IsEmpty() && OwnerPC
        && OwnerPC->ProjectWorldLocationToScreen(Unit->GetActorLocation(), Screen, true))
    {
        const FString Tag = Slot + TEXT("  ") + (bLive ? LastObservedNode : FString(TEXT("LAST")));
        float W, H;
        GetTextSize(Tag, W, H, Font, Scale);
        const float TagX = FMath::Clamp(static_cast<float>(Screen.X) - W * .5f, 10.f, Canvas->SizeX - W - 10.f);
        const float TagY = FMath::Max(8.f, static_cast<float>(Screen.Y) - H - 42.f * Scale);
        DrawRect(FLinearColor(0.006f,0.016f,0.033f,.92f), TagX - 6, TagY - 4, W + 12, H + 8);
        DrawText(Tag, Accent, TagX, TagY, Font, Scale);
    }
#endif
}

void AObjectInteractionHUD::UpdateObservation(const FString& Body)
{
    bObservationPending = false;
    ObservationExpires = CameraExpires = 0.0;
    TSharedPtr<FJsonObject> Root;
    if (Body.IsEmpty() || !FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Body), Root) || !Root.IsValid()) return;
    const TSharedPtr<FJsonObject>* Live = nullptr;
    FString Source;
    if (!Root->TryGetObjectField(TEXT("live"), Live) || !(*Live)->TryGetStringField(TEXT("source"), Source)
        || Source != TEXT("live")) return;

    const double Now = FPlatformTime::Seconds();
    const FDateTime UTC = FDateTime::UtcNow();
    const double Epoch = UTC.ToUnixTimestamp() + UTC.GetMillisecond() / 1000.0;
    ObservationExpires = Now + 3.0;
    const TSharedPtr<FJsonObject>* Vision = nullptr;
    FString State, Mode;
    double CapturedAt = 0;
    const TArray<TSharedPtr<FJsonValue>>* Counts = nullptr;
    if (Root->TryGetObjectField(TEXT("vision"), Vision)
        && (*Vision)->TryGetStringField(TEXT("state"), State) && State == TEXT("live"))
    {
        if (!(*Vision)->TryGetStringField(TEXT("mode"), Mode))
        {
            CameraLine = TEXT("PI   |   Marker camera online   |   No practice counts");
            CameraExpires = ObservationExpires;
        }
        else if (Mode == TEXT("products") && (*Vision)->TryGetNumberField(TEXT("captured_at"), CapturedAt)
            && CapturedAt <= Epoch + 1.0 && CapturedAt > Epoch - 3.0
            && (*Vision)->TryGetArrayField(TEXT("counts"), Counts) && Counts->Num() == 4)
        {
            int32 Values[4] = {};
            bool bValid = true;
            for (int32 I = 0; I < 4; ++I)
            {
                const auto& Value = (*Counts)[I];
                bValid = bValid && Value.IsValid() && Value->Type == EJson::Number
                    && Value->TryGetNumber(Values[I]) && Values[I] >= 0 && Values[I] <= 64;
            }
            if (bValid)
            {
                CameraExpires = FMath::Min(ObservationExpires, Now + 3.0 - (Epoch - CapturedAt));
                CameraLine = FString::Printf(TEXT("PI   |   Practice tags only   |   Milk %d    Tissue %d    Eggs %d    Juice %d"),
                    Values[0], Values[1], Values[2], Values[3]);
            }
        }
    }

    // Compare the controller's short-lived patch report with the actual UE
    // actor. The HTTP status read must never move a robot or extend its TTL.
    ServerNodeExpires = 0.0;
    ServerNode.Reset();
    bBrokerReady = false;
    const TSharedPtr<FJsonObject>* MQTT = nullptr;
    if ((*Live)->TryGetObjectField(TEXT("mqtt"), MQTT))
        (*MQTT)->TryGetBoolField(TEXT("ready"), bBrokerReady);
    bool bAuto = false, bManual = false;
    (*Live)->TryGetBoolField(TEXT("dispatch_enabled"), bAuto);
    (*Live)->TryGetBoolField(TEXT("manual_drive_enabled"), bManual);
    bDriveEnabled = bAuto || bManual;
    const TSharedPtr<FJsonObject>* Tracking = nullptr;
    const TArray<TSharedPtr<FJsonValue>>* Robots = nullptr;
    FString TrackingState;
    if (Vision && Vision->IsValid() && (*Vision)->TryGetObjectField(TEXT("tracking"), Tracking)
        && (*Tracking)->TryGetStringField(TEXT("state"), TrackingState)
        && (*Tracking)->TryGetArrayField(TEXT("robots"), Robots))
    {
        if (TrackingState == TEXT("stale")) bPositionSeen = true;
        if (TrackingState != TEXT("live")) return;
        // Keep the current unit when both report. Otherwise use the newest sample.
        FString SelectedId;
        double SelectedStamp = 0.0;
        for (const auto& Item : *Robots)
        {
            if (!Item.IsValid() || Item->Type != EJson::Object) continue;
            const TSharedPtr<FJsonObject> Pose = Item->AsObject();
            FString Id, Node;
            double Stamp = 0.0;
            if (Pose.IsValid() && Pose->TryGetStringField(TEXT("agv_id"), Id) && IsObservedJetson(Id)
                && Pose->TryGetNumberField(TEXT("captured_at"), Stamp) && Stamp > Epoch - 1.2 && Stamp <= Epoch + 0.25
                && Pose->TryGetStringField(TEXT("current_node"), Node) && !Node.IsEmpty()
                && (Id == ObservedId || Stamp > SelectedStamp))
            {
                SelectedId = Id;
                SelectedStamp = Stamp;
                ServerNode = Node;
                if (Id == ObservedId) break;
            }
        }
        if (!SelectedId.IsEmpty())
        {
            SelectObservedRobot(SelectedId);
            bPositionSeen = true;
            ServerNodeExpires = Now + 1.2 - FMath::Max(0.0, Epoch - SelectedStamp);
        }
    }
}
