#include "N02VisionSubsystem.h"

#include "Async/Async.h"
#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Engine/GameViewportClient.h"
#include "Engine/World.h"
#include "IWebSocket.h"
#include "Modules/ModuleManager.h"
#include "N02MapTracking.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "WebSocketsModule.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/SOverlay.h"
#include "Widgets/Text/STextBlock.h"

namespace N02Vision
{
constexpr int32 MaxMessageChars = 4096;

FString Endpoint()
{
    const FString URL = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_VISION_URL"));
    if (URL.IsEmpty() && N02Tracking::Enabled()) return TEXT("ws://127.0.0.1:8788/ws/vision/n02");
    if (URL.Equals(TEXT("ws://127.0.0.1:8788/ws/vision/n02"), ESearchCase::CaseSensitive) ||
        URL.Equals(TEXT("ws://127.0.0.1:8789/ws/vision/n02"), ESearchCase::CaseSensitive))
    {
        return URL;
    }
    return {};
}

FString Describe(const FString& Message, TSharedPtr<FJsonObject>& Observation)
{
    const FString Invalid = TEXT("N02  |  관측값 확인 불가");
    TSharedPtr<FJsonObject> Root;
    const TSharedPtr<FJsonObject>* Data = nullptr;
    FString Type, Shelf, State;
    if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Message), Root) || !Root ||
        !Root->TryGetStringField(TEXT("type"), Type) ||
        !Type.Equals(TEXT("vision.observation"), ESearchCase::CaseSensitive) ||
        !Root->TryGetObjectField(TEXT("data"), Data) || !Data || !Data->IsValid() ||
        !(*Data)->TryGetStringField(TEXT("shelf_id"), Shelf) ||
        !Shelf.Equals(TEXT("N02"), ESearchCase::CaseSensitive) ||
        !(*Data)->TryGetStringField(TEXT("state"), State))
    {
        return Invalid;
    }
    // Jetson positions remain independent of shelf camera availability.
    Observation = *Data;
    if (!State.Equals(TEXT("live"), ESearchCase::CaseSensitive))
    {
        if (State == TEXT("offline")) return TEXT("N02  |  카메라 오프라인");
        if (State == TEXT("stale")) return TEXT("N02  |  프레임 지연");
        if (State == TEXT("waiting")) return TEXT("N02  |  관측 대기");
        if (State == TEXT("disconnected")) return TEXT("N02  |  MQTT 연결 끊김");
        return Invalid;
    }

    const TArray<TSharedPtr<FJsonValue>>* Slots = nullptr;
    const TArray<TSharedPtr<FJsonValue>>* Counts = nullptr;
    if (!(*Data)->TryGetArrayField(TEXT("slots"), Slots) || Slots->Num() != 4 ||
        !(*Data)->TryGetArrayField(TEXT("counts"), Counts) || Counts->Num() != 4)
    {
        return Invalid;
    }
    static const TMap<FString, FString> Labels = {
        {TEXT("ok"), TEXT("정상")}, {TEXT("small"), TEXT("작음")},
        {TEXT("duplicate"), TEXT("중복")}, {TEXT("missing"), TEXT("미검출")},
        {TEXT("unknown"), TEXT("미확인")}
    };
    FString Sizes, Products;
    const TCHAR* Names[] = {TEXT("우유"), TEXT("휴지"), TEXT("계란"), TEXT("주스")};
    int32 Total = 0;
    for (int32 I = 0; I < 4; ++I)
    {
        const auto& Slot = (*Slots)[I];
        const auto& Count = (*Counts)[I];
        if (!Slot || Slot->Type != EJson::String || !Count || Count->Type != EJson::Number)
        {
            return Invalid;
        }
        const FString* Name = Labels.Find(Slot->AsString());
        const double Value = Count->AsNumber();
        if (!Name || !FMath::IsFinite(Value) || Value < 0 || Value > 64 - Total ||
            Value != static_cast<int32>(Value))
        {
            return Invalid;
        }
        Total += static_cast<int32>(Value);
        Sizes += FString::Printf(TEXT("   %d %s"), I + 5, **Name);
        Products += FString::Printf(TEXT("   %s %d"), Names[I], static_cast<int32>(Value));
    }
    FString Rate;
    double FPS;
    if ((*Data)->TryGetNumberField(TEXT("fps"), FPS) && FMath::IsFinite(FPS) && FPS >= 0 && FPS <= 1000)
    {
        Rate = FString::Printf(TEXT("  ·  %.1f fps"), FPS);
    }
    return FString::Printf(TEXT("N02  |  칸 마커%s\n상자 마커 검출%s%s"), *Sizes, *Products, *Rate);
}
}

