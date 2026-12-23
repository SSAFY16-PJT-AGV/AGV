#include "AGVCargoSnapshot.h"

#if WITH_DEV_AUTOMATION_TESTS
#include "Dom/JsonValue.h"
#include "Misc/AutomationTest.h"
#include "Misc/ScopeExit.h"
#include "../AGVRobot.h"
#include "../AGVDisplayShelf.h"
#include "AGVLocalEndpoint.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "UObject/UnrealType.h"

IMPLEMENT_SIMPLE_AUTOMATION_TEST(FAGVCargoSnapshotTest, "AGV.Twin.Cargo.Snapshot",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FAGVCargoSnapshotTest::RunTest(const FString& Parameters)
{
    using namespace AGVCargoSnapshot;
    FJsonObject Data;
    Data.SetStringField(TEXT("mode"), TEXT("external"));
    EProductType Product = EProductType::Red;
    TestTrue(TEXT("Legacy stream"), Read(Data, true, Product) == EUpdate::Ignore);
    Data.SetBoolField(TEXT("carrying_confirmed"), true);
    TestTrue(TEXT("Missing field never clears cargo"), Read(Data, true, Product) == EUpdate::Hide);
    Data.SetField(TEXT("carrying"), MakeShared<FJsonValueNull>());
    TestTrue(TEXT("Confirmed empty"), Read(Data, true, Product) == EUpdate::Clear);
    Data.SetBoolField(TEXT("carrying_confirmed"), false);
    TestTrue(TEXT("Pending place hides cargo without clearing it"), Read(Data, true, Product) == EUpdate::Hide);
    Data.SetStringField(TEXT("carrying"), TEXT("Milk"));
    TestTrue(TEXT("Unconfirmed pick"), Read(Data, true, Product) == EUpdate::Hide);
    Data.SetStringField(TEXT("carrying_confirmed"), TEXT("true"));
    TestTrue(TEXT("Reject string boolean"), Read(Data, true, Product) == EUpdate::Hide);
    Data.SetBoolField(TEXT("carrying_confirmed"), true);
    TestTrue(TEXT("Expired pose"), Read(Data, false, Product) == EUpdate::Hide);
    const auto CheckProduct = [this, &Data, &Product](const TCHAR* Name, EProductType Expected)
    {
        Data.SetStringField(TEXT("carrying"), Name);
        TestTrue(Name, Read(Data, true, Product) == EUpdate::Restore && Product == Expected);
    };
    CheckProduct(TEXT("Milk"), EProductType::Milk);
    CheckProduct(TEXT("Tissue"), EProductType::Tissue);
    CheckProduct(TEXT("Egg"), EProductType::Egg);
    CheckProduct(TEXT("Juice"), EProductType::Juice);
    Data.SetStringField(TEXT("carrying"), TEXT("unknown"));
    TestTrue(TEXT("Unrecognized product"), Read(Data, true, Product) == EUpdate::Hide);
    return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(FAGVCargoActorTest, "AGV.Twin.Cargo.ReconnectActor",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FAGVCargoActorTest::RunTest(const FString& Parameters)
{
    // Empty transient world, no game mode, network clients, play session or level edits.
    const FString PreviousMode = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_LIVE_INVENTORY"));
    const FString PreviousURL = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_URL"));
    FPlatformMisc::SetEnvironmentVar(TEXT("AGV_TWIN_LIVE_INVENTORY"), TEXT("1"));
    FPlatformMisc::SetEnvironmentVar(TEXT("AGV_TWIN_URL"), TEXT("ws://127.0.0.1:1/ws/digital-twin"));
    ON_SCOPE_EXIT
    {
        FPlatformMisc::SetEnvironmentVar(TEXT("AGV_TWIN_LIVE_INVENTORY"), *PreviousMode);
        FPlatformMisc::SetEnvironmentVar(TEXT("AGV_TWIN_URL"), *PreviousURL);
    };
    UWorld* World = UWorld::CreateWorld(EWorldType::Game, false);
    if (!TestNotNull(TEXT("Test world"), World)) return false;
    ON_SCOPE_EXIT { World->DestroyWorld(false); };
    UClass* ShelfBP = LoadClass<AAGVDisplayShelf>(nullptr, TEXT("/Game/Shelves/BP_DisplayShelf.BP_DisplayShelf_C"));
    if (!TestNotNull(TEXT("Project shelf blueprint"), ShelfBP)) return false;
    AAGVDisplayShelf* Shelf = World->SpawnActor<AAGVDisplayShelf>(ShelfBP, FVector(500,0,0), FRotator::ZeroRotator);
    AAGVRobot* Robot = World->SpawnActor<AAGVRobot>();
    if (!TestNotNull(TEXT("Shelf"), Shelf) || !TestNotNull(TEXT("Robot"), Robot)) return false;
    FEnumProperty* Mode = FindFProperty<FEnumProperty>(AAGVRobot::StaticClass(), TEXT("MovementMode"));
    if (!TestNotNull(TEXT("Movement mode"), Mode)) return false;
    *Mode->ContainerPtrToValuePtr<EAGVMovementMode>(Robot) = EAGVMovementMode::External;
    Robot->UpdateExternalPose(0.2f, 0.5f, 0.0f);
    for (const EProductType Product : { EProductType::Tissue, EProductType::Juice, EProductType::Egg, EProductType::Milk })
    {
        if (!TestTrue(TEXT("Restore project product"), Robot->RestoreExternalCargo(Product))) return false;
        TestTrue(TEXT("Attached to robot"), Robot->HasAttachedCargo(Product));
        TestTrue(TEXT("Never touch a shelf slot when restoring"), !Shelf->IsSlotOccupied(0));
    }
    TArray<AActor*> Before;
    Robot->GetAttachedActors(Before);
    if (!TestEqual(TEXT("Only one attached actor"), Before.Num(), 1)) return false;
    Robot->NotifyExternalDisconnected();
    TestTrue(TEXT("Offline hides the product"), Before[0]->IsHidden());
    TestFalse(TEXT("No restore without pose"), Robot->RestoreExternalCargo(EProductType::Milk));
    Robot->UpdateExternalPose(0.4f, 0.5f, 0.0f);
    TestTrue(TEXT("Rejoin"), Robot->RestoreExternalCargo(EProductType::Milk));
    TestFalse(TEXT("Same product becomes visible"), Before[0]->IsHidden());
    TestTrue(TEXT("Duplicate snapshot"), Robot->RestoreExternalCargo(EProductType::Milk));
    TArray<AActor*> After;
    Robot->GetAttachedActors(After);
    TestTrue(TEXT("No duplicate actors"), Before == After);
    Robot->HideExternalCargo();
    TestTrue(TEXT("Place restored product"), Robot->ApplyExternalPlaceSuccess(Shelf, 0));
    TestTrue(TEXT("Placed product visible"), Shelf->IsSlotOccupied(0) && !Before[0]->IsHidden());
    TestFalse(TEXT("No longer held"), Robot->IsHoldingObject());
    TestTrue(TEXT("Another verified load"), Robot->RestoreExternalCargo(EProductType::Milk));
    Robot->ClearExternalCargo();
    TestFalse(TEXT("Confirmed empty clears load"), Robot->IsHoldingObject());
    TestTrue(TEXT("Placed slot retained"), Shelf->IsSlotOccupied(0));
    return true;
}
#endif
