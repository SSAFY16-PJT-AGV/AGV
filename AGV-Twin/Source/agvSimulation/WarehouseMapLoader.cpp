
#include "WarehouseMapLoader.h"

#include "Dom/JsonObject.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "AGVPathActor.h"
#include "EngineUtils.h"
#include "AGVNodeStyle.h"
#include "Components/TextRenderComponent.h"

AWarehouseMapLoader::AWarehouseMapLoader()
{
    PrimaryActorTick.bCanEverTick = false;
}

void AWarehouseMapLoader::BeginPlay()
{
    Super::BeginPlay();

    // The Blueprint loads the graph and spawns an identical cube for every
    // node in ReceiveBeginPlay. Keep every node and edge for navigation.
    if (Nodes.IsEmpty()) return;
    int32 HiddenMarkers = 0;
    for (TActorIterator<AActor> It(GetWorld()); It; ++It)
    {
        if (It->GetClass()->GetFName() == TEXT("BP_NodeMarker_C"))
        {
            It->SetActorHiddenInGame(true);
            ++HiddenMarkers;
        }
    }

    int32 Count = 0;
    for (const FWarehouseNode& Node : Nodes)
    {
        FLinearColor Color;
        if (!AGVNodeStyle::FindColor(Node.Id, Color)) continue;

        // Place flat lettering in the empty quadrant beside each branch.
        // Offsets are in map centimetres, independent of the current camera.
        const bool bSide = Node.Id == TEXT("N07") || Node.Id == TEXT("N08");
        const bool bLeft = Node.Id == TEXT("N01") || Node.Id == TEXT("N04")
            || Node.Id == TEXT("N06") || Node.Id == TEXT("N07");
        const bool bTop = Node.Id == TEXT("N01") || Node.Id == TEXT("N04") || Node.Id == TEXT("N05");
        const double OffsetX = (bLeft ? -1.0 : 1.0) * (bSide ? 11.0 : 8.5);
        const double OffsetY = bTop ? -7.0 : 7.0;
        UTextRenderComponent* Label = NewObject<UTextRenderComponent>(this);
        Label->SetText(FText::FromString(Node.Id));
        Label->SetHorizontalAlignment(EHTA_Center);
        Label->SetVerticalAlignment(EVRTA_TextCenter);
        Label->SetTextRenderColor(FColor(8, 14, 24));
        Label->SetWorldSize(5.2f * MapScale);
        Label->SetYScale(1.20f);
        Label->SetCastShadow(false);
        Label->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        Label->SetCanEverAffectNavigation(false);
        Label->SetWorldRotation(FRotator(90.0, 90.0, 0.0));
        Label->SetWorldLocation(Node.Position + FVector(OffsetX * MapScale, OffsetY * MapScale, 1.0));
        Label->RegisterComponent();
        ++Count;
    }
    UE_LOG(LogTemp, Display, TEXT("[FloorMap] %d N floor labels, %d legacy markers hidden"), Count, HiddenMarkers);
}

