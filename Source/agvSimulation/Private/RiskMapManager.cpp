#include "RiskMapManager.h"

#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "Engine/World.h"
#include "HAL/PlatformTime.h"

ARiskMapManager::ARiskMapManager()
{
    PrimaryActorTick.bCanEverTick = false;
}

void ARiskMapManager::BeginPlay()
{
    Super::BeginPlay();

    InitializeRiskMap();
}

bool ARiskMapManager::InitializeRiskMap()
{
    const FString MapPath = FPaths::Combine(
        FPaths::ProjectContentDir(),
        TEXT("Data/warehouse_map.json")
    );

    FString JsonString;

    if (!FFileHelper::LoadFileToString(JsonString, *MapPath))
    {
        UE_LOG(
            LogTemp,
            Error,
            TEXT("[RiskMap] Failed to load: %s"),
            *MapPath
        );

        return false;
    }

    TSharedPtr<FJsonObject> JsonObject;

    TSharedRef<TJsonReader<>> Reader =
        TJsonReaderFactory<>::Create(JsonString);

    if (!FJsonSerializer::Deserialize(Reader, JsonObject)
        || !JsonObject.IsValid())
    {
        UE_LOG(LogTemp, Error, TEXT("[RiskMap] Invalid JSON"));
        return false;
    }

    FString CoordinateUnit;

    if (!JsonObject->TryGetStringField(
        TEXT("coordinate_unit"), CoordinateUnit)
        || CoordinateUnit != TEXT("meter"))
    {
        UE_LOG(LogTemp, Error, TEXT("[RiskMap] Invalid coordinate unit"));
        return false;
    }

    const TArray<TSharedPtr<FJsonValue>>* Nodes = nullptr;

    if (!JsonObject->TryGetArrayField(TEXT("nodes"), Nodes)
        || Nodes == nullptr
        || Nodes->IsEmpty())
    {
        UE_LOG(LogTemp, Error, TEXT("[RiskMap] No nodes found"));
        return false;
    }

    FVector2D NewMin(1.0e30, 1.0e30);
    FVector2D NewMax(-1.0e30, -1.0e30);

    for (const TSharedPtr<FJsonValue>& NodeValue : *Nodes)
    {
        if (!NodeValue.IsValid()
            || NodeValue->Type != EJson::Object)
        {
            return false;
        }

        const TSharedPtr<FJsonObject> Node =
            NodeValue->AsObject();

        double X = 0.0;
        double Y = 0.0;

        if (!Node.IsValid()
            || !Node->TryGetNumberField(TEXT("x"), X)
            || !Node->TryGetNumberField(TEXT("y"), Y)
            || !FMath::IsFinite(X)
            || !FMath::IsFinite(Y))
        {
            return false;
        }

        NewMin.X = FMath::Min(NewMin.X, X);
        NewMin.Y = FMath::Min(NewMin.Y, Y);

        NewMax.X = FMath::Max(NewMax.X, X);
        NewMax.Y = FMath::Max(NewMax.Y, Y);
    }

    if (!FMath::IsFinite(CellSizeMeters)
        || CellSizeMeters <= 0.0f)
    {
        UE_LOG(LogTemp, Error, TEXT("[RiskMap] Invalid cell size"));
        return false;
    }

    const double Width = (NewMax.X - NewMin.X) / CellSizeMeters;
    const double Height = (NewMax.Y - NewMin.Y) / CellSizeMeters;

    if (Width <= 0.0 || Height <= 0.0
        || Width > 10000.0 || Height > 10000.0)
    {
        return false;
    }

    const int32 NewWidth = FMath::CeilToInt(Width);
    const int32 NewHeight = FMath::CeilToInt(Height);

    if (static_cast<int64>(NewWidth) * NewHeight > 1000000)
    {
        UE_LOG(LogTemp, Error, TEXT("[RiskMap] Grid too large"));
        return false;
    }

    MapMin = NewMin;
    MapMax = NewMax;

    GridWidth = NewWidth;
    GridHeight = NewHeight;

    ResetRiskMap();

    UE_LOG(
        LogTemp,
        Display,
        TEXT("[RiskMap] Map loaded successfully")
    );

    UE_LOG(
        LogTemp,
        Display,
        TEXT("[RiskMap] Map Min: %.3f, %.3f"),
        MapMin.X,
        MapMin.Y
    );

    UE_LOG(
        LogTemp,
        Display,
        TEXT("[RiskMap] Map Max: %.3f, %.3f"),
        MapMax.X,
        MapMax.Y
    );

    UE_LOG(
        LogTemp,
        Display,
        TEXT("[RiskMap] Grid: %d x %d, Total: %d"),
        GridWidth,
        GridHeight,
        Cells.Num()
    );

    return true;
}

