#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "Interfaces/IHttpRequest.h"
#include "Interfaces/IHttpResponse.h"
#include "AGVLogTypes.h"
#include "AGVLogManager.generated.h"

DECLARE_DYNAMIC_MULTICAST_DELEGATE(FOnOperationLogsUpdated);

UCLASS()
class AGVSIMULATION_API AAGVLogManager : public AActor
{
    GENERATED_BODY()

public:
    AAGVLogManager();

    UPROPERTY(EditAnywhere, BlueprintReadWrite,
        Category = "Operation Log")
    FString ServerURL = TEXT("http://127.0.0.1:8790/logs");

    UPROPERTY(EditAnywhere, BlueprintReadWrite,
        Category = "Operation Log",
        meta = (ClampMin = "0.1"))
    float RefreshInterval = 1.0f;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    TArray<FAGVOperationLog> Logs;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    int64 LastLogId = 0;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    bool bServerConnected = false;

    UPROPERTY(BlueprintAssignable, Category = "Operation Log")
    FOnOperationLogsUpdated OnLogsUpdated;

    UFUNCTION(BlueprintCallable, Category = "Operation Log")
    void StartPolling();

    UFUNCTION(BlueprintCallable, Category = "Operation Log")
    void StopPolling();

    UFUNCTION(BlueprintCallable, Category = "Operation Log")
    void RequestLogs();

protected:
    virtual void BeginPlay() override;

    virtual void EndPlay(
        const EEndPlayReason::Type EndPlayReason) override;

private:
    FTimerHandle PollingTimerHandle;

    FHttpRequestPtr ActiveRequest;

    bool bRequestInProgress = false;

    bool bPolling = false;

    uint32 PollGeneration = 0;

    void ApplyLogsResponse(const FString& Body);

    void OnLogsResponse(
        FHttpRequestPtr Request,
        FHttpResponsePtr Response,
        bool bWasSuccessful
    );
};
