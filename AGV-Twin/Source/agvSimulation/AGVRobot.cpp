#include "AGVRobot.h"
#include "Components/BoxComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Components/InputComponent.h"
#include "GameFramework/SpringArmComponent.h"
#include "GameFramework/PlayerController.h"
#include "Camera/CameraComponent.h"
#include "Components/SphereComponent.h"
#include "Components/SceneComponent.h"
#include "Engine/World.h"
#include "AGVGrabbableObject.h"
#include "AGVDisplayShelf.h"
#include "EngineUtils.h"
#include "AGVPlacementPreview.h"
#include "WarehouseMapLoader.h"
#include "Components/SplineComponent.h"

AAGVRobot::AAGVRobot()
{
    PrimaryActorTick.bCanEverTick = true;

    AutoPossessPlayer = EAutoReceiveInput::Player0;

    bUseControllerRotationYaw = false;
    bUseControllerRotationPitch = false;
    bUseControllerRotationRoll = false;

    // 충돌 박스
    CollisionBox = CreateDefaultSubobject<UBoxComponent>(
        TEXT("CollisionBox"));

    RootComponent = CollisionBox;
    SimulationSpline = CreateDefaultSubobject<USplineComponent>(TEXT("SimulationSpline"));
    SimulationSpline->SetupAttachment(RootComponent);
    SimulationSpline->SetAbsolute(true, true, true);

    CollisionBox->SetBoxExtent(
        FVector(70.0f, 50.0f, 30.0f));

    CollisionBox->SetCollisionProfileName(TEXT("Pawn"));

    // Meshy AI 모델
    RobotMesh = CreateDefaultSubobject<UStaticMeshComponent>(
        TEXT("RobotMesh"));

    RobotMesh->SetupAttachment(RootComponent);

    RobotMesh->SetCollisionEnabled(
        ECollisionEnabled::NoCollision);

    // 카메라 암
    SpringArm = CreateDefaultSubobject<USpringArmComponent>(
        TEXT("SpringArm"));

    SpringArm->SetupAttachment(RootComponent);
    SpringArm->TargetArmLength = 500.0f;

    // 컨트롤러의 카메라 회전 사용
    SpringArm->bUsePawnControlRotation = true;

    // 카메라
    Camera = CreateDefaultSubobject<UCameraComponent>(
        TEXT("Camera"));

    Camera->SetupAttachment(SpringArm);
    Camera->bUsePawnControlRotation = false;

    // 집기 가능 범위
    GrabRange = CreateDefaultSubobject<USphereComponent>(
        TEXT("GrabRange"));

    GrabRange->SetupAttachment(RootComponent);
    GrabRange->SetSphereRadius(GrabDistance);
    GrabRange->SetGenerateOverlapEvents(true);

    GrabRange->SetCollisionEnabled(
        ECollisionEnabled::QueryOnly);

    GrabRange->SetCollisionResponseToAllChannels(
        ECR_Ignore);

    GrabRange->SetCollisionResponseToChannel(
        ECC_WorldDynamic, ECR_Overlap);

    GrabPoint = CreateDefaultSubobject<USceneComponent>(
        TEXT("GrabPoint"));

    GrabPoint->SetupAttachment(RootComponent);

    GrabPoint->SetRelativeLocation(
        FVector(80.0f, 0.0f, 15.0f));
}

void AAGVRobot::BeginPlay()
{
    Super::BeginPlay();

    // Serialized legacy modes are kept for Blueprint compatibility, but this
    // actor is solely a replica of a confirmed physical observation.
    MovementMode = EAGVMovementMode::External;
    bUseControllerRotationYaw = false;
    SetActorEnableCollision(false);
    InvalidateExternalObservation();

    if (APlayerController* PC = Cast<APlayerController>(GetController()))
    {
        PC->SetControlRotation(FRotator(-35.0f, GetActorRotation().Yaw, 0.0f));
    }
}

