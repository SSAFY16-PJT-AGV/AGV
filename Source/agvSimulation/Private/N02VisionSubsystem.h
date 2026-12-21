#pragma once

#include "CoreMinimal.h"
#include "Subsystems/WorldSubsystem.h"
#include "N02VisionSubsystem.generated.h"

class IWebSocket;
class STextBlock;
class SWidget;
class UGameViewportClient;

// Read-only shelf display and optional Jetson position updates.
UCLASS()
class UN02VisionSubsystem final : public UTickableWorldSubsystem
{
    GENERATED_BODY()

public:
    virtual bool ShouldCreateSubsystem(UObject* Outer) const override;
    virtual void Tick(float DeltaTime) override;
    virtual TStatId GetStatId() const override;
    virtual bool IsTickableWhenPaused() const override { return true; }
    virtual void Deinitialize() override;

private:
    void Connect();
    void Close();
    TSharedPtr<IWebSocket> Socket;
    TWeakObjectPtr<UGameViewportClient> Viewport;
    TSharedPtr<SWidget> Overlay;
    TSharedPtr<STextBlock> Label;
    double RetryAt = 0;
    double ExpiresAt = 0;
    TMap<FString, double> PositionDeadlines;
    FString ShelfSummary;
};
