#include "AGVLogManager.h"

#include "HttpModule.h"
#include "TimerManager.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"

AAGVLogManager::AAGVLogManager()
{
    PrimaryActorTick.bCanEverTick = false;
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

    const FString URL = FString::Printf(
        TEXT("%s?after_id=%lld&limit=200"),
        *ServerURL,
        static_cast<long long>(LastLogId)
    );

    ActiveRequest = FHttpModule::Get().CreateRequest();

    ActiveRequest->SetURL(URL);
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
    bRequestInProgress = false;
    ActiveRequest.Reset();

    if (!bWasSuccessful ||
        !Response.IsValid() ||
        Response->GetResponseCode() != 200)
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
        TJsonReaderFactory<>::Create(
            Response->GetContentAsString()
        );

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