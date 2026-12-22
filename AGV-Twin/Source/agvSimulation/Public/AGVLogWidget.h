#pragma once

#include "CoreMinimal.h"
#include "Blueprint/UserWidget.h"
#include "AGVLogTypes.h"
#include "AGVLogWidget.generated.h"

class AAGVLogManager;

UCLASS()
class AGVSIMULATION_API UAGVLogWidget : public UUserWidget
{
    GENERATED_BODY()

public:
    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    TObjectPtr<AAGVLogManager> LogManager;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    TArray<FAGVOperationLog> FilteredLogs;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString SelectedAGV;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    FString SelectedEventType;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    int32 TotalLogCount = 0;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    int32 PickSuccessCount = 0;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    int32 PlaceSuccessCount = 0;

    UPROPERTY(BlueprintReadOnly, Category = "Operation Log")
    bool bServerConnected = false;

    UFUNCTION(BlueprintCallable, Category = "Operation Log")
    void SetAGVFilter(const FString& AGVId);

    UFUNCTION(BlueprintCallable, Category = "Operation Log")
    void SetEventFilter(const FString& EventType);

    UFUNCTION(BlueprintCallable, Category = "Operation Log")
    void RefreshLogs();

    UFUNCTION(BlueprintCallable, Category = "Operation Log")
    void CloseLogWidget();

    UFUNCTION(BlueprintPure, Category = "Operation Log")
    FString GetEventDisplayName(
        const FString& EventType
    ) const;

    UFUNCTION(BlueprintPure, Category = "Operation Log")
    FString FormatLogTimestamp(const FString& Timestamp) const;

    UFUNCTION(BlueprintImplementableEvent,
        Category = "Operation Log")
    void OnLogViewUpdated();

protected:
    virtual void NativeConstruct() override;

    virtual void NativeDestruct() override;

private:
    UFUNCTION()
    void HandleLogsUpdated();
};