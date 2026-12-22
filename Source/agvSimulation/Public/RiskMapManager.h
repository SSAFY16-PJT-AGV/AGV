#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "RiskMapManager.generated.h"

USTRUCT(BlueprintType)
struct FRiskMapCell
{
    GENERATED_BODY()

    UPROPERTY(BlueprintReadOnly)
    int32 Risk = 0;

    UPROPERTY(BlueprintReadOnly)
    bool bMeasured = false;

    UPROPERTY(BlueprintReadOnly)
    FString Status = TEXT("UNMEASURED");

    UPROPERTY(BlueprintReadOnly)
    float DistanceCm = -1.0f;

    UPROPERTY(BlueprintReadOnly)
    float LastUpdated = -1.0f;
};

USTRUCT()
struct FRiskMapRobotPose
{
    GENERATED_BODY()
    FVector2D Position = FVector2D::ZeroVector;
    float Yaw = 0.0f;
    bool bYawKnown = false;
    double ExpiresAt = 0.0;
};

UCLASS()
class AGVSIMULATION_API ARiskMapManager : public AActor
{
    GENERATED_BODY()

public:
    ARiskMapManager();

    UPROPERTY(EditAnywhere, BlueprintReadOnly, Category = "Risk Map")
    float CellSizeMeters = 0.05f;

    UPROPERTY(BlueprintReadOnly, Category = "Risk Map")
    int32 GridWidth = 0;

    UPROPERTY(BlueprintReadOnly, Category = "Risk Map")
    int32 GridHeight = 0;

    UPROPERTY(BlueprintReadOnly, Category = "Risk Map")
    FVector2D MapMin = FVector2D::ZeroVector;

    UPROPERTY(BlueprintReadOnly, Category = "Risk Map")
    FVector2D MapMax = FVector2D::ZeroVector;

    UPROPERTY(BlueprintReadOnly, Category = "Risk Map")
    TArray<FRiskMapCell> Cells;

    TMap<FString, FRiskMapRobotPose> RobotPoses;
    void UpdateRobotPose(const FString& Id, float X, float Y, float Yaw, bool bYawKnown, bool bLive);

    UFUNCTION(BlueprintCallable, Category = "Risk Map")
    bool InitializeRiskMap();

    UFUNCTION(BlueprintCallable, Category = "Risk Map")
    bool UpdateRisk(
        float X,
        float Y,
        float DistanceCm,
        int32 Risk,
        const FString& Status
    );

    UFUNCTION(BlueprintCallable, Category = "Risk Map")
    int32 GetCellIndex(float X, float Y) const;

    UFUNCTION(BlueprintPure, Category = "Risk Map")
    FLinearColor GetCellColor(int32 Index) const;

    UFUNCTION(BlueprintCallable, Category = "Risk Map")
    void ResetRiskMap();

protected:
    virtual void BeginPlay() override;
};
