
#include "RiskMapWidget.h"
#include "RiskMapManager.h"

#include "Kismet/GameplayStatics.h"
#include "Rendering/DrawElements.h"
#include "Styling/CoreStyle.h"

#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"

void URiskMapWidget::NativeConstruct()
{
    Super::NativeConstruct();

    ForceVolatile(true);

    if (!IsValid(RiskMapManager))
    {
        RiskMapManager = Cast<ARiskMapManager>(
            UGameplayStatics::GetActorOfClass(
                this,
                ARiskMapManager::StaticClass()
            )
        );
    }

    LoadMapPaths();

    if (IsValid(RiskMapManager))
    {
        UE_LOG(
            LogTemp,
            Display,
            TEXT("[RiskMapWidget] Manager connected")
        );
    }
    else
    {
        UE_LOG(
            LogTemp,
            Warning,
            TEXT("[RiskMapWidget] Manager not found")
        );
    }
}

void URiskMapWidget::SetRiskMapManager(
    ARiskMapManager* Manager
)
{
    RiskMapManager = Manager;
    InvalidateLayoutAndVolatility();
}

bool URiskMapWidget::LoadMapPaths()
{
    MapPaths.Reset();

    const FString MapPath = FPaths::Combine(
        FPaths::ProjectContentDir(),
        TEXT("Data/warehouse_map.json")
    );

    FString JsonString;

    if (!FFileHelper::LoadFileToString(
        JsonString,
        *MapPath))
    {
        return false;
    }

    TSharedPtr<FJsonObject> Root;

    TSharedRef<TJsonReader<>> Reader =
        TJsonReaderFactory<>::Create(JsonString);

    if (!FJsonSerializer::Deserialize(Reader, Root)
        || !Root.IsValid())
    {
        return false;
    }

    const TArray<TSharedPtr<FJsonValue>>* Nodes = nullptr;
    const TArray<TSharedPtr<FJsonValue>>* Edges = nullptr;

    if (!Root->TryGetArrayField(TEXT("nodes"), Nodes)
        || !Root->TryGetArrayField(TEXT("edges"), Edges))
    {
        return false;
    }

    TMap<FString, FVector2D> NodePositions;

    for (const TSharedPtr<FJsonValue>& Value : *Nodes)
    {
        const TSharedPtr<FJsonObject> Node =
            Value->AsObject();

        if (!Node.IsValid())
        {
            continue;
        }

        FString Id;
        double X = 0.0;
        double Y = 0.0;

        if (Node->TryGetStringField(TEXT("id"), Id)
            && Node->TryGetNumberField(TEXT("x"), X)
            && Node->TryGetNumberField(TEXT("y"), Y))
        {
            NodePositions.Add(Id, FVector2D(X, Y));
        }
    }

    for (const TSharedPtr<FJsonValue>& Value : *Edges)
    {
        const TSharedPtr<FJsonObject> Edge =
            Value->AsObject();

        if (!Edge.IsValid())
        {
            continue;
        }

        FString From;
        FString To;

        if (!Edge->TryGetStringField(TEXT("from"), From)
            || !Edge->TryGetStringField(TEXT("to"), To))
        {
            continue;
        }

        const FVector2D* Start =
            NodePositions.Find(From);

        const FVector2D* End =
            NodePositions.Find(To);

        if (!Start || !End)
        {
            continue;
        }

        TArray<FVector2D> Path;

        Path.Add(*Start);

        const TArray<TSharedPtr<FJsonValue>>* Points = nullptr;

        if (Edge->TryGetArrayField(TEXT("points"), Points))
        {
            for (const TSharedPtr<FJsonValue>& PointValue : *Points)
            {
                const TSharedPtr<FJsonObject> Point =
                    PointValue->AsObject();

                if (!Point.IsValid())
                {
                    continue;
                }

                double X = 0.0;
                double Y = 0.0;

                if (Point->TryGetNumberField(TEXT("x"), X)
                    && Point->TryGetNumberField(TEXT("y"), Y))
                {
                    Path.Add(FVector2D(X, Y));
                }
            }
        }

        Path.Add(*End);

        MapPaths.Add(MoveTemp(Path));
    }

    UE_LOG(
        LogTemp,
        Display,
        TEXT("[RiskMapWidget] Loaded %d paths"),
        MapPaths.Num()
    );

    return true;
}

