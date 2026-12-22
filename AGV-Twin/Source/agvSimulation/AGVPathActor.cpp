
#include "AGVPathActor.h"

#include "Components/SplineComponent.h"
#include "Components/SplineMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "UObject/ConstructorHelpers.h"

AAGVPathActor::AAGVPathActor()
{
    PrimaryActorTick.bCanEverTick = false;

    PathSpline = CreateDefaultSubobject<USplineComponent>(
        TEXT("PathSpline"));

    RootComponent = PathSpline;

    // 엔진 기본 Cube 메시 사용
    static ConstructorHelpers::FObjectFinder<UStaticMesh> MeshFinder(
        TEXT("/Engine/BasicShapes/Cube.Cube"));

    if (MeshFinder.Succeeded())
    {
        PathMesh = MeshFinder.Object;
    }
}


void AAGVPathActor::AAGVPathActor::BuildPath(
    const TArray<FVector>& InPathPoints,
    const FVector& StartDirection,
    const FVector& EndDirection)
{
    if (!PathSpline || !PathMesh || InPathPoints.Num() < 2)
    {
        return;
    }

    // 1. 기존 경로 메시 제거
    for (USplineMeshComponent* Segment : PathSegments)
    {
        if (IsValid(Segment))
        {
            Segment->DestroyComponent();
        }
    }

    PathSegments.Empty();
    PathSpline->ClearSplinePoints(false);

    // 2. 경로 좌표를 Spline에 추가
    for (const FVector& Point : InPathPoints)
    {
        PathSpline->AddSplinePoint(
            Point,
            ESplineCoordinateSpace::World,
            false);
    }

    PathSpline->SetClosedLoop(false, false);
    PathSpline->UpdateSpline();

    const int32 PointCount =
        PathSpline->GetNumberOfSplinePoints();

    // 3. 접선 방향 및 길이 보정
    for (int32 Index = 0; Index < PointCount; ++Index)
    {
        const FVector Current =
            PathSpline->GetLocationAtSplinePoint(
                Index,
                ESplineCoordinateSpace::Local);

        FVector Tangent = FVector::ZeroVector;

        if (Index == 0)
        {
            const FVector Next =
                PathSpline->GetLocationAtSplinePoint(
                    Index + 1,
                    ESplineCoordinateSpace::Local);

            Tangent = Next - Current;

            // 지정된 시작 접선 방향 적용
            if (!StartDirection.IsNearlyZero())
            {
                const double TangentLength = Tangent.Size();

                Tangent =
                    StartDirection.GetSafeNormal()
                    * TangentLength;
            }
        }
        else if (Index == PointCount - 1)
        {
            const FVector Prev =
                PathSpline->GetLocationAtSplinePoint(
                    Index - 1,
                    ESplineCoordinateSpace::Local);

            Tangent = Current - Prev;

            // 지정된 끝 접선 방향 적용
            if (!EndDirection.IsNearlyZero())
            {
                const double TangentLength = Tangent.Size();

                Tangent =
                    EndDirection.GetSafeNormal()
                    * TangentLength;
            }
        }
        else
        {
            const FVector Prev =
                PathSpline->GetLocationAtSplinePoint(
                    Index - 1,
                    ESplineCoordinateSpace::Local);

            const FVector Next =
                PathSpline->GetLocationAtSplinePoint(
                    Index + 1,
                    ESplineCoordinateSpace::Local);

            const FVector PrevDirection =
                (Current - Prev).GetSafeNormal();

            const FVector NextDirection =
                (Next - Current).GetSafeNormal();

            const FVector Direction =
                (PrevDirection + NextDirection)
                .GetSafeNormal();

            const double PrevLength =
                FVector::Dist(Prev, Current);

            const double NextLength =
                FVector::Dist(Current, Next);

            const double TangentLength =
                FMath::Min(PrevLength, NextLength);

            Tangent = Direction * TangentLength;
        }

        PathSpline->SetSplinePointType(
            Index,
            ESplinePointType::CurveCustomTangent,
            false);

        PathSpline->SetTangentAtSplinePoint(
            Index,
            Tangent,
            ESplineCoordinateSpace::Local,
            false);
    }

    PathSpline->UpdateSpline();

    // 4. 전체 Spline 길이 계산
    const float SplineLength =
        PathSpline->GetSplineLength();

    if (SplineLength <= KINDA_SMALL_NUMBER)
    {
        return;
    }

    // 메시 하나의 최대 길이
    const float MaxSegmentLength = 5.0f;

    const int32 SegmentCount = FMath::Max(
        1,
        FMath::CeilToInt(
            SplineLength / MaxSegmentLength));

    const float SegmentLength =
        SplineLength / SegmentCount;

    // 5. 일정한 간격으로 경로 메시 생성
    for (int32 Index = 0;
        Index < SegmentCount;
        ++Index)
    {
        const float StartDistance =
            Index * SegmentLength;

        const float EndDistance = FMath::Min(
            (Index + 1) * SegmentLength,
            SplineLength);

        const FVector StartPosition =
            PathSpline->GetLocationAtDistanceAlongSpline(
                StartDistance,
                ESplineCoordinateSpace::Local);

        const FVector EndPosition =
            PathSpline->GetLocationAtDistanceAlongSpline(
                EndDistance,
                ESplineCoordinateSpace::Local);

        const float CurrentLength =
            EndDistance - StartDistance;

        const FVector StartTangent =
            PathSpline->GetDirectionAtDistanceAlongSpline(
                StartDistance,
                ESplineCoordinateSpace::Local)
            * CurrentLength;

        const FVector EndTangent =
            PathSpline->GetDirectionAtDistanceAlongSpline(
                EndDistance,
                ESplineCoordinateSpace::Local)
            * CurrentLength;

        USplineMeshComponent* Segment =
            NewObject<USplineMeshComponent>(this);

        if (!Segment)
        {
            continue;
        }

        Segment->SetMobility(
            EComponentMobility::Movable);

        Segment->SetStaticMesh(PathMesh);

        Segment->SetForwardAxis(
            ESplineMeshAxis::X,
            false);

        Segment->SetupAttachment(PathSpline);

        Segment->SetStartAndEnd(
            StartPosition,
            StartTangent,
            EndPosition,
            EndTangent,
            false);

        // 기존 경로 폭과 높이 유지
        const FVector2D MeshScale(
            PathWidth / 100.0f,
            PathHeight / 100.0f);

        Segment->SetStartScale(
            MeshScale,
            false);

        Segment->SetEndScale(
            MeshScale,
            false);

        Segment->SetCollisionEnabled(
            ECollisionEnabled::NoCollision);

        AddInstanceComponent(Segment);

        Segment->RegisterComponent();
        Segment->UpdateMesh();

        PathSegments.Add(Segment);
    }
}
