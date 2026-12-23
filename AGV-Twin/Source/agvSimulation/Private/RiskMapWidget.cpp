
#include "RiskMapWidget.h"
#include "RiskMapManager.h"
#include "AGVNodeStyle.h"

#include "Brushes/SlateRoundedBoxBrush.h"
#include "Fonts/FontMeasure.h"
#include "Framework/Application/SlateApplication.h"
#include "Kismet/GameplayStatics.h"
#include "Rendering/DrawElements.h"
#include "Rendering/SlateRenderer.h"
#include "Styling/CoreStyle.h"
#include "Fonts/SlateFontInfo.h"
#include "HAL/PlatformTime.h"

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
    MapPatches.Reset();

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

    // Junctions and destinations still define paths, but only N01-N08 have floor patches.
    for (const auto& Node : NodePositions)
    {
        FLinearColor Color;
        if (AGVNodeStyle::FindColor(Node.Key, Color))
        {
            MapPatches.Add(FMapPatch{Node.Key, Node.Value, Color});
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
        TEXT("[RiskMapWidget] Loaded %d paths, %d floor patches"),
        MapPaths.Num(), MapPatches.Num()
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

    constexpr double MapPadding = 8.0;
    constexpr double HeatRadius = 0.18;

    const double AvailableWidth =
        WidgetSize.X - MapPadding * 2.0;

    const double AvailableHeight =
        WidgetSize.Y - MapPadding * 2.0;

    if (AvailableWidth <= 0.0
        || AvailableHeight <= 0.0)
    {
        return BaseLayer;
    }

    if (RiskMapManager->CellSizeMeters <= 0.0f) return BaseLayer;
    const double CellPixels = FMath::Min(
        AvailableWidth / (GridWidth + 2.0 * HeatRadius / RiskMapManager->CellSizeMeters),
        AvailableHeight / (GridHeight + 2.0 * HeatRadius / RiskMapManager->CellSizeMeters)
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

    const double CellSize = RiskMapManager->CellSizeMeters;
    if (CellSize <= 0.0) return BaseLayer;
    const double PixelsPerMeter = CellPixels / CellSize;
    const FVector2D MapMin = RiskMapManager->MapMin;
    const auto ToScreen = [&](const FVector2D& P)
    {
        return Origin + (P - MapMin) * PixelsPerMeter;
    };
    const FLinearColor BackgroundColor = FLinearColor::FromSRGBColor(FColor(222, 228, 225));
    const auto DrawBox = [&](int32 Layer, FVector2D Pos, FVector2D Size, FLinearColor Color)
    {
        FSlateDrawElement::MakeBox(OutDrawElements, Layer,
            AllottedGeometry.ToPaintGeometry(FVector2f(Size),
                FSlateLayoutTransform(FVector2f(Pos))),
            Brush, ESlateDrawEffect::None, Color);
    };
    const double MarginPixels = FMath::CeilToInt(HeatRadius / (CellSize / 6.0)) * (CellPixels / 6.0);
    DrawBox(BackgroundLayer, Origin - FVector2D(MarginPixels, MarginPixels),
        FVector2D(DrawWidth + 2.0 * MarginPixels, DrawHeight + 2.0 * MarginPixels), BackgroundColor);

    // Visualization-only radial falloff; never modify the measured cells.
    
    constexpr int32 Subdivisions = 6;
    const double Step = CellSize / Subdivisions;
    const int32 Border = FMath::CeilToInt(HeatRadius / Step);
    const int32 HeatWidth = GridWidth * Subdivisions + 2 * Border;
    const int32 HeatHeight = GridHeight * Subdivisions + 2 * Border;
    const double TilePixels = CellPixels / Subdivisions;
    // Guard against excessive paint work if a much larger map is loaded.
    if (static_cast<int64>(HeatWidth) * HeatHeight <= 150000)
    {
        TArray<float> Heat;
        Heat.Init(0.0f, HeatWidth * HeatHeight);
        const int32 Reach = FMath::CeilToInt(HeatRadius / Step);
        for (int32 Index = 0; Index < RiskMapManager->Cells.Num(); ++Index)
        {
            const FRiskMapCell& Cell = RiskMapManager->Cells[Index];
            if (!Cell.bMeasured || Cell.Risk <= 0) continue;
            const double CX = (Index % GridWidth + 0.5) * CellSize + Border * Step;
            const double CY = (Index / GridWidth + 0.5) * CellSize + Border * Step;
            const int32 HX = FMath::FloorToInt(CX / Step);
            const int32 HY = FMath::FloorToInt(CY / Step);
            for (int32 Y = FMath::Max(0, HY - Reach); Y <= FMath::Min(HeatHeight - 1, HY + Reach); ++Y)
            {
                for (int32 X = FMath::Max(0, HX - Reach); X <= FMath::Min(HeatWidth - 1, HX + Reach); ++X)
                {
                    const double DX = (X + 0.5) * Step - CX;
                    const double DY = (Y + 0.5) * Step - CY;
                    const double T = FMath::Clamp(1.0 - FMath::Sqrt(DX*DX + DY*DY) / HeatRadius, 0.0, 1.0);
                    const float Value = static_cast<float>(Cell.Risk * T * T * (3.0 - 2.0*T));
                    float& Target = Heat[Y * HeatWidth + X];
                    Target = FMath::Max(Target, Value);
                }
            }
        }
        const auto HeatColor = [](int32 Band)
        {
            const float V = Band / 40.0f;
            const FLinearColor Yellow = FLinearColor::FromSRGBColor(FColor(255, 225, 45));
            const FLinearColor Orange = FLinearColor::FromSRGBColor(FColor(255, 145, 30));
            const FLinearColor Red = FLinearColor::FromSRGBColor(FColor(235, 45, 45));
            FLinearColor C = V <= 0.5f ? FMath::Lerp(Yellow, Orange, V * 2.0f)
                : FMath::Lerp(Orange, Red, (V - 0.5f) * 2.0f);
            C.A = FMath::Pow(V, 0.65f) * 0.95f;
            return C;
        };
        // Merge adjacent equal-color tiles into horizontal runs.
        for (int32 Y = 0; Y < HeatHeight; ++Y)
        {
            int32 X = 0;
            while (X < HeatWidth)
            {
                const int32 Band = FMath::Clamp(FMath::RoundToInt(Heat[Y * HeatWidth + X] / 2.5f), 0, 40);
                int32 End = X + 1;
                while (End < HeatWidth && FMath::Clamp(FMath::RoundToInt(Heat[Y * HeatWidth + End] / 2.5f), 0, 40) == Band) ++End;
                if (Band > 0)
                {
                    DrawBox(RiskLayer, Origin + FVector2D((X - Border) * TilePixels, (Y - Border) * TilePixels),
                        FVector2D((End-X)*TilePixels, TilePixels), HeatColor(Band));
                }
                X = End;
            }
        }
    }

    // Draw a continuous dark outline, then color short road segments.
    const float Thickness = static_cast<float>(FMath::Max(2.0, PixelsPerMeter * 0.026));
    const FLinearColor UnknownColor = FLinearColor::FromSRGBColor(FColor(145, 155, 150));
    const FLinearColor OutlineColor = FLinearColor::FromSRGBColor(FColor(65, 75, 72));
    const auto DrawSegment = [&](int32 Layer, FVector2D A, FVector2D B, float Width, FLinearColor Color)
    {
        const FVector2D Direction = (B-A).GetSafeNormal();
        if (Direction.IsNearlyZero()) return;
        TArray<FVector2D> Points;
        Points.Add(A - Direction * (Width * 0.30));
        Points.Add(B + Direction * (Width * 0.30));
        FSlateDrawElement::MakeLines(OutDrawElements, Layer,
            AllottedGeometry.ToPaintGeometry(), Points, ESlateDrawEffect::None,
            Color, false, Width);
    };
    for (const TArray<FVector2D>& Path : MapPaths)
    {
        for (int32 I = 0; I + 1 < Path.Num(); ++I)
        {
            DrawSegment(PathLayer, ToScreen(Path[I]), ToScreen(Path[I+1]), Thickness + 0.8f, OutlineColor);
        }
    }
    // Paint higher risk last so joins cannot hide a dangerous segment.
    for (int32 Pass = -1; Pass <= 4; ++Pass)
    {
        for (const TArray<FVector2D>& Path : MapPaths)
        {
            for (int32 I = 0; I + 1 < Path.Num(); ++I)
            {
                const FVector2D A = Path[I];
                const FVector2D B = Path[I+1];
                const double Length = (B-A).Size();
                if (Length < 0.000001) continue;
                const int32 Count = FMath::Max(1, FMath::CeilToInt(Length / (CellSize * 0.5)));
                for (int32 J = 0; J < Count; ++J)
                {
                    const FVector2D Start = FMath::Lerp(A, B, static_cast<double>(J)/Count);
                    const FVector2D End = FMath::Lerp(A, B, static_cast<double>(J+1)/Count);
                    const FVector2D Mid = (Start+End)*0.5;
                    const int32 Index = RiskMapManager->GetCellIndex(Mid.X, Mid.Y);
                    const bool bMeasured = RiskMapManager->Cells.IsValidIndex(Index) && RiskMapManager->Cells[Index].bMeasured;
                    const int32 Band = bMeasured ? FMath::Clamp(FMath::CeilToInt(RiskMapManager->Cells[Index].Risk / 25.0f), 0, 4) : -1;
                    if (Band != Pass) continue;
                    DrawSegment(PathLayer + 1 + Pass + 1, ToScreen(Start), ToScreen(End), Thickness,
                        bMeasured ? RiskMapManager->GetCellColor(Index) : UnknownColor);
                }
            }
        }
    }
    const double PoseTime = FPlatformTime::Seconds();
    const auto IsVisiblePose = [&](const FRiskMapRobotPose& Pose)
    {
        return (Pose.ExpiresAt <= 0.0 || PoseTime < Pose.ExpiresAt)
            && RiskMapManager->GetCellIndex(Pose.Position.X, Pose.Position.Y) != INDEX_NONE;
    };

    // Keep the patch labels inside the loop, clear of the shelf spurs and robot IDs.
    const int32 PatchLayer = PathLayer + 7;
    const FLinearColor Ink = FLinearColor::FromSRGBColor(FColor(22, 34, 51));
    static const FSlateRoundedBoxBrush Disk(FLinearColor::White);
    const FSlateFontInfo PatchFont = FCoreStyle::GetDefaultFontStyle(
        TEXT("Bold"), 11, FFontOutlineSettings(1, FLinearColor::White));
    const auto FontMeasure = FSlateApplication::Get().GetRenderer()->GetFontMeasureService();
    const auto DrawDisk = [&](int32 Layer, FVector2D Center, double Radius, FLinearColor Color)
    {
        const FVector2D Extent(Radius, Radius);
        FSlateDrawElement::MakeBox(OutDrawElements, Layer,
            AllottedGeometry.ToPaintGeometry(FVector2f(Extent * 2.0),
                FSlateLayoutTransform(FVector2f(Center - Extent))),
            &Disk, ESlateDrawEffect::None, Color);
    };
    for (const FMapPatch& Patch : MapPatches)
    {
        const FVector2D Center = ToScreen(Patch.Position);
        bool bOccupied = false;
        for (const auto& Pair : RiskMapManager->RobotPoses)
        {
            if (IsVisiblePose(Pair.Value) &&
                FVector2D::DistSquared(Center, ToScreen(Pair.Value.Position)) <= 24.0 * 24.0)
            {
                bOccupied = true;
                break;
            }
        }

        // The enlarged rim stays visible around a live robot at exactly the same coordinates.
        const double Radius = bOccupied ? 18.0 : 7.5;
        const auto Measured = FontMeasure->Measure(FStringView(Patch.Id), PatchFont);
        const FVector2D TextSize(Measured.X, Measured.Y);
        const double Clearance = FMath::Max(Radius + 5.0, Thickness * 0.5 + 5.0);
        const FVector2D Inward = WidgetSize * 0.5 - Center;
        const bool bSide = FMath::Abs(Inward.Y) < DrawHeight * 0.2;
        const FVector2D Offset = bSide
            ? FVector2D(FMath::Sign(Inward.X) * (Clearance + TextSize.X * 0.5), 0.0)
            : FVector2D(0.0, FMath::Sign(Inward.Y) * (Clearance + TextSize.Y * 0.5));
        const FVector2D Label = Center + Offset;
        DrawDisk(PatchLayer, Center, Radius, Ink);
        DrawDisk(PatchLayer + 1, Center, Radius - 1.0, FLinearColor::White);
        DrawDisk(PatchLayer + 2, Center, Radius - 2.0, Patch.Color);
        FSlateDrawElement::MakeText(OutDrawElements, PatchLayer + 3,
            AllottedGeometry.ToPaintGeometry(FVector2f(TextSize),
                FSlateLayoutTransform(FVector2f(Label - TextSize * 0.5))),
            Patch.Id, PatchFont, ESlateDrawEffect::None, Ink);
    }

    // Robot markers are independent of risk measurements.
    const int32 RobotLayer = PatchLayer + 4;
    for (const auto& Pair : RiskMapManager->RobotPoses)
    {
        const FRiskMapRobotPose& Pose = Pair.Value;
        if (!IsVisiblePose(Pose)) continue;
        const FVector2D Center = ToScreen(Pose.Position);
        const FLinearColor Color = Pair.Key == TEXT("AGV_01")
            ? FLinearColor::FromSRGBColor(FColor(35, 100, 210))
            : FLinearColor::FromSRGBColor(FColor(120, 65, 200));
        if (Pose.bYawKnown)
        {
            const double Angle = FMath::DegreesToRadians(static_cast<double>(Pose.Yaw));
            const FVector2D Forward(FMath::Cos(Angle), FMath::Sin(Angle));
            const FVector2D Side(-Forward.Y, Forward.X);
            const float MarkerWidth = 13.5f;
            DrawSegment(RobotLayer, Center - Forward * 9.0, Center + Forward * 9.0, MarkerWidth + 4.5f, FLinearColor::White);
            DrawSegment(RobotLayer + 1, Center - Forward * 9.0, Center + Forward * 9.0, MarkerWidth, Color);
            TArray<FVector2D> Arrow;
            Arrow.Add(Center + Forward * 1.5 + Side * 4.5);
            Arrow.Add(Center + Forward * 7.5);
            Arrow.Add(Center + Forward * 1.5 - Side * 4.5);
            FSlateDrawElement::MakeLines(OutDrawElements, RobotLayer + 2,
                AllottedGeometry.ToPaintGeometry(), Arrow, ESlateDrawEffect::None,
                FLinearColor::White, true, 2.25f);
        }
        else
        {
            DrawBox(RobotLayer, Center - FVector2D(9.0, 9.0), FVector2D(18.0, 18.0), FLinearColor::White);
            DrawBox(RobotLayer + 1, Center - FVector2D(7.0, 7.0), FVector2D(14.0, 14.0), Color);
        }
        const double LabelY = Center.Y < WidgetSize.Y * 0.5 ? Center.Y - 46.0 : Center.Y + 25.0;
        const FVector2D LabelPos(
            FMath::Clamp(Center.X - 36.0, 0.0, FMath::Max(0.0, WidgetSize.X - 72.0)),
            FMath::Clamp(LabelY, 0.0, FMath::Max(0.0, WidgetSize.Y - 21.0)));
        DrawBox(RobotLayer + 2, LabelPos, FVector2D(72.0, 21.0), Color);
        FSlateDrawElement::MakeText(OutDrawElements, RobotLayer + 3,
            AllottedGeometry.ToPaintGeometry(FVector2f(72.0f, 21.0f),
                FSlateLayoutTransform(FVector2f(LabelPos + FVector2D(3.0, 0.0)))),
            Pair.Key, FCoreStyle::GetDefaultFontStyle(TEXT("Regular"), 14),
            ESlateDrawEffect::None, FLinearColor::White);
    }
    return RobotLayer + 3;
}
