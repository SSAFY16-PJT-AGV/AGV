
#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "AGVGrabbableObject.h"
#include "AGVDisplayShelf.generated.h"

class USceneComponent;
class UStaticMeshComponent;

UENUM(BlueprintType)
enum class EShelfMode : uint8
{
    SingleType,
    Mixed,
    FixedSlots
};

UCLASS()
class AGVSIMULATION_API AAGVDisplayShelf : public AActor
{
    GENERATED_BODY()

public:
    AAGVDisplayShelf();

    UFUNCTION(BlueprintCallable,
        Category = "Shelf|Inventory")
    bool SetSlotProduct(
        int32 SlotIndex,
        EProductType ProductType
    );

    UFUNCTION(BlueprintCallable,
        Category = "Shelf|Inventory")
    bool ClearSlotProduct(int32 SlotIndex);

    UFUNCTION(BlueprintPure, Category = "Shelf|Inventory")
    AAGVGrabbableObject* GetProductAtSlot(
        int32 SlotIndex
    ) const;

    // Successful inventory messages on the current socket. This does not
    // assert camera freshness when the server has no new observation.
    UFUNCTION(BlueprintPure, Category = "Shelf|Inventory")
    bool HasReceivedInventoryObservation(int32 SlotIndex) const;

    bool SetObservedSlotProduct(int32 SlotIndex, EProductType ProductType);
    void RecordInventoryObservation(int32 SlotIndex, bool bApplied);
    void ResetInventoryObservationReceipts();

    // Read the configured visual class without touching any occupied slot.
    TSubclassOf<AAGVGrabbableObject> GetObservedProductClass(EProductType ProductType) const
    {
        return ProductClasses.FindRef(ProductType);
    }

protected:
    // 진열대 중심
    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Shelf")
    USceneComponent* ShelfRoot;

    // 완성형 선반 Static Mesh
    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Shelf")
    TObjectPtr<UStaticMeshComponent> ShelfMesh;

    // 상품을 배치할 6개 슬롯
    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Shelf")
    TArray<TObjectPtr<USceneComponent>> Slots;

    // 진열대가 취급하는 상품 종류
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Shelf")
    EProductType ShelfProductType = EProductType::Milk;


    // 초기 상품이 배치될 슬롯 번호
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Shelf|Initial")
    TArray<int32> InitialOccupiedSlots;

    // 초기 상품으로 생성할 블루프린트 클래스
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Shelf|Initial")
    TSubclassOf<AAGVGrabbableObject> InitialProductClass;

    UPROPERTY(EditAnywhere, BlueprintReadWrite,
        Category = "Shelf|Inventory")
    TMap<EProductType, TSubclassOf<AAGVGrabbableObject>>
        ProductClasses;

    // 슬롯별 현재 상품
    UPROPERTY(VisibleInstanceOnly, BlueprintReadOnly, Category = "Shelf|Slots")
    TArray<TObjectPtr<AAGVGrabbableObject>> OccupiedSlots;

    virtual void BeginPlay() override;


public:
    // 선반 고유 ID
    UPROPERTY(EditInstanceOnly, BlueprintReadOnly, Category = "Shelf|Identity")
    FString ShelfId = TEXT("");

    // 선반 ID 반환
    UFUNCTION(BlueprintPure, Category = "Shelf|Identity")
    FString GetShelfId() const
    {
        return ShelfId;
    }

    UFUNCTION(BlueprintPure, Category = "Shelf")
    EProductType GetShelfProductType() const
    {
        return ShelfProductType;
    }

    UPROPERTY(EditAnywhere, BlueprintReadWrite,
        Category = "Shelf")
    EShelfMode ShelfMode = EShelfMode::SingleType;

    UPROPERTY(EditAnywhere, BlueprintReadWrite,
        Category = "Shelf")
    TArray<EProductType> SlotProductTypes;

    UFUNCTION(BlueprintPure, Category = "Shelf")
    FVector GetSlotWorldLocation(int32 SlotIndex) const;

    UFUNCTION(BlueprintPure, Category = "Shelf")
    bool IsSlotOccupied(int32 SlotIndex) const;

    // 상품이 어느 슬롯에 있는지 검색
    int32 FindProductSlot(
        const AAGVGrabbableObject* Product
    ) const;

    // 상품을 집었을 때 슬롯 비우기
    bool RemoveProductFromSlot(
        AAGVGrabbableObject* Product
    );

    // 조준 위치에서 가장 가까운 슬롯 검색
    int32 FindNearestSlot(const FVector& WorldLocation) const;

    // 지정한 슬롯에 상품 진열
    bool PlaceProductAtSlot(
        AAGVGrabbableObject* Product,
        int32 SlotIndex
    );

    // 지정된 상품 종류에 맞는 첫 번째 빈 슬롯 검색
    UFUNCTION(BlueprintPure, Category = "Shelf|Slots")
    int32 FindFirstEmptySlot(EProductType ProductType) const;

    UFUNCTION(BlueprintPure, Category = "Shelf")
    bool CanAcceptProduct(
        EProductType ProductType,
        int32 SlotIndex
    ) const;

private:
    bool SetSlotProductInternal(int32 SlotIndex, EProductType ProductType,
        bool bEnforceShelfPolicy);
    bool bLiveInventoryMode = false;
    UPROPERTY(VisibleInstanceOnly, Category = "Shelf|Inventory")
    TArray<bool> InventoryObservationReceived;
};