void AAGVRobot::Tick(float DeltaTime)
{
    Super::Tick(DeltaTime);
    MovementMode = EAGVMovementMode::External;

    if (bExternalDataReceived)
    {
        ExternalDataElapsed += DeltaTime;
        if (!bExternalDataStale && ExternalDataElapsed >= ExternalDataTimeout)
        {
            bServerBatteryKnown = false;
            ServerStatus = TEXT("stale");
            InvalidateExternalObservation();
            UE_LOG(LogTemp, Warning,
                TEXT("[External] Data timeout! No position update for %.1f seconds"), ExternalDataElapsed);
        }
    }

    if (HasLivePose())
    {
        UpdateExternalInterpolation(DeltaTime);
    }
}

void AAGVRobot::LookRight(float Value)
{
    AddControllerYawInput(Value);
}

void AAGVRobot::LookUp(float Value)
{
    AddControllerPitchInput(Value);
}

void AAGVRobot::SetupPlayerInputComponent(UInputComponent* PlayerInputComponent)
{
    Super::SetupPlayerInputComponent(PlayerInputComponent);

    // Camera viewing is allowed; local movement or object manipulation is not.
    PlayerInputComponent->BindAxis("LookRight", this, &AAGVRobot::LookRight);
    PlayerInputComponent->BindAxis("LookUp", this, &AAGVRobot::LookUp);
}

bool AAGVRobot::ApplyExternalGrabSuccess(EProductType ProductType)
{
    // A product type alone cannot identify a physical source shelf and slot.
    UE_LOG(LogTemp, Warning, TEXT("[%s] Ignoring grab without an observed source slot"), *GetAGVId());
    return false;
}

void AAGVRobot::SetObservedVisible(bool bVisible)
{
    SetActorHiddenInGame(!bVisible);
    if (IsValid(HeldActor))
    {
        HeldActor->SetActorHiddenInGame(!bVisible);
    }
}

bool AAGVRobot::ClearExternalCargoVisual()
{
    // The observed product no longer belongs to this robot. Do not drop a stale
    // visual into the scene or transfer it to an inferred shelf.
    if (IsValid(HeldActor) && !HeldActor->Destroy())
    {
        return false;
    }
    HeldActor = nullptr;
    bRestoredCargo = false;
    return true;
}

bool AAGVRobot::RestoreExternalCargo(const TOptional<EProductType>& ProductType)
{
    if (!GetWorld() || !IsValid(GrabPoint))
    {
        return false;
    }

    if (!ProductType.IsSet())
    {
        return ClearExternalCargoVisual();
    }
    if (IsValid(HeldActor) && HeldActor->bIsGrabbed && HeldActor->GetProductType() == ProductType.GetValue())
    {
        bRestoredCargo = true;
        return true;
    }

    TSubclassOf<AAGVGrabbableObject> ProductClass;
    for (TActorIterator<AAGVDisplayShelf> It(GetWorld()); It; ++It)
    {
        if (IsValid(*It))
        {
            ProductClass = (*It)->GetProductClass(ProductType.GetValue());
            if (ProductClass)
            {
                break;
            }
        }
    }
    if (!ProductClass)
    {
        return false;
    }

    FActorSpawnParameters SpawnParams;
    SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
    AAGVGrabbableObject* Product = GetWorld()->SpawnActor<AAGVGrabbableObject>(
        ProductClass, GrabPoint->GetComponentLocation(), GrabPoint->GetComponentRotation(), SpawnParams);
    if (!IsValid(Product))
    {
        return false;
    }
    Product->Grab(GrabPoint);
    if (!Product->bIsGrabbed || !ClearExternalCargoVisual())
    {
        Product->Destroy();
        return false;
    }

    HeldActor = Product;
    bRestoredCargo = true;
    HeldActor->SetActorHiddenInGame(!HasLivePose());
    return true;
}