int32 ARiskMapManager::GetCellIndex(
    float X,
    float Y
) const
{
    if (GridWidth <= 0 || GridHeight <= 0
        || !FMath::IsFinite(X)
        || !FMath::IsFinite(Y))
    {
        return INDEX_NONE;
    }

    constexpr double Tolerance = 0.000001;

    if (X < MapMin.X - Tolerance
        || X > MapMax.X + Tolerance
        || Y < MapMin.Y - Tolerance
        || Y > MapMax.Y + Tolerance)
    {
        return INDEX_NONE;
    }

    const int32 GridX = FMath::Clamp(
        FMath::FloorToInt(
            (X - MapMin.X) / CellSizeMeters
        ),
        0,
        GridWidth - 1
    );

    const int32 GridY = FMath::Clamp(
        FMath::FloorToInt(
            (Y - MapMin.Y) / CellSizeMeters
        ),
        0,
        GridHeight - 1
    );

    return GridY * GridWidth + GridX;
}

bool ARiskMapManager::UpdateRisk(
    float X,
    float Y,
    float DistanceCm,
    int32 Risk,
    const FString& Status
)
{
    if (Status == TEXT("UNKNOWN")
        || !FMath::IsFinite(DistanceCm)
        || DistanceCm < 2.0f
        || DistanceCm >= 199.0f
        || Risk < 0
        || Risk > 100)
    {
        return false;
    }

    const int32 Index = GetCellIndex(X, Y);

    if (!Cells.IsValidIndex(Index))
    {
        return false;
    }

    FRiskMapCell& Cell = Cells[Index];

    Cell.Risk = Risk;
    Cell.bMeasured = true;
    Cell.Status = Status;
    Cell.DistanceCm = DistanceCm;

    Cell.LastUpdated = GetWorld()
        ? GetWorld()->GetTimeSeconds()
        : -1.0f;

    return true;
}

FLinearColor ARiskMapManager::GetCellColor(
    int32 Index
) const
{
    if (!Cells.IsValidIndex(Index))
    {
        return FLinearColor::Gray;
    }

    const FRiskMapCell& Cell = Cells[Index];

    if (!Cell.bMeasured || Cell.Risk == 0)
    {
        return FLinearColor(0.1f, 0.65f, 0.2f);
    }

    if (Cell.Risk <= 25)
    {
        return FLinearColor(0.55f, 0.8f, 0.1f);
    }

    if (Cell.Risk <= 50)
    {
        return FLinearColor(1.0f, 0.85f, 0.0f);
    }

    if (Cell.Risk <= 75)
    {
        return FLinearColor(1.0f, 0.35f, 0.0f);
    }

    return FLinearColor(0.9f, 0.05f, 0.05f);
}

void ARiskMapManager::ResetRiskMap()
{
    Cells.Init(
        FRiskMapCell(),
        GridWidth * GridHeight
    );
}

void ARiskMapManager::UpdateRobotPose(const FString& Id, float X, float Y, float Yaw, bool bYawKnown, bool bLive)
{
    if (Id.IsEmpty() || !FMath::IsFinite(X) || !FMath::IsFinite(Y) || !FMath::IsFinite(Yaw)) return;
    FRiskMapRobotPose& Pose = RobotPoses.FindOrAdd(Id);
    Pose.Position = FVector2D(X, Y);
    Pose.Yaw = FMath::UnwindDegrees(Yaw);
    Pose.bYawKnown = bYawKnown;
    // The server invalidates live poses explicitly. Also cover a stalled socket.
    Pose.ExpiresAt = bLive ? FPlatformTime::Seconds() + 3.0 : 0.0;
}
