#pragma once

#include "CoreMinimal.h"
#include "Blueprint/UserWidget.h"
#include "RiskMapWidget.generated.h"

class ARiskMapManager;

UCLASS()
class AGVSIMULATION_API URiskMapWidget : public UUserWidget
{
    GENERATED_BODY()

public:
    UFUNCTION(BlueprintCallable, Category = "Risk Map")
    void SetRiskMapManager(ARiskMapManager* Manager);

protected:
    virtual void NativeConstruct() override;

    virtual int32 NativePaint(
        const FPaintArgs& Args,
        const FGeometry& AllottedGeometry,
        const FSlateRect& MyCullingRect,
        FSlateWindowElementList& OutDrawElements,
        int32 LayerId,
        const FWidgetStyle& InWidgetStyle,
        bool bParentEnabled
    ) const override;

private:
    UPROPERTY()
    TObjectPtr<ARiskMapManager> RiskMapManager;

    struct FMapPatch
    {
        FString Id;
        FVector2D Position;
        FLinearColor Color;
    };

    TArray<FMapPatch> MapPatches;
    TArray<TArray<FVector2D>> MapPaths;

    bool LoadMapPaths();
};