int32 URiskMapWidget::NativePaint(
    const FPaintArgs& Args,
    const FGeometry& AllottedGeometry,
    const FSlateRect& MyCullingRect,
    FSlateWindowElementList& OutDrawElements,
    int32 LayerId,
    const FWidgetStyle& InWidgetStyle,
    bool bParentEnabled
) const
{
    const int32 BaseLayer = Super::NativePaint(
        Args,
        AllottedGeometry,
        MyCullingRect,
        OutDrawElements,
        LayerId,
        InWidgetStyle,
        bParentEnabled
    );

    if (!IsValid(RiskMapManager))
    {
        return BaseLayer;
    }

    const int32 GridWidth = RiskMapManager->GridWidth;
    const int32 GridHeight = RiskMapManager->GridHeight;

    if (GridWidth <= 0 || GridHeight <= 0)
    {
        return BaseLayer;
    }

    const FVector2D WidgetSize =
        AllottedGeometry.GetLocalSize();

    constexpr double MapPadding = 20.0;

    const double AvailableWidth =
        WidgetSize.X - MapPadding * 2.0;

    const double AvailableHeight =
        WidgetSize.Y - MapPadding * 2.0;

    if (AvailableWidth <= 0.0
        || AvailableHeight <= 0.0)
    {
        return BaseLayer;
    }

    const double CellPixels = FMath::Min(
        AvailableWidth / GridWidth,
        AvailableHeight / GridHeight
    );

    const double DrawWidth =
        GridWidth * CellPixels;

    const double DrawHeight =
        GridHeight * CellPixels;

    const FVector2D Origin(
        (WidgetSize.X - DrawWidth) * 0.5,
        (WidgetSize.Y - DrawHeight) * 0.5
    );

    const FSlateBrush* Brush =
        FCoreStyle::Get().GetBrush(TEXT("WhiteBrush"));

    const int32 BackgroundLayer = BaseLayer + 1;
    const int32 RiskLayer = BaseLayer + 2;
    const int32 PathLayer = BaseLayer + 3;

    // Unmeasured background color
    const FLinearColor BackgroundColor(
        0.065f,
        0.4225f,
        0.13f,
        1.0f
    );

    // Draw the entire background as a single rectangle
    FSlateDrawElement::MakeBox(
        OutDrawElements,
        BackgroundLayer,
        AllottedGeometry.ToPaintGeometry(
            FVector2f(
                DrawWidth,
                DrawHeight
            ),
            FSlateLayoutTransform(
                FVector2f(Origin)
            )
        ),
        Brush,
        ESlateDrawEffect::None,
        BackgroundColor
    );

    // Draw only measured risk cells
    for (int32 Y = 0; Y < GridHeight; ++Y)
    {
        for (int32 X = 0; X < GridWidth; ++X)
        {
            const int32 Index =
                Y * GridWidth + X;

            if (!RiskMapManager->Cells.IsValidIndex(Index))
            {
                continue;
            }

            const FRiskMapCell& Cell =
                RiskMapManager->Cells[Index];

            // Unmeasured cells are covered by the background
            if (!Cell.bMeasured)
            {
                continue;
            }

            const FLinearColor Color =
                RiskMapManager->GetCellColor(Index);

            // Use the original JSON Y-axis direction
            const FVector2D Position(
                Origin.X + X * CellPixels,
                Origin.Y + Y * CellPixels
            );

            // Draw without grid gaps
            FSlateDrawElement::MakeBox(
                OutDrawElements,
                RiskLayer,
                AllottedGeometry.ToPaintGeometry(
                    FVector2f(
                        CellPixels,
                        CellPixels
                    ),
                    FSlateLayoutTransform(
                        FVector2f(Position)
                    )
                ),
                Brush,
                ESlateDrawEffect::None,
                Color
            );
        }
    }

    // Convert physical map coordinates to widget coordinates
    const double CellSize =
        RiskMapManager->CellSizeMeters;

    if (CellSize <= 0.0)
    {
        return RiskLayer;
    }

    const double PixelsPerMeter =
        CellPixels / CellSize;

    const FVector2D MapMin =
        RiskMapManager->MapMin;

    // Keep the same direction as the original warehouse map
    const auto ToScreen =
        [&](const FVector2D& Point) -> FVector2D
        {
            return FVector2D(
                Origin.X
                + (Point.X - MapMin.X) * PixelsPerMeter,

                Origin.Y
                + (Point.Y - MapMin.Y) * PixelsPerMeter
            );
        };

    // Draw warehouse paths
    const FLinearColor PathColor(
        0.025f,
        0.025f,
        0.025f,
        1.0f
    );

    const float Thickness = static_cast<float>(
        FMath::Max(
            1.5,
            PixelsPerMeter * 0.02
        )
        );

    const double Overlap = Thickness * 0.5;

    for (const TArray<FVector2D>& Path : MapPaths)
    {
        if (Path.Num() < 2)
        {
            continue;
        }

        for (int32 i = 0; i < Path.Num() - 1; ++i)
        {
            const FVector2D Start = ToScreen(Path[i]);
            const FVector2D End = ToScreen(Path[i + 1]);

            const FVector2D Delta = End - Start;

            if (Delta.SizeSquared() < 0.000001)
            {
                continue;
            }

            const FVector2D Direction =
                Delta.GetSafeNormal();

            const FVector2D ExtendedStart =
                Start - Direction * Overlap;

            const FVector2D ExtendedEnd =
                End + Direction * Overlap;

            TArray<FVector2D> SegmentPoints;

            SegmentPoints.Add(ExtendedStart);
            SegmentPoints.Add(ExtendedEnd);

            FSlateDrawElement::MakeLines(
                OutDrawElements,
                PathLayer,
                AllottedGeometry.ToPaintGeometry(),
                SegmentPoints,
                ESlateDrawEffect::None,
                PathColor,
                false,
                Thickness
            );
        }
    }

    return PathLayer;
}