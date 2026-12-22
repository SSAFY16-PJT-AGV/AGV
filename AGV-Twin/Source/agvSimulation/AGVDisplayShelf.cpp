
#include "AGVDisplayShelf.h"
#include "Components/SceneComponent.h"
#include "Components/StaticMeshComponent.h"
#include "AGVGrabbableObject.h"
#include "Engine/World.h"
#include "HAL/PlatformMisc.h"

AAGVDisplayShelf::AAGVDisplayShelf()
{
    PrimaryActorTick.bCanEverTick = false;

    // 1. 루트 컴포넌트 생성
    ShelfRoot = CreateDefaultSubobject<USceneComponent>(
        TEXT("ShelfRoot")
    );

    RootComponent = ShelfRoot;

    // 2. 완성형 선반 메시 컴포넌트 생성
    ShelfMesh = CreateDefaultSubobject<UStaticMeshComponent>(
        TEXT("ShelfMesh")
    );

    ShelfMesh->SetupAttachment(ShelfRoot);

    // Static Mesh 에셋은 블루프린트에서 지정
    ShelfMesh->SetCollisionEnabled(
        ECollisionEnabled::QueryAndPhysics
    );

    // 3. 상품 적재 슬롯 4개 생성 (1층 4열)
    for (int32 i = 0; i < 4; i++)
    {
        const FName SlotName(
            *FString::Printf(TEXT("Slot_%d"), i)
        );

        USceneComponent* Slot =
            CreateDefaultSubobject<USceneComponent>(SlotName);

        Slot->SetupAttachment(ShelfRoot);

        // 상품 중심 간격: 50uu
        const float X = 0.0f;
        const float Y = -75.0f + i * 50.0f;
        const float Z = 10.0f;

        Slot->SetRelativeLocation(
            FVector(X, Y, Z)
        );

        Slots.Add(Slot);
    }

    // 4. 슬롯 점유 상태 초기화
    OccupiedSlots.Init(nullptr, Slots.Num());
}

FVector AAGVDisplayShelf::GetSlotWorldLocation(
    int32 SlotIndex
) const
{
    if (Slots.IsValidIndex(SlotIndex) &&
        IsValid(Slots[SlotIndex]))
    {
        return Slots[SlotIndex]->GetComponentLocation();
    }

    return GetActorLocation();
}


void AAGVDisplayShelf::BeginPlay()
{
    Super::BeginPlay();

    ResetInventoryObservationReceipts();
    bLiveInventoryMode = FPlatformMisc::GetEnvironmentVariable(
        TEXT("AGV_TWIN_LIVE_INVENTORY")) == TEXT("1");

    // 슬롯 수만큼 초기화
    OccupiedSlots.Init(nullptr, Slots.Num());

    if (bLiveInventoryMode)
    {
        UE_LOG(LogTemp, Log,
            TEXT("[%s] Live inventory: waiting for server observations"),
            *ShelfId);
        return;
    }

    if (InitialOccupiedSlots.IsEmpty())
    {
        return;
    }

    if (!InitialProductClass)
    {
        UE_LOG(LogTemp, Warning,
            TEXT("%s: InitialProductClass is not set"),
            *GetName());
        return;
    }

    for (int32 SlotIndex : InitialOccupiedSlots)
    {
        if (!Slots.IsValidIndex(SlotIndex))
        {
            UE_LOG(LogTemp, Warning,
                TEXT("%s: Invalid slot index %d"),
                *GetName(), SlotIndex);
            continue;
        }

        // 중복 슬롯 방지
        if (IsSlotOccupied(SlotIndex))
        {
            continue;
        }

        const FVector SpawnLocation =
            Slots[SlotIndex]->GetComponentLocation();

        const FRotator SpawnRotation =
            Slots[SlotIndex]->GetComponentRotation();

        FActorSpawnParameters SpawnParams;
        SpawnParams.SpawnCollisionHandlingOverride =
            ESpawnActorCollisionHandlingMethod::AlwaysSpawn;

        AAGVGrabbableObject* Product =
            GetWorld()->SpawnActor<AAGVGrabbableObject>(
                InitialProductClass,
                SpawnLocation,
                SpawnRotation,
                SpawnParams
            );

        if (Product)
        {
            OccupiedSlots[SlotIndex] = Product;

            UE_LOG(LogTemp, Log,
                TEXT("%s: Product spawned at slot %d"),
                *GetName(), SlotIndex);
        }
    }
}

bool AAGVDisplayShelf::IsSlotOccupied(int32 SlotIndex) const
{
    return OccupiedSlots.IsValidIndex(SlotIndex)
        && IsValid(OccupiedSlots[SlotIndex]);
}

