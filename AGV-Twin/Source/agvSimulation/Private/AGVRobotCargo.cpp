#include "../AGVRobot.h"
#include "../AGVDisplayShelf.h"
#include "../AGVGrabbableObject.h"
#include "AGVLocalEndpoint.h"
#include "Components/SceneComponent.h"
#include "Engine/World.h"
#include "EngineUtils.h"

bool AAGVRobot::HasAttachedCargo(EProductType ProductType) const
{
    return MovementMode == EAGVMovementMode::External && IsValid(GrabPoint) &&
        IsValid(HeldActor) && HeldActor->bIsGrabbed && HeldActor->GetProductType() == ProductType &&
        IsValid(HeldActor->GetRootComponent()) && HeldActor->GetRootComponent()->GetAttachParent() == GrabPoint;
}

void AAGVRobot::HideExternalCargo()
{
    // A place confirmation may still follow an unknown or stale observation.
    if (IsValid(HeldActor) && HasAttachedCargo(HeldActor->GetProductType()) && AGVLocal::IsLiveInventory())
    {
        HeldActor->SetActorHiddenInGame(true);
    }
}

void AAGVRobot::ClearExternalCargo()
{
    // Never drop a physics object or clear a shelf on an inventory snapshot.
    if (IsValid(HeldActor) && HasAttachedCargo(HeldActor->GetProductType()) && AGVLocal::IsLiveInventory())
    {
        HeldActor->SetActorHiddenInGame(true);
        if (HeldActor->Destroy())
        {
            HeldActor = nullptr;
            UE_LOG(LogTemp, Log, TEXT("[Cargo] Confirmed empty: AGV=%s"), *GetAGVId());
        }
    }
}

bool AAGVRobot::RestoreExternalCargo(EProductType ProductType)
{
    if (!HasLivePose() || !AGVLocal::IsLiveInventory() || !IsValid(GrabPoint) || !GetWorld())
    {
        return false;
    }
    if (HasAttachedCargo(ProductType))
    {
        if (HeldActor->IsHidden())
        {
            HeldActor->SetActorHiddenInGame(false);
            UE_LOG(LogTemp, Log, TEXT("[Cargo] Resumed: AGV=%s"), *GetAGVId());
        }
        return true;
    }

    // A new viewer can join after the pick. Use the same blueprint as shelf.inventory,
    // without consuming an arbitrary product from the level or replaying a grab.
    ClearExternalCargo();
    if (IsValid(HeldActor)) return false;
    UClass* VisualClass = nullptr;
    for (TActorIterator<AAGVDisplayShelf> It(GetWorld()); It; ++It)
    {
        if (!IsValid(*It)) continue;
        UClass* Candidate = It->GetObservedProductClass(ProductType).Get();
        if (!IsValid(Candidate)) continue;
        const AAGVGrabbableObject* Default = Candidate->GetDefaultObject<AAGVGrabbableObject>();
        if (!IsValid(Default) || Default->GetProductType() != ProductType) continue;
        if (VisualClass && VisualClass != Candidate) return false;
        VisualClass = Candidate;
    }
    if (!VisualClass) return false;

    FActorSpawnParameters Params;
    Params.ObjectFlags |= RF_Transient;
    Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
    AAGVGrabbableObject* Product = GetWorld()->SpawnActor<AAGVGrabbableObject>(
        VisualClass, GrabPoint->GetComponentLocation(), GrabPoint->GetComponentRotation(), Params);
    if (!IsValid(Product)) return false;
    Product->Grab(GrabPoint);
    HeldActor = Product;
    if (!HasAttachedCargo(ProductType))
    {
        HeldActor = nullptr;
        Product->Destroy();
        return false;
    }
    Product->SetActorHiddenInGame(false);
    UE_LOG(LogTemp, Log, TEXT("[Cargo] Restored: AGV=%s, Type=%d"), *GetAGVId(), static_cast<int32>(ProductType));
    return true;
}
