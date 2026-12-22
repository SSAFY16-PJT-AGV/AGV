#include "AGVLogManager.h"

#include "AGVLocalEndpoint.h"
#include "HttpModule.h"
#include "TimerManager.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"

#if PLATFORM_WINDOWS
#include "Async/Async.h"
#include "Misc/ScopeExit.h"
#include "Windows/WindowsHWrapper.h"
#include "Windows/AllowWindowsPlatformTypes.h"
#include <winhttp.h>
#include "Windows/HideWindowsPlatformTypes.h"

namespace
{
// Restrict credentials to the original, validated loopback endpoint. UE HTTP
// backends can follow redirects before the response delegate runs.
FString ReadLocalObservation(AGVLocal::FEndpoint Endpoint, const FString& Path, const FString& Token)
{
    HINTERNET Session = WinHttpOpen(L"AGVTwin", WINHTTP_ACCESS_TYPE_NO_PROXY,
        WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    if (!Session) return {};
    ON_SCOPE_EXIT { WinHttpCloseHandle(Session); };
    if (!WinHttpSetTimeouts(Session, 5000, 5000, 5000, 5000)) return {};

    HINTERNET Connection = WinHttpConnect(Session, Endpoint.Host, static_cast<INTERNET_PORT>(Endpoint.Port), 0);
    if (!Connection) return {};
    ON_SCOPE_EXIT { WinHttpCloseHandle(Connection); };

    HINTERNET Request = WinHttpOpenRequest(Connection, L"GET", *Path, nullptr,
        WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, 0);
    if (!Request) return {};
    ON_SCOPE_EXIT { WinHttpCloseHandle(Request); };

    DWORD Policy = WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
    if (!WinHttpSetOption(Request, WINHTTP_OPTION_REDIRECT_POLICY, &Policy, sizeof(Policy))) return {};
    const FString Header = Token.IsEmpty() ? FString() : FString(TEXT("Authorization: Bearer ")) + Token;
    if (!WinHttpSendRequest(Request, Header.IsEmpty() ? nullptr : *Header, Header.Len(), nullptr, 0, 0, 0) ||
        !WinHttpReceiveResponse(Request, nullptr)) return {};

    DWORD Status = 0, Size = sizeof(Status);
    if (!WinHttpQueryHeaders(Request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
        nullptr, &Status, &Size, nullptr) || Status != 200) return {};

    TArray<ANSICHAR> Body;
    ANSICHAR Buffer[8192];
    DWORD Bytes = 0;
    while (WinHttpReadData(Request, Buffer, sizeof(Buffer), &Bytes))
    {
        if (!Bytes)
        {
            Body.Add(0);
            return FString(UTF8_TO_TCHAR(Body.GetData()));
        }
        if (Body.Num() + Bytes > 4 * 1024 * 1024) return {};
        Body.Append(Buffer, static_cast<int32>(Bytes));
    }
    return {};
}
}

FString AGVLocal::ReadControlStatus()
{
    FEndpoint Endpoint;
    if (!ParseTwinURL(FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_URL")), &Endpoint)) return {};
    const FString Token = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_OBSERVATION_API_TOKEN"));
    if (!Token.IsEmpty() && !IsValidObservationToken(Token)) return {};
    return ReadLocalObservation(Endpoint, TEXT("/control/status"), Token);
}
#endif

AAGVLogManager::AAGVLogManager()
{
    PrimaryActorTick.bCanEverTick = false;
}

void AAGVLogManager::BeginPlay()
{
    Super::BeginPlay();
    if (AGVLocal::IsLiveInventory())
    {
        StartPolling();
    }
}

void AAGVLogManager::StartPolling()
{
    if (bPolling)
    {
        return;
    }

    bPolling = true;

    RequestLogs();

    GetWorldTimerManager().SetTimer(
        PollingTimerHandle,
        this,
        &AAGVLogManager::RequestLogs,
        FMath::Max(0.1f, RefreshInterval),
        true
    );
}

void AAGVLogManager::StopPolling()
{
    bPolling = false;
    ++PollGeneration;

    GetWorldTimerManager().ClearTimer(
        PollingTimerHandle
    );

    if (ActiveRequest.IsValid())
    {
        ActiveRequest->OnProcessRequestComplete().Unbind();
        ActiveRequest->CancelRequest();
        ActiveRequest.Reset();
    }

    bRequestInProgress = false;
}

void AAGVLogManager::RequestLogs()
{
    if (bRequestInProgress)
    {
        return;
    }

    bRequestInProgress = true;

    const FString Query = FString::Printf(TEXT("?after_id=%lld&limit=200"), static_cast<long long>(LastLogId));
    FString BaseURL = ServerURL;
    const FString TwinURL = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_URL"));
    if (!TwinURL.IsEmpty())
    {
        AGVLocal::FEndpoint Endpoint;
        if (!AGVLocal::ParseTwinURL(TwinURL, &Endpoint))
        {
            ApplyLogsResponse({});
            return;
        }
        BaseURL = FString::Printf(TEXT("http://%s:%d/logs"), Endpoint.Host, Endpoint.Port);
        const FString Token = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_OBSERVATION_API_TOKEN"));
        if (!Token.IsEmpty())
        {
#if PLATFORM_WINDOWS
            if (AGVLocal::IsValidObservationToken(Token))
            {
                const TWeakObjectPtr<AAGVLogManager> WeakThis(this);
                const uint32 Generation = PollGeneration;
                Async(EAsyncExecution::ThreadPool, [WeakThis, Generation, Endpoint, Query, Token]()
                {
                    FString Body = ReadLocalObservation(Endpoint, FString(TEXT("/logs")) + Query, Token);
                    AsyncTask(ENamedThreads::GameThread, [WeakThis, Generation, Body = MoveTemp(Body)]()
                    {
                        if (WeakThis.IsValid() && WeakThis->PollGeneration == Generation)
                        {
                            WeakThis->ApplyLogsResponse(Body);
                        }
                    });
                });
                return;
            }
#endif
            // Never fall back to ordinary HTTP with a bearer token.
            ApplyLogsResponse({});
            return;
        }
    }

    ActiveRequest = FHttpModule::Get().CreateRequest();

    ActiveRequest->SetURL(BaseURL + Query);
    ActiveRequest->SetVerb(TEXT("GET"));
    ActiveRequest->SetHeader(
        TEXT("Accept"),
        TEXT("application/json")
    );

    ActiveRequest->SetTimeout(5.0f);

    ActiveRequest->OnProcessRequestComplete().BindUObject(
        this,
        &AAGVLogManager::OnLogsResponse
    );

    if (!ActiveRequest->ProcessRequest())
    {
        ActiveRequest.Reset();
        bRequestInProgress = false;
        bServerConnected = false;

        OnLogsUpdated.Broadcast();
    }
}

void AAGVLogManager::OnLogsResponse(
    FHttpRequestPtr Request,
    FHttpResponsePtr Response,
    bool bWasSuccessful)
{
    ActiveRequest.Reset();
    const bool bOK = bWasSuccessful && Response.IsValid() && Response->GetResponseCode() == 200;
    ApplyLogsResponse(bOK ? Response->GetContentAsString() : FString());
}

void AAGVLogManager::ApplyLogsResponse(const FString& Body)
{
    bRequestInProgress = false;
    if (Body.IsEmpty())
    {
        bServerConnected = false;

        UE_LOG(
            LogTemp,
            Warning,
            TEXT("[AGVLog] HTTP request failed")
        );

        OnLogsUpdated.Broadcast();
        return;
    }

    TSharedPtr<FJsonObject> Root;

    TSharedRef<TJsonReader<>> Reader =
        TJsonReaderFactory<>::Create(Body);

    if (!FJsonSerializer::Deserialize(Reader, Root) ||
        !Root.IsValid())
    {
        bServerConnected = false;

        UE_LOG(
            LogTemp,
            Warning,
            TEXT("[AGVLog] JSON parsing failed")
        );

        OnLogsUpdated.Broadcast();
        return;
    }

    const TArray<TSharedPtr<FJsonValue>>* LogArray = nullptr;

    if (!Root->TryGetArrayField(TEXT("logs"), LogArray))
    {
        bServerConnected = false;
        OnLogsUpdated.Broadcast();
        return;
    }

    bServerConnected = true;

    int32 AddedCount = 0;

    for (const TSharedPtr<FJsonValue>& Value : *LogArray)
    {
        if (!Value.IsValid() || Value->Type != EJson::Object)
        {
            continue;
        }

        const TSharedPtr<FJsonObject> Object =
            Value->AsObject();

        if (!Object.IsValid())
        {
            continue;
        }

        FAGVOperationLog Log;

        if (!Object->TryGetNumberField(TEXT("id"), Log.Id))
        {
            continue;
        }

        // Ignore previously received logs
        if (Log.Id <= LastLogId)
        {
            continue;
        }

        Object->TryGetStringField(
            TEXT("event_id"), Log.EventId);

        Object->TryGetStringField(
            TEXT("timestamp"), Log.Timestamp);

        Object->TryGetStringField(
            TEXT("run_id"), Log.RunId);

        Object->TryGetStringField(
            TEXT("agv_id"), Log.AGVId);

        Object->TryGetStringField(
            TEXT("event_type"), Log.EventType);

        Object->TryGetStringField(
            TEXT("current_node"), Log.CurrentNode);

        Object->TryGetStringField(
            TEXT("target_node"), Log.TargetNode);

        Object->TryGetStringField(
            TEXT("product_type"), Log.ProductType);

        Object->TryGetStringField(
            TEXT("shelf_id"), Log.ShelfId);

        Object->TryGetStringField(
            TEXT("source"), Log.Source);

        Object->TryGetStringField(
            TEXT("message"), Log.Message);

        double ElapsedValue = 0.0;

        Object->TryGetNumberField(
            TEXT("elapsed"), ElapsedValue);

        Log.Elapsed = static_cast<float>(ElapsedValue);

        LastLogId = Log.Id;

        Logs.Add(MoveTemp(Log));

        AddedCount++;
    }

    if (AddedCount > 0)
    {
        UE_LOG(
            LogTemp,
            Display,
            TEXT("[AGVLog] Received %d logs. Total: %d"),
            AddedCount,
            Logs.Num()
        );
    }

    OnLogsUpdated.Broadcast();
}

void AAGVLogManager::EndPlay(
    const EEndPlayReason::Type EndPlayReason)
{
    StopPolling();

    Super::EndPlay(EndPlayReason);
}