bool AAGVRobot::ApplyExternalGrabSuccessAtSlot(
    AAGVDisplayShelf* SourceShelf,
    int32 SlotIndex,
    EProductType ProductType
)
{
    if (!GetWorld() ||
        !IsValid(GrabPoint) ||
        !IsValid(SourceShelf) ||
        SlotIndex < 0 || SlotIndex >= 4)
    {
        return false;
    }

    // A reconnect state can already show the cargo before its exact slot
    // action arrives. Only replace a visual restored from that observation.
    const bool bMatchingRestoredCargo = bRestoredCargo && IsValid(HeldActor)
        && HeldActor->GetProductType() == ProductType;
    if (IsValid(HeldActor) && !bMatchingRestoredCargo)
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] Already holding a product"),
            *GetAGVId());

        return false;
    }

    AAGVGrabbableObject* Product =
        SourceShelf->GetProductAtSlot(SlotIndex);

    if (!IsValid(Product))
    {
        if (bMatchingRestoredCargo)
        {
            bRestoredCargo = false;
            return true; // The inventory snapshot already reflects the pick.
        }
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] GRAB FAILED: Empty slot"),
            *GetAGVId());

        return false;
    }

    if (Product->bIsGrabbed)
    {
        return false;
    }

    // Validate product type
    if (Product->GetProductType() != ProductType)
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] GRAB FAILED: Product type mismatch"),
            *GetAGVId());

        return false;
    }

    // Attach the known source product, replacing the reconstructed visual.
    if (bMatchingRestoredCargo && !ClearExternalCargoVisual())
    {
        return false;
    }
    Product->Grab(GrabPoint);

    if (!Product->bIsGrabbed)
    {
        return false;
    }

    HeldActor = Product;
    bRestoredCargo = false;
    HeldActor->SetActorHiddenInGame(!HasLivePose());

    // Update shelf occupancy
    if (!SourceShelf->RemoveProductFromSlot(Product))
    {
        UE_LOG(LogTemp, Error,
            TEXT("[%s] Shelf occupancy update failed"),
            *GetAGVId());
    }

    UE_LOG(LogTemp, Log,
        TEXT("[%s] GRAB SUCCESS: Shelf=%s, Slot=%d, Type=%d"),
        *GetAGVId(),
        *SourceShelf->GetShelfId(),
        SlotIndex,
        static_cast<int32>(ProductType));

    return true;
}

// A released object has no authoritative shelf position. Remove the
// carried visual and wait for the independent shelf inventory feed.
bool AAGVRobot::ApplyExternalReleaseSuccess()
{
    return ClearExternalCargoVisual();
}

bool AAGVRobot::ApplyExternalPlaceSuccess(
    AAGVDisplayShelf* TargetShelf,
    int32 SlotIndex
)
{
    UE_LOG(LogTemp, Warning,
        TEXT("[%s] PLACE EVENT RECEIVED: Shelf=%s, Slot=%d"),
        *GetAGVId(),
        IsValid(TargetShelf)
        ? *TargetShelf->GetShelfId()
        : TEXT("NONE"),
        SlotIndex);

    // 외부 데이터 연동 모드 확인
    // 상품을 들고 있는지 확인
    if (!IsValid(HeldActor))
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] PLACE FAILED: HeldActor is NULL"),
            *GetAGVId());

        return false;
    }

    // 대상 선반 확인
    if (!IsValid(TargetShelf))
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] PLACE FAILED: TargetShelf is NULL"),
            *GetAGVId());

        return false;
    }

    // 상품 종류 확인
    if (!TargetShelf->CanAcceptProduct(
        HeldActor->GetProductType(),
        SlotIndex))
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] PLACE FAILED: Product Type Mismatch"),
            *GetAGVId());

        return false;
    }

    // 슬롯 점유 확인
    if (TargetShelf->IsSlotOccupied(SlotIndex))
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] PLACE FAILED: Slot %d Occupied"),
            *GetAGVId(),
            SlotIndex);

        return false;
    }

    // 선반에 상품 적재
    const bool bPlaced =
        TargetShelf->PlaceProductAtSlot(
            HeldActor,
            SlotIndex
        );

    if (!bPlaced)
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[%s] PLACE FAILED: PlaceProductAtSlot returned false"),
            *GetAGVId());

        return false;
    }

    // 적재 성공
    HeldActor = nullptr;
    bRestoredCargo = false;

    UE_LOG(LogTemp, Warning,
        TEXT("[%s] PLACE SUCCESS: Shelf=%s, Slot=%d"),
        *GetAGVId(),
        *TargetShelf->GetShelfId(),
        SlotIndex);

    return true;
}

