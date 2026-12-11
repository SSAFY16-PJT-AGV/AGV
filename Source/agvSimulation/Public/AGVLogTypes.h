#pragma once

#include "CoreMinimal.h"
#include "AGVLogTypes.generated.h"

USTRUCT(BlueprintType)
struct FAGVOperationLog
{
    GENERATED_BODY()

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    int64 Id = 0;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString EventId;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString Timestamp;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString RunId;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString AGVId;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString EventType;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString CurrentNode;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString TargetNode;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString ProductType;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString ShelfId;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString Source;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString Message;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    float Elapsed = 0.0f;
};