int32 AAGVDisplayShelf::FindProductSlot(
    const AAGVGrabbableObject* Product
) const
{
    if (!IsValid(Product))
    {
        return INDEX_NONE;
    }

    for (int32 i = 0; i < OccupiedSlots.Num(); i++)
    {
        if (OccupiedSlots[i] == Product)
        {
            return i;
        }
    }

    return INDEX_NONE;
}

bool AAGVDisplayShelf::RemoveProductFromSlot(
    AAGVGrabbableObject* Product
)
{
    const int32 SlotIndex = FindProductSlot(Product);

    if (SlotIndex == INDEX_NONE)
    {
        return false;
    }

    OccupiedSlots[SlotIndex] = nullptr;

    UE_LOG(
        LogTemp,
        Log,
        TEXT("%s: Slot %d is now EMPTY"),
        *GetName(),
        SlotIndex
    );

    return true;
}

int32 AAGVDisplayShelf::FindNearestSlot(
    const FVector& WorldLocation
) const
{
    int32 NearestIndex = INDEX_NONE;
    float NearestDistance = TNumericLimits<float>::Max();

    for (int32 i = 0; i < Slots.Num(); i++)
    {
        if (!IsValid(Slots[i]))
        {
            continue;
        }

        const float Distance = FVector::DistSquared(
            WorldLocation,
            Slots[i]->GetComponentLocation()
        );

        if (Distance < NearestDistance)
        {
            NearestDistance = Distance;
            NearestIndex = i;
        }
    }

    return NearestIndex;
}

bool AAGVDisplayShelf::PlaceProductAtSlot(
    AAGVGrabbableObject* Product,
    int32 SlotIndex
)
{
    if (!IsValid(Product) ||
        !Slots.IsValidIndex(SlotIndex) ||
        !IsValid(Slots[SlotIndex]))
    {
        return false;
    }

    // 상품 종류가 다르면 거부
    if (!CanAcceptProduct(
        Product->GetProductType(),
        SlotIndex))
    {
        return false;
    }

    // 이미 상품이 있으면 거부
    if (IsSlotOccupied(SlotIndex))
    {
        return false;
    }

    Product->Release();

    UStaticMeshComponent* Mesh =
        Product->FindComponentByClass<UStaticMeshComponent>();

    if (Mesh)
    {
        Mesh->SetSimulatePhysics(false);
        Mesh->SetEnableGravity(false);
    }

    Product->SetActorLocationAndRotation(
        Slots[SlotIndex]->GetComponentLocation(),
        Slots[SlotIndex]->GetComponentRotation(),
        false,
        nullptr,
        ETeleportType::TeleportPhysics
    );

    OccupiedSlots[SlotIndex] = Product;

    UE_LOG(LogTemp, Log,
        TEXT("%s: Product placed at slot %d"),
        *GetName(), SlotIndex);

    return true;
}

int32 AAGVDisplayShelf::FindFirstEmptySlot(
    EProductType ProductType
) const
{
    for (int32 i = 0; i < Slots.Num(); i++)
    {
        if (!CanAcceptProduct(ProductType, i))
        {
            continue;
        }

        if (!IsSlotOccupied(i))
        {
            return i;
        }
    }

    return INDEX_NONE;
}

bool AAGVDisplayShelf::CanAcceptProduct(
    EProductType ProductType,
    int32 SlotIndex
) const
{
    if (!Slots.IsValidIndex(SlotIndex) ||
        !IsValid(Slots[SlotIndex]))
    {
        return false;
    }

    switch (ShelfMode)
    {
    case EShelfMode::SingleType:
        return ProductType == ShelfProductType;

    case EShelfMode::Mixed:
        return true;

    case EShelfMode::FixedSlots:
        return SlotProductTypes.IsValidIndex(SlotIndex)
            && SlotProductTypes[SlotIndex] == ProductType;

    default:
        return false;
    }
}

bool AAGVDisplayShelf::HasReceivedInventoryObservation(int32 SlotIndex) const
{
    return InventoryObservationReceived.IsValidIndex(SlotIndex)
        && InventoryObservationReceived[SlotIndex];
}

void AAGVDisplayShelf::RecordInventoryObservation(int32 SlotIndex, bool bApplied)
{
    if (InventoryObservationReceived.IsValidIndex(SlotIndex))
    {
        InventoryObservationReceived[SlotIndex] = bApplied;
    }
}

void AAGVDisplayShelf::ResetInventoryObservationReceipts()
{
    InventoryObservationReceived.Init(false, Slots.Num());
}

bool AAGVDisplayShelf::SetSlotProduct(
    int32 SlotIndex,
    EProductType ProductType
)
{
    return SetSlotProductInternal(SlotIndex, ProductType, true);
}