bool UN02VisionSubsystem::ShouldCreateSubsystem(UObject* Outer) const
{
    return Super::ShouldCreateSubsystem(Outer) && !N02Vision::Endpoint().IsEmpty();
}

TStatId UN02VisionSubsystem::GetStatId() const
{
    RETURN_QUICK_DECLARE_CYCLE_STAT(UN02VisionSubsystem, STATGROUP_Tickables);
}

void UN02VisionSubsystem::Tick(float DeltaTime)
{
    if (!GetWorld()->HasBegunPlay()) return;
    if (!Overlay)
    {
        Viewport = GetWorld()->GetGameViewport();
        if (!Viewport.IsValid()) return;
        Overlay = SNew(SOverlay).Visibility(EVisibility::HitTestInvisible)
            + SOverlay::Slot().HAlign(HAlign_Right).VAlign(VAlign_Bottom).Padding(20.f)
            [
                SNew(SBorder).Padding(12.f).BorderBackgroundColor(FLinearColor(0.02f, 0.04f, 0.08f, 0.94f))
                [
                    SAssignNew(Label, STextBlock).ColorAndOpacity(FLinearColor::White)
                        .Text(FText::FromString(TEXT("N02  |  관측 대기")))
                ]
            ];
        Viewport->AddViewportWidgetContent(Overlay.ToSharedRef(), 80);
    }
    const double Now = FPlatformTime::Seconds();
    const bool Connected = Socket && Socket->IsConnected();
    if (N02Tracking::Expire(GetWorld(), PositionDeadlines, Connected, Now))
    {
        Label->SetText(FText::FromString(FString::Printf(
            TEXT("AGV  |  위치 확인 %d대\n%s"), PositionDeadlines.Num(), *ShelfSummary)));
    }
    if (ExpiresAt > 0 && (!Connected || Now >= ExpiresAt))
    {
        ExpiresAt = 0;
        Label->SetText(FText::FromString(TEXT("N02  |  관측 대기")));
    }
    if (!Connected && Now >= RetryAt)
    {
        RetryAt = Now + 5.0;
        Connect();
    }
}

void UN02VisionSubsystem::Connect()
{
    Close();
    const FString URL = N02Vision::Endpoint();
    if (URL.IsEmpty()) return;
    TMap<FString, FString> Headers;
    Headers.Add(TEXT("X-AGV-Vision-Client"), TEXT("unreal-n02"));
    const FString Token = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_OBSERVATION_API_TOKEN"));
    if (!Token.IsEmpty())
    {
        if (Token.Len() < 32 || Token.Len() > 512) return;
        for (const TCHAR Ch : Token)
        {
            if (Ch < 33 || Ch > 126) return;
        }
        Headers.Add(TEXT("Authorization"), FString(TEXT("Bearer ")) + Token);
    }
    auto& Module = FModuleManager::LoadModuleChecked<FWebSocketsModule>(TEXT("WebSockets"));
    Socket = Module.CreateWebSocket(URL, FString(), Headers);
    const TWeakObjectPtr<UN02VisionSubsystem> WeakSelf(this);
    const TWeakPtr<IWebSocket> Source(Socket);
    Socket->OnMessage().AddLambda([WeakSelf, Source](const FString& Message)
    {
        const double Deadline = FPlatformTime::Seconds() + 3.0;
        const FString Payload = Message.Len() <= N02Vision::MaxMessageChars ? Message : FString();
        AsyncTask(ENamedThreads::GameThread, [WeakSelf, Source, Deadline, Payload]()
        {
            UN02VisionSubsystem* Self = WeakSelf.Get();
            const auto Active = Source.Pin();
            if (!Self || !Active || Self->Socket != Active || !Active->IsConnected() ||
                Deadline <= FPlatformTime::Seconds() || Deadline < Self->ExpiresAt) return;
            Self->ExpiresAt = Deadline;
            TSharedPtr<FJsonObject> Observation;
            Self->ShelfSummary = N02Vision::Describe(Payload, Observation);
            FString Summary = Self->ShelfSummary;
            if (N02Tracking::Enabled())
            {
                const FString MapStatus = N02Tracking::Present(Self->GetWorld(), Observation, Self->PositionDeadlines);
                Summary = MapStatus + TEXT("\n") + Summary;
            }
            Self->Label->SetText(FText::FromString(Summary));
        });
    });
    Socket->Connect();
}

void UN02VisionSubsystem::Close()
{
    if (Socket)
    {
        Socket->OnMessage().Clear();
        Socket->Close();
        Socket.Reset();
    }
}

void UN02VisionSubsystem::Deinitialize()
{
    Close();
    if (Viewport.IsValid() && Overlay)
    {
        Viewport->RemoveViewportWidgetContent(Overlay.ToSharedRef());
    }
    Label.Reset();
    Overlay.Reset();
    Super::Deinitialize();
}