bool AWarehouseMapLoader::LoadMap()
{
    const FString FilePath =
        FPaths::ProjectContentDir()
        / TEXT("Data/warehouse_map.json");

    FString JsonString;

    if (!FFileHelper::LoadFileToString(
        JsonString, *FilePath))
    {
        UE_LOG(LogTemp, Error,
            TEXT("JSON file not found: %s"), *FilePath);

        return false;
    }

    TSharedPtr<FJsonObject> JsonObject;
    TSharedRef<TJsonReader<>> Reader =
        TJsonReaderFactory<>::Create(JsonString);

    if (!FJsonSerializer::Deserialize(
        Reader, JsonObject) || !JsonObject.IsValid())
    {
        UE_LOG(LogTemp, Error,
            TEXT("JSON parsing failed"));

        return false;
    }

    // JSON 배열 포인터 (멤버변수 Nodes와 구분)
    const TArray<TSharedPtr<FJsonValue>>* JsonNodes = nullptr;

    if (!JsonObject->TryGetArrayField(
        TEXT("nodes"), JsonNodes))
    {
        UE_LOG(LogTemp, Error,
            TEXT("nodes array not found"));

        return false;
    }

    // 기존 노드 데이터 초기화
    TArray<FWarehouseNode> ParsedNodes;

    for (const TSharedPtr<FJsonValue>& Value : *JsonNodes)
    {
        TSharedPtr<FJsonObject> Node = Value->AsObject();

        if (!Node.IsValid())
        {
            UE_LOG(LogTemp, Error,
                TEXT("Invalid node object"));
            return false;
        }

        FString Id;
        double X = 0.0;
        double Y = 0.0;

        if (!Node->TryGetStringField(TEXT("id"), Id)
            || !Node->TryGetNumberField(TEXT("x"), X)
            || !Node->TryGetNumberField(TEXT("y"), Y))
        {
            UE_LOG(LogTemp, Error,
                TEXT("Invalid node fields"));
            return false;
        }

        FWarehouseNode NewNode;

        NewNode.Id = Id;

        NewNode.Position = FVector(
            X * 100.0 * MapScale,
            Y * 100.0 * MapScale,
            0.0
        );

        ParsedNodes.Add(NewNode);

        UE_LOG(LogTemp, Warning,
            TEXT("Node: %s | X: %.2f | Y: %.2f"),
            *Id, X, Y);
    }

    // JSON에서 edges 배열 읽기
    const TArray<TSharedPtr<FJsonValue>>* JsonEdges = nullptr;

    if (!JsonObject->TryGetArrayField(TEXT("edges"), JsonEdges))
    {
        UE_LOG(LogTemp, Error, TEXT("edges array not found"));
        return false;
    }

    TArray<FWarehouseEdge> ParsedEdges;

    for (const TSharedPtr<FJsonValue>& Value : *JsonEdges)
    {
        TSharedPtr<FJsonObject> EdgeObject = Value->AsObject();

        if (!EdgeObject.IsValid())
        {
            UE_LOG(LogTemp, Error, TEXT("Invalid edge object"));
            return false;
        }

        FWarehouseEdge NewEdge;

        // 1. 시작 노드 및 도착 노드 ID 읽기
        if (!EdgeObject->TryGetStringField(TEXT("from"), NewEdge.From) ||
            !EdgeObject->TryGetStringField(TEXT("to"), NewEdge.To))
        {
            UE_LOG(LogTemp, Error, TEXT("Invalid edge fields"));
            return false;
        }

        // 2. 경로 종류 읽기
        if (!EdgeObject->TryGetStringField(TEXT("type"), NewEdge.Type))
        {
            UE_LOG(LogTemp, Error,
                TEXT("Missing edge type: %s -> %s"),
                *NewEdge.From, *NewEdge.To);
            return false;
        }

        // 3. 곡선 중간 좌표 배열 읽기
        const TArray<TSharedPtr<FJsonValue>>* JsonPoints = nullptr;

        if (!EdgeObject->TryGetArrayField(TEXT("points"), JsonPoints))
        {
            UE_LOG(LogTemp, Error,
                TEXT("Missing points array: %s -> %s"),
                *NewEdge.From, *NewEdge.To);
            return false;
        }

        for (const TSharedPtr<FJsonValue>& PointValue : *JsonPoints)
        {
            TSharedPtr<FJsonObject> PointObject = PointValue->AsObject();

            if (!PointObject.IsValid())
            {
                UE_LOG(LogTemp, Error, TEXT("Invalid edge point"));
                return false;
            }

            double X = 0.0;
            double Y = 0.0;

            if (!PointObject->TryGetNumberField(TEXT("x"), X) ||
                !PointObject->TryGetNumberField(TEXT("y"), Y))
            {
                UE_LOG(LogTemp, Error,
                    TEXT("Invalid point coordinates"));
                return false;
            }

            FVector PointPosition(
                X * 100.0 * MapScale,
                Y * 100.0 * MapScale,
                0.0
            );

            NewEdge.Points.Add(PointPosition);
        }

        // 4. 완성된 Edge 저장
        ParsedEdges.Add(MoveTemp(NewEdge));

        const FWarehouseEdge& AddedEdge = ParsedEdges.Last();

        UE_LOG(LogTemp, Warning,
            TEXT("Edge: %s -> %s | Type: %s | Points: %d"),
            *AddedEdge.From,
            *AddedEdge.To,
            *AddedEdge.Type,
            AddedEdge.Points.Num());
    }

    // 파싱 완료 후 저장
    Nodes = MoveTemp(ParsedNodes);
    Edges = MoveTemp(ParsedEdges);

    UE_LOG(LogTemp, Warning,
        TEXT("Warehouse JSON loaded successfully: %d nodes, %d edges"),
        Nodes.Num(),
        Edges.Num());

    return true;
}

void AWarehouseMapLoader::SpawnPaths()
{
    if (!GetWorld())
    {
        return;
    }

    // 현재 월드에 존재하는 기존 경로 Actor 수집
    TArray<AAGVPathActor*> ExistingPaths;

    for (TActorIterator<AAGVPathActor> It(GetWorld()); It; ++It)
    {
        AAGVPathActor* Path = *It;

        if (IsValid(Path))
        {
            ExistingPaths.Add(Path);
        }
    }

    // 수집한 기존 경로 Actor 제거
    int32 RemovedCount = 0;

    for (AAGVPathActor* Path : ExistingPaths)
    {
        if (IsValid(Path) && Path->Destroy())
        {
            RemovedCount++;
        }
    }

    SpawnedPaths.Empty();

    UE_LOG(LogTemp, Warning,
        TEXT("[Warehouse] Removed %d existing AGV paths"),
        RemovedCount);

    if (RemovedCount != ExistingPaths.Num())
    {
        UE_LOG(LogTemp, Error,
            TEXT("[Warehouse] Failed to remove all existing paths"));
        return;
    }

    // 모든 Edge 순회
    for (const FWarehouseEdge& Edge : Edges)
    {
        const FWarehouseNode* StartNode = Nodes.FindByPredicate(
            [&Edge](const FWarehouseNode& Node)
            {
                return Node.Id == Edge.From;
            });

        const FWarehouseNode* EndNode = Nodes.FindByPredicate(
            [&Edge](const FWarehouseNode& Node)
            {
                return Node.Id == Edge.To;
            });

        if (!StartNode || !EndNode)
        {
            UE_LOG(LogTemp, Warning,
                TEXT("Path node not found: %s -> %s"),
                *Edge.From, *Edge.To);
            continue;
        }

        TArray<FVector> PathPoints;

        // 시작점
        PathPoints.Add(StartNode->Position);

        // 중간 경유점
        PathPoints.Append(Edge.Points);

        // 끝점
        PathPoints.Add(EndNode->Position);

        // 바닥과 겹치지 않도록 약간 위로 이동
        for (FVector& Point : PathPoints)
        {
            Point.Z += 2.0f;
        }

        AAGVPathActor* PathActor =
            GetWorld()->SpawnActor<AAGVPathActor>(
                AAGVPathActor::StaticClass(),
                FVector::ZeroVector,
                FRotator::ZeroRotator);


        if (PathActor)
        {
            FVector StartDirection = FVector::ZeroVector;
            FVector EndDirection = FVector::ZeroVector;

            // 외곽 곡선 경로 여부 확인
            const bool bOuterCurve =
                Edge.Points.Num() > 0 &&
                (
                    Edge.From == TEXT("N07") ||
                    Edge.To == TEXT("N07") ||
                    Edge.From == TEXT("N08") ||
                    Edge.To == TEXT("N08")
                    );

            if (bOuterCurve)
            {
                // 노드에 따른 접선 축 결정
                auto GetEndpointDirection =
                    [](const FString& NodeId,
                        const FVector& TravelDirection) -> FVector
                    {
                        FVector Axis = FVector::ZeroVector;

                        // 외곽 모서리: 수평 방향
                        if (NodeId == TEXT("J01") ||
                            NodeId == TEXT("J04") ||
                            NodeId == TEXT("J05") ||
                            NodeId == TEXT("J08"))
                        {
                            Axis = FVector(1.0, 0.0, 0.0);
                        }

                        // 외곽 중앙: 수직 방향
                        else if (NodeId == TEXT("N07") ||
                            NodeId == TEXT("N08"))
                        {
                            Axis = FVector(0.0, 1.0, 0.0);
                        }

                        // 경로 진행 방향에 맞게 부호 결정
                        if (!Axis.IsNearlyZero() &&
                            FVector::DotProduct(
                                Axis, TravelDirection) < 0.0)
                        {
                            Axis *= -1.0;
                        }

                        return Axis;
                    };

                StartDirection = GetEndpointDirection(
                    Edge.From,
                    PathPoints[1] - PathPoints[0]);

                EndDirection = GetEndpointDirection(
                    Edge.To,
                    PathPoints.Last() -
                    PathPoints[PathPoints.Num() - 2]);
            }

            PathActor->BuildPath(
                PathPoints,
                StartDirection,
                EndDirection);

            SpawnedPaths.Add(PathActor);
        }

    }

    UE_LOG(LogTemp, Warning,
        TEXT("Spawned %d AGV paths"),
        SpawnedPaths.Num());
}