bool AAGVDisplayShelf::SetObservedSlotProduct(
    int32 SlotIndex,
    EProductType ProductType
)
{
    // In a live twin, a misplaced product is still a physical observation.
    // Blueprint placement and robot placement keep their normal shelf policy.
    return SetSlotProductInternal(SlotIndex, ProductType, !bLiveInventoryMode);
}

TSubclassOf<AAGVGrabbableObject> AAGVDisplayShelf::GetProductClass(EProductType ProductType) const
{
    const TSubclassOf<AAGVGrabbableObject>* ProductClass = ProductClasses.Find(ProductType);
    if (!ProductClass || !(*ProductClass))
    {
        return TSubclassOf<AAGVGrabbableObject>();
    }

    const AAGVGrabbableObject* DefaultProduct = (*ProductClass)->GetDefaultObject<AAGVGrabbableObject>();
    return IsValid(DefaultProduct) && DefaultProduct->GetProductType() == ProductType
        ? *ProductClass : TSubclassOf<AAGVGrabbableObject>();
}

bool AAGVDisplayShelf::SetSlotProductInternal(
    int32 SlotIndex,
    EProductType ProductType,
    bool bEnforceShelfPolicy
)
{
    if (!GetWorld() ||
        !Slots.IsValidIndex(SlotIndex) ||
        !IsValid(Slots[SlotIndex]) ||
        !OccupiedSlots.IsValidIndex(SlotIndex))
    {
        return false;
    }

    if (bEnforceShelfPolicy && !CanAcceptProduct(ProductType, SlotIndex))
    {
        return false;
    }

    AAGVGrabbableObject* ExistingProduct =
        OccupiedSlots[SlotIndex];

    // Already synchronized
    if (IsValid(ExistingProduct))
    {
        if (ExistingProduct->bIsGrabbed)
        {
            return false;
        }

        if (ExistingProduct->GetProductType() ==
            ProductType)
        {
            return true;
        }
    }

    const TSubclassOf<AAGVGrabbableObject> ProductClass = GetProductClass(ProductType);
    if (!ProductClass)
    {
        UE_LOG(LogTemp, Warning, TEXT("[%s] Invalid product class: %d"),
            *ShelfId, static_cast<int32>(ProductType));
        return false;
    }

    FActorSpawnParameters SpawnParams;

    SpawnParams.SpawnCollisionHandlingOverride =
        ESpawnActorCollisionHandlingMethod::AlwaysSpawn;

    AAGVGrabbableObject* Product =
        GetWorld()->SpawnActor<AAGVGrabbableObject>(
            ProductClass,
            Slots[SlotIndex]->GetComponentLocation(),
            Slots[SlotIndex]->GetComponentRotation(),
            SpawnParams
        );

    if (!IsValid(Product))
    {
        return false;
    }

    UStaticMeshComponent* Mesh =
        Product->FindComponentByClass<
        UStaticMeshComponent>();

    if (Mesh)
    {
        Mesh->SetSimulatePhysics(false);
        Mesh->SetEnableGravity(false);
    }

    // Remove previous product after successful spawn
    if (IsValid(ExistingProduct))
    {
        ExistingProduct->Destroy();
    }

    OccupiedSlots[SlotIndex] = Product;

    UE_LOG(LogTemp, Log,
        TEXT("[%s] Inventory updated: Slot=%d, Type=%d"),
        *ShelfId,
        SlotIndex,
        static_cast<int32>(ProductType));

    return true;
}

bool AAGVDisplayShelf::ClearSlotProduct(
    int32 SlotIndex
)
{
    if (!Slots.IsValidIndex(SlotIndex) ||
        !OccupiedSlots.IsValidIndex(SlotIndex))
    {
        return false;
    }

    AAGVGrabbableObject* Product =
        OccupiedSlots[SlotIndex];

    if (IsValid(Product))
    {
        if (Product->bIsGrabbed)
        {
            return false;
        }

        Product->Destroy();
    }

    OccupiedSlots[SlotIndex] = nullptr;

    UE_LOG(LogTemp, Log,
        TEXT("[%s] Inventory cleared: Slot=%d"),
        *ShelfId,
        SlotIndex);

    return true;
}

AAGVGrabbableObject* AAGVDisplayShelf::GetProductAtSlot(
    int32 SlotIndex
) const
{
    if (!Slots.IsValidIndex(SlotIndex) ||
        !OccupiedSlots.IsValidIndex(SlotIndex))
    {
        return nullptr;
    }

    AAGVGrabbableObject* Product =
        OccupiedSlots[SlotIndex].Get();

    if (!IsValid(Product))
    {
        return nullptr;
    }

    return Product;
}