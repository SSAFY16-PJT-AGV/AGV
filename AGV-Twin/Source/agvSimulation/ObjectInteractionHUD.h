#pragma once

#include "CoreMinimal.h"
#include "GameFramework/HUD.h"
#include "ObjectInteractionHUD.generated.h"

class AAGVRobot;

UCLASS()
class AGVSIMULATION_API AObjectInteractionHUD : public AHUD
{
    GENERATED_BODY()

public:
    virtual void DrawHUD() override;

protected:
    virtual void BeginPlay() override;

private:
    void DrawObservation();
    void UpdateObservation(const FString& Body);

    bool bShowObservation = false;
    bool bObservationPending = false;
    double NextObservation = 0.0;
    double ObservationExpires = 0.0;
    double CameraExpires = 0.0;
    FString CameraLine;
    TWeakObjectPtr<AAGVRobot> ObservedRobot;
    FString LastObservedNode;
    FString ServerNode;
    double ServerNodeExpires = 0.0;
    double NextRobotSearch = 0.0;
    bool bBrokerReady = false;
    bool bDriveEnabled = false;
};