bool AAGVRobot::ApplyExternalPlaceResult(AAGVDisplayShelf* TargetShelf,
    int32 SlotIndex, EProductType ProductType)
{
    if (!IsValid(TargetShelf)
        || !TargetShelf->CanAcceptProduct(ProductType, SlotIndex)
        || (IsValid(HeldActor) && HeldActor->GetProductType() != ProductType))
    {
        return false;
    }

    // During reconnect an explicit empty-cargo observation or the inventory
    // snapshot can already reflect this confirmed placement. Do not overwrite
    // an occupied slot with a different product or spawn a duplicate.
    AAGVGrabbableObject* Existing = TargetShelf->GetProductAtSlot(SlotIndex);
    if (IsValid(Existing))
    {
        return !Existing->bIsGrabbed && Existing->GetProductType() == ProductType
            && ClearExternalCargoVisual();
    }
    if (IsValid(HeldActor))
    {
        return ApplyExternalPlaceSuccess(TargetShelf, SlotIndex);
    }
    return TargetShelf->SetSlotProduct(SlotIndex, ProductType);
}

bool AAGVRobot::CanGrabObject() const
{
    return false;
}

bool AAGVRobot::IsHoldingObject() const
{
    return IsValid(HeldActor);
}

bool AAGVRobot::StartSimulationRoute(const FString& StartId, const FString& DestinationId)
{
    // Retained as an inert Blueprint entry point for the original robot asset.
    return false;
}

bool AAGVRobot::StartServerRoute(const TArray<FString>& NodeIds, const FString& ReleasedUntil)
{
    return false;
}

void AAGVRobot::StopSimulationRoute()
{
}

void AAGVRobot::UpdateServerState(
    const FString& InStatus,
    const FString& InCurrentNode,
    float InBattery)
{
    UpdateServerObservation(InStatus, InCurrentNode, InBattery, true);
}

void AAGVRobot::UpdateServerObservation(const FString& InStatus, const FString& InCurrentNode,
    float InBattery, bool bInBatteryKnown)
{
    ServerStatus = InStatus;
    ServerCurrentNode = InCurrentNode;
    bServerBatteryKnown = bInBatteryKnown && FMath::IsFinite(InBattery);
    if (bServerBatteryKnown)
    {
        ServerBattery = FMath::Clamp(InBattery, 0.0f, 100.0f);
        UE_LOG(LogTemp, Warning, TEXT("Server state updated: status=%s, node=%s, battery=%.1f"),
            *ServerStatus, *ServerCurrentNode, ServerBattery);
    }
    else
    {
        UE_LOG(LogTemp, Warning, TEXT("Server state updated: status=%s, node=%s, battery=unknown"),
            *ServerStatus, *ServerCurrentNode);
    }
}

void AAGVRobot::InvalidateExternalObservation()
{
    SetObservedVisible(false);
    bServerPositionValid = false;
    bExternalDataReceived = false;
    bExternalDataStale = true;
    bExternalRotating = false;
    bExternalInterpolating = false;
    bExternalPoseInitialized = false;
}

void AAGVRobot::NotifyExternalDisconnected()
{
    UpdateServerObservation(TEXT("offline"), FString(), 0.0f, false);
    InvalidateExternalObservation();
}

void AAGVRobot::UpdateExternalPosition(const FString& NodeId)
{
    if (!IsValid(MapLoader))
    {
        for (TActorIterator<AWarehouseMapLoader> It(GetWorld()); It; ++It)
        {
            MapLoader = *It;
            break;
        }
    }

    if (!IsValid(MapLoader) || MapLoader->Nodes.IsEmpty())
    {
        UE_LOG(LogTemp, Warning,
            TEXT("External: warehouse map not loaded"));
        InvalidateExternalObservation();
        return;
    }

    const FWarehouseNode* TargetNode =
        MapLoader->Nodes.FindByPredicate(
            [&NodeId](const FWarehouseNode& Node)
            {
                return Node.Id == NodeId;
            });

    if (!TargetNode)
    {
        UE_LOG(LogTemp, Warning,
            TEXT("External: node not found %s"), *NodeId);
        InvalidateExternalObservation();
        return;
    }

    FVector TargetPosition = TargetNode->Position;

    // AGV의 현재 높이는 유지
    TargetPosition.Z = GetActorLocation().Z;

    SetActorLocation(TargetPosition, false);

    // A node-only report is fresh position data too. Do not interpolate
    // toward an old full-pose target on the next Tick.
    ExternalDataElapsed = 0.0f;
    bExternalDataReceived = true;
    bExternalDataStale = false;
    bServerPositionValid = true;
    bExternalPoseInitialized = true;
    bExternalRotating = false;
    bExternalInterpolating = false;
    ExternalTargetPosition = TargetPosition;
    ExternalTargetRotation = GetActorRotation();
    SetObservedVisible(true);

    UE_LOG(LogTemp, Warning,
        TEXT("External position updated: %s"), *NodeId);
}