bool AWarehouseMapLoader::FindShortestRoute(
    const FString& StartId,
    const FString& EndId,
    TArray<int32>& OutEdgeIndices,
    TArray<bool>& OutReverseFlags) const
{
    OutEdgeIndices.Reset();
    OutReverseFlags.Reset();

    const int32 NodeCount = Nodes.Num();

    const int32 StartIndex = Nodes.IndexOfByPredicate(
        [&StartId](const FWarehouseNode& Node)
        {
            return Node.Id == StartId;
        });

    const int32 EndIndex = Nodes.IndexOfByPredicate(
        [&EndId](const FWarehouseNode& Node)
        {
            return Node.Id == EndId;
        });

    if (StartIndex == INDEX_NONE || EndIndex == INDEX_NONE)
    {
        UE_LOG(LogTemp, Error,
            TEXT("Route node not found: %s -> %s"),
            *StartId, *EndId);
        return false;
    }

    if (StartIndex == EndIndex)
    {
        return true;
    }

    TArray<double> Distances;
    TArray<bool> Visited;
    TArray<int32> PreviousNodes;
    TArray<int32> PreviousEdges;
    TArray<bool> PreviousReverse;

    Distances.Init(TNumericLimits<double>::Max(), NodeCount);
    Visited.Init(false, NodeCount);
    PreviousNodes.Init(INDEX_NONE, NodeCount);
    PreviousEdges.Init(INDEX_NONE, NodeCount);
    PreviousReverse.Init(false, NodeCount);

    Distances[StartIndex] = 0.0;

    for (int32 Iteration = 0; Iteration < NodeCount; ++Iteration)
    {
        int32 Current = INDEX_NONE;
        double BestDistance = TNumericLimits<double>::Max();

        for (int32 i = 0; i < NodeCount; ++i)
        {
            if (!Visited[i] && Distances[i] < BestDistance)
            {
                BestDistance = Distances[i];
                Current = i;
            }
        }

        if (Current == INDEX_NONE || Current == EndIndex)
        {
            break;
        }

        Visited[Current] = true;

        for (int32 EdgeIndex = 0; EdgeIndex < Edges.Num(); ++EdgeIndex)
        {
            const FWarehouseEdge& Edge = Edges[EdgeIndex];

            const bool bForward = Edge.From == Nodes[Current].Id;
            const bool bReverse = Edge.To == Nodes[Current].Id;

            if (!bForward && !bReverse)
            {
                continue;
            }

            const FString& NeighborId =
                bForward ? Edge.To : Edge.From;

            const int32 Neighbor = Nodes.IndexOfByPredicate(
                [&NeighborId](const FWarehouseNode& Node)
                {
                    return Node.Id == NeighborId;
                });

            if (Neighbor == INDEX_NONE || Visited[Neighbor])
            {
                continue;
            }

            // Edge의 중간 좌표까지 포함해 실제 경로 길이 계산
            double EdgeLength = 0.0;
            FVector PreviousPosition = Nodes[Current].Position;

            if (bForward)
            {
                for (const FVector& Point : Edge.Points)
                {
                    EdgeLength += FVector::Dist2D(
                        PreviousPosition, Point);
                    PreviousPosition = Point;
                }
            }
            else
            {
                for (int32 p = Edge.Points.Num() - 1; p >= 0; --p)
                {
                    EdgeLength += FVector::Dist2D(
                        PreviousPosition, Edge.Points[p]);
                    PreviousPosition = Edge.Points[p];
                }
            }

            EdgeLength += FVector::Dist2D(
                PreviousPosition, Nodes[Neighbor].Position);

            const double NewDistance =
                Distances[Current] + EdgeLength;

            if (NewDistance < Distances[Neighbor])
            {
                Distances[Neighbor] = NewDistance;
                PreviousNodes[Neighbor] = Current;
                PreviousEdges[Neighbor] = EdgeIndex;
                PreviousReverse[Neighbor] = bReverse;
            }
        }
    }

    if (PreviousEdges[EndIndex] == INDEX_NONE)
    {
        UE_LOG(LogTemp, Warning,
            TEXT("No route found: %s -> %s"),
            *StartId, *EndId);
        return false;
    }

    int32 Current = EndIndex;

    while (Current != StartIndex)
    {
        if (Current == INDEX_NONE ||
            PreviousEdges[Current] == INDEX_NONE)
        {
            OutEdgeIndices.Reset();
            OutReverseFlags.Reset();
            return false;
        }

        OutEdgeIndices.Insert(PreviousEdges[Current], 0);
        OutReverseFlags.Insert(PreviousReverse[Current], 0);

        Current = PreviousNodes[Current];
    }

    UE_LOG(LogTemp, Warning,
        TEXT("Shortest route found: %s -> %s | Edges: %d"),
        *StartId, *EndId, OutEdgeIndices.Num());

    return true;
}

void AWarehouseMapLoader::GenerateMapInEditor()
{
    if (!LoadMap())
    {
        UE_LOG(LogTemp, Error,
            TEXT("[Warehouse] Failed to load map in editor"));
        return;
    }

    SpawnPaths();

    UE_LOG(LogTemp, Warning,
        TEXT("[Warehouse] Map generated in editor"));
}
