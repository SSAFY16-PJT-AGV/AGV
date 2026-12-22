#include "ObjectInteractionHUD.h"

#include "AGVRobot.h"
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
    const FString Top = bFresh && Now < CameraExpires ? CameraLine : TEXT("PI   |   No fresh camera data");
    const FString Bottom = bFresh ? JetsonLine : TEXT("JETSON   |   Waiting for controller");
    float WidthA, HeightA, WidthB, HeightB;
    GetTextSize(Top, WidthA, HeightA, Font, 1.0f);
    GetTextSize(Bottom, WidthB, HeightB, Font, 1.0f);
    const float Y = FMath::Max(0.0f, Canvas->SizeY - HeightA - HeightB - 40.0f);
    DrawRect(FLinearColor(0.005f, 0.013f, 0.03f, 0.88f), 12, Y, FMath::Max(WidthA, WidthB) + 28, HeightA + HeightB + 24);
    DrawText(Top, FLinearColor::White, 26, Y + 8, Font);
    DrawText(Bottom, FLinearColor(0.4f, 0.87f, 1.0f), 26, Y + HeightA + 14, Font);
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

    // A check is never a current pose, a successful pick, or a change of stock.
    JetsonLine = TEXT("JETSON   |   No receipt check");
    const TSharedPtr<FJsonObject>* Report = nullptr;
    if (!Root->TryGetObjectField(TEXT("jetson_check"), Report)
        || !(*Report)->TryGetStringField(TEXT("status"), State)) return;
    if (State == TEXT("failed"))
    {
        JetsonLine = TEXT("JETSON 01   |   Last receipt check failed");
        return;
    }
    const TArray<TSharedPtr<FJsonValue>>* Receipts = nullptr;
    double Stamp = 0;
    if (State != TEXT("received") || !(*Report)->TryGetNumberField(TEXT("timestamp"), Stamp)
        || Stamp <= 0 || Stamp > Epoch + 5.0
        || !(*Report)->TryGetArrayField(TEXT("receipts"), Receipts) || Receipts->Num() != 2) return;
    int32 Slots[2] = {};
    for (int32 I = 0; I < 2; ++I)
    {
        const auto& Receipt = (*Receipts)[I];
        FString Action;
        if (!Receipt.IsValid() || Receipt->Type != EJson::Object
            || !Receipt->AsObject()->TryGetStringField(TEXT("action"), Action)
            || Action != (I == 0 ? TEXT("load") : TEXT("unload"))
            || !Receipt->AsObject()->TryGetNumberField(TEXT("slot_id"), Slots[I])) return;
    }
    if (Slots[0] < 5 || Slots[0] > 20 || Slots[1] != 21 + (Slots[0] - 5) / 4) return;
    const FDateTime KST = FDateTime::FromUnixTimestamp(static_cast<int64>(Stamp)) + FTimespan::FromHours(9);
    JetsonLine = FString::Printf(TEXT("JETSON 01   |   %s check %s KST   |   Received %d -> %d   |   No motion"),
        Epoch - Stamp > 60.0 ? TEXT("Past") : TEXT("Last"), *KST.ToString(TEXT("%m-%d %H:%M:%S")), Slots[0], Slots[1]);
}