void AAGVRobot::UpdateExternalPose(
    float X,
    float Y,
    float Yaw)
{
    if (!FMath::IsFinite(X) || !FMath::IsFinite(Y) || !FMath::IsFinite(Yaw))
    {
        InvalidateExternalObservation();
        return;
    }
    ExternalDataElapsed = 0.0f;
    bExternalDataReceived = true;
    bServerPositionValid = true;

    if (bExternalDataStale)
    {
        bExternalDataStale = false;

        UE_LOG(
            LogTemp,
            Warning,
            TEXT("[External] Data connection restored")
        );
    }

    const FVector NewTargetPosition(
        X * ExternalPositionScale,
        Y * ExternalPositionScale,
        GetActorLocation().Z
    );

    const FRotator NewTargetRotation(
        0.0f,
        Yaw,
        0.0f
    );

    // 첫 좌표 수신 시 즉시 초기 위치 설정
    if (!bExternalPoseInitialized)
    {
        SetActorLocation(NewTargetPosition, false);
        SetActorRotation(NewTargetRotation);

        ExternalTargetPosition = NewTargetPosition;
        ExternalTargetRotation = NewTargetRotation;

        bExternalPoseInitialized = true;
        bExternalRotating = false;
        bExternalInterpolating = false;
        SetObservedVisible(true);

        return;
    }

    // 새로운 JSON 좌표를 목표 위치로 갱신
    ExternalTargetPosition = NewTargetPosition;
    ExternalTargetRotation = NewTargetRotation;

    // 기존 회전 후 이동 방식 비활성화
    bExternalRotating = false;

    // 이동 및 회전을 Tick에서 함께 처리
    bExternalInterpolating = true;
}

void AAGVRobot::UpdateExternalInterpolation(float DeltaTime)
{
    if (!bExternalPoseInitialized || !bExternalDataReceived)
    {
        return;
    }

    // 통신이 끊겼으면 마지막 위치 유지
    if (bExternalDataStale)
    {
        return;
    }

    const FVector CurrentPosition = GetActorLocation();
    const FRotator CurrentRotation = GetActorRotation();

    // 위치 추종 속도
    constexpr float PositionInterpSpeed = 15.0f;

    // 회전 추종 속도
    constexpr float RotationInterpSpeed = 15.0f;

    // 목표 위치로 부드럽게 이동
    const FVector NewPosition = FMath::VInterpTo(
        CurrentPosition,
        ExternalTargetPosition,
        DeltaTime,
        PositionInterpSpeed
    );

    // 목표 방향으로 부드럽게 회전
    const FRotator NewRotation = FMath::RInterpTo(
        CurrentRotation,
        ExternalTargetRotation,
        DeltaTime,
        RotationInterpSpeed
    );

    SetActorLocation(NewPosition, false);
    SetActorRotation(NewRotation);

    const float PositionDifference = FVector::Dist2D(
        NewPosition,
        ExternalTargetPosition
    );

    const float RotationDifference = FMath::Abs(
        FMath::FindDeltaAngleDegrees(
            NewRotation.Yaw,
            ExternalTargetRotation.Yaw
        )
    );

    // 충분히 가까워지면 정확한 목표 좌표로 정렬
    if (PositionDifference <= 0.5f &&
        RotationDifference <= 0.5f)
    {
        SetActorLocation(ExternalTargetPosition, false);
        SetActorRotation(ExternalTargetRotation);

        bExternalInterpolating = false;
    }
    else
    {
        bExternalInterpolating = true;
    }
}

void AAGVRobot::ResetExternalPoseInitialization()
{
    InvalidateExternalObservation();
    ExternalRotationElapsed = 0.0f;
    ExternalInterpolationElapsed = 0.0f;

    UE_LOG(LogTemp, Warning,
        TEXT("[External] Pose initialization reset"));
}