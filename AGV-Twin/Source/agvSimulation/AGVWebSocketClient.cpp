#include "AGVWebSocketClient.h"
#include "RiskMapManager.h"
#include "WebSocketsModule.h"
#include "Modules/ModuleManager.h"
#include "AGVRobot.h"
#include "AGVGrabbableObject.h"
#include "AGVDisplayShelf.h"
#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonReader.h"
#include "EngineUtils.h"
#include "TimerManager.h"
#include "Engine/World.h"
#include "Private/AGVLocalEndpoint.h"

namespace
{
bool IsValidTwinToken(const FString& Token)
{
    if (Token.Len() < 32 || Token.Len() > 128)
    {
        return false;
    }
    for (const TCHAR Ch : Token)
    {
        if (!((Ch >= 'A' && Ch <= 'Z') || (Ch >= 'a' && Ch <= 'z') ||
              (Ch >= '0' && Ch <= '9') || Ch == '_' || Ch == '-'))
        {
            return false;
        }
    }
    return true;
}

ARiskMapManager* FindUniqueRiskMap(UWorld* World)
{
    if (!World) return nullptr;
    ARiskMapManager* Found = nullptr;
    for (TActorIterator<ARiskMapManager> It(World); It; ++It)
    {
        if (!IsValid(*It)) continue;
        if (Found) return nullptr;
        Found = *It;
    }
    return Found;
}

void NotifyExternalDisconnect(UWorld* World)
{
    if (!World)
    {
        return;
    }
    ARiskMapManager* RiskMap = FindUniqueRiskMap(World);
    for (TActorIterator<AAGVRobot> It(World); It; ++It)
    {
        if (IsValid(*It))
        {
            (*It)->NotifyExternalDisconnected();
            if (RiskMap) RiskMap->RobotPoses.Remove((*It)->GetAGVId());
        }
    }

    for (TActorIterator<AAGVDisplayShelf> It(World); It; ++It)
    {
        if (IsValid(*It))
        {
            (*It)->ResetInventoryObservationReceipts();
        }
    }
}
}

AAGVWebSocketClient::AAGVWebSocketClient()
{
    PrimaryActorTick.bCanEverTick = false;
}

void AAGVWebSocketClient::BeginPlay()
{
    Super::BeginPlay();

    if (AGVLocal::IsLiveInventory() ? !Socket.IsValid() : bConnectOnBeginPlay)
    {
        ConnectToServer();
    }
}

void AAGVWebSocketClient::EndPlay(
    const EEndPlayReason::Type EndPlayReason)
{
    bShuttingDown = true;

    if (GetWorld())
    {
        GetWorld()->GetTimerManager().ClearTimer(
            ReconnectTimerHandle);
    }

    DisconnectFromServer();

    Super::EndPlay(EndPlayReason);
}

void AAGVWebSocketClient::ConnectToServer()
{
    if (bShuttingDown)
    {
        return;
    }

    const FString ConfiguredURL = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_URL"));
    if (!ConfiguredURL.IsEmpty())
    {
        if (!AGVLocal::ParseTwinURL(ConfiguredURL))
        {
            UE_LOG(LogTemp, Error, TEXT("[WebSocket] Invalid local AGV_TWIN_URL"));
            return;
        }
        ServerURL = ConfiguredURL;
    }

    bManualDisconnect = false;
    InitializedCargo.Reset();

    if (GetWorld())
    {
        GetWorld()->GetTimerManager().ClearTimer(
            ReconnectTimerHandle);
    }

    // 기존 연결 정리
    if (Socket.IsValid())
    {
        Socket->OnConnected().Clear();
        Socket->OnConnectionError().Clear();
        Socket->OnClosed().Clear();
        Socket->OnMessage().Clear();

        Socket->Close();
        Socket.Reset();
        NotifyExternalDisconnect(GetWorld());
    }

    FWebSocketsModule& WebSocketsModule =
        FModuleManager::LoadModuleChecked<FWebSocketsModule>(
            TEXT("WebSockets"));

    // Attach credentials only for an explicitly configured literal loopback URI.
    TMap<FString, FString> UpgradeHeaders;
    if (AGVLocal::ParseTwinURL(ServerURL))
    {
        const FString TwinToken = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_UNREAL_TOKEN"));
        if (!TwinToken.IsEmpty())
        {
            if (!IsValidTwinToken(TwinToken))
            {
                UE_LOG(LogTemp, Error, TEXT("[WebSocket] Invalid AGV_TWIN_UNREAL_TOKEN"));
                return;
            }
            UpgradeHeaders.Add(TEXT("X-AGV-Twin-Token"), TwinToken);
        }

        const FString ObservationToken = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_OBSERVATION_API_TOKEN"));
        if (!ObservationToken.IsEmpty())
        {
            if (!AGVLocal::IsValidObservationToken(ObservationToken))
            {
                UE_LOG(LogTemp, Error, TEXT("[WebSocket] Invalid AGV_OBSERVATION_API_TOKEN"));
                return;
            }
            UpgradeHeaders.Add(TEXT("Authorization"), FString(TEXT("Bearer ")) + ObservationToken);
        }
    }
    Socket = WebSocketsModule.CreateWebSocket(ServerURL, FString(), UpgradeHeaders);

    Socket->OnConnected().AddLambda([this]()
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Connected to server"));

            if (GetWorld())
            {
                GetWorld()->GetTimerManager().ClearTimer(
                    ReconnectTimerHandle);

                for (TActorIterator<AAGVRobot> It(GetWorld()); It; ++It)
                {
                    AAGVRobot* Robot = *It;

                    if (IsValid(Robot))
                    {
                        Robot->ResetExternalPoseInitialization();
                    }
                }
                for (TActorIterator<AAGVDisplayShelf> It(GetWorld()); It; ++It)
                {
                    if (IsValid(*It))
                    {
                        (*It)->ResetInventoryObservationReceipts();
                    }
                }
            }
        });

    Socket->OnConnectionError().AddLambda(
        [this](const FString& Error)
        {
            UE_LOG(LogTemp, Error,
                TEXT("[WebSocket] Connection error: %s"),
                *Error);

            NotifyExternalDisconnect(GetWorld());
            ScheduleReconnect();
        });

    Socket->OnClosed().AddLambda(
        [this](int32 StatusCode,
            const FString& Reason,
            bool bWasClean)
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Closed: %d / %s"),
                StatusCode, *Reason);

            NotifyExternalDisconnect(GetWorld());
            ScheduleReconnect();
        });

    Socket->OnMessage().AddLambda(
        [this](const FString& Message)
        {
            HandleMessage(Message);
        });

    UE_LOG(LogTemp, Warning,
        TEXT("[WebSocket] Connecting to %s"),
        *ServerURL);

    Socket->Connect();
}

void AAGVWebSocketClient::ScheduleReconnect()
{
    if (!bAutoReconnect ||
        bManualDisconnect ||
        bShuttingDown ||
        !GetWorld())
    {
        return;
    }

    FTimerManager& TimerManager =
        GetWorld()->GetTimerManager();

    // 이미 재연결이 예약되어 있다면 중복 예약 방지
    if (TimerManager.IsTimerActive(ReconnectTimerHandle))
    {
        return;
    }

    UE_LOG(LogTemp, Warning,
        TEXT("[WebSocket] Reconnecting in %.1f seconds"),
        ReconnectInterval);

    TimerManager.SetTimer(
        ReconnectTimerHandle,
        this,
        &AAGVWebSocketClient::AttemptReconnect,
        FMath::Max(ReconnectInterval, 0.1f),
        false
    );
}

void AAGVWebSocketClient::AttemptReconnect()
{
    if (bManualDisconnect || bShuttingDown)
    {
        return;
    }

    if (IsConnected())
    {
        return;
    }

    UE_LOG(LogTemp, Warning,
        TEXT("[WebSocket] Attempting reconnection..."));

    ConnectToServer();
}

void AAGVWebSocketClient::DisconnectFromServer()
{
    // 수동 연결 종료 시 자동 재연결하지 않음
    bManualDisconnect = true;

    if (GetWorld())
    {
        GetWorld()->GetTimerManager().ClearTimer(
            ReconnectTimerHandle);
    }

    if (Socket.IsValid())
    {
        Socket->OnConnected().Clear();
        Socket->OnConnectionError().Clear();
        Socket->OnClosed().Clear();
        Socket->OnMessage().Clear();

        Socket->Close();
        Socket.Reset();
    }

    if (!bShuttingDown)
    {
        NotifyExternalDisconnect(GetWorld());
    }
    UE_LOG(LogTemp, Warning,
        TEXT("[WebSocket] Disconnected manually"));
}

bool AAGVWebSocketClient::IsConnected() const
{
    return Socket.IsValid() && Socket->IsConnected();
}

void AAGVWebSocketClient::HandleMessage(
    const FString& Message)
{
    UE_LOG(LogTemp, Warning,
        TEXT("[WebSocket] Received: %s"),
        *Message);

    TSharedPtr<FJsonObject> RootObject;

    TSharedRef<TJsonReader<>> Reader =
        TJsonReaderFactory<>::Create(Message);

    if (!FJsonSerializer::Deserialize(Reader, RootObject)
        || !RootObject.IsValid())
    {
        UE_LOG(LogTemp, Error,
            TEXT("[WebSocket] Invalid JSON"));
        return;
    }

    FString MessageType;

    if (!RootObject->TryGetStringField(
        TEXT("type"), MessageType))
    {
        return;
    }

    if (MessageType == TEXT("shelf.inventory"))
    {
        const TSharedPtr<FJsonObject>* DataObject =
            nullptr;

        if (!RootObject->TryGetObjectField(
            TEXT("data"), DataObject) ||
            !DataObject ||
            !DataObject->IsValid())
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[Inventory] Invalid data"));

            return;
        }

        HandleShelfInventory(*DataObject);

        return;
    }

    // 위험도 지도 데이터 처리
    if (MessageType == TEXT("robot.risk"))
    {
        const TSharedPtr<FJsonObject>* DataObject = nullptr;

        if (!RootObject->TryGetObjectField(
            TEXT("data"), DataObject) ||
            !DataObject || !DataObject->IsValid())
        {
            return;
        }

        FString AGVId;
        FString Status;

        double X = 0.0;
        double Y = 0.0;
        double DistanceCm = 0.0;
        double Risk = 0.0;

        if (!(*DataObject)->TryGetStringField(
            TEXT("agv_id"), AGVId) ||
            !(*DataObject)->TryGetStringField(
                TEXT("status"), Status))
        {
            return;
        }

        // 측정 실패 시 기존 위험도 유지
        if (Status == TEXT("UNKNOWN"))
        {
            return;
        }

        if (!(*DataObject)->TryGetNumberField(
            TEXT("x"), X) ||
            !(*DataObject)->TryGetNumberField(
                TEXT("y"), Y) ||
            !(*DataObject)->TryGetNumberField(
                TEXT("distance_cm"), DistanceCm) ||
            !(*DataObject)->TryGetNumberField(
                TEXT("risk"), Risk))
        {
            return;
        }

        // 데이터 유효성 검사
        if (!FMath::IsFinite(X) ||
            !FMath::IsFinite(Y) ||
            !FMath::IsFinite(DistanceCm) ||
            !FMath::IsFinite(Risk) ||
            DistanceCm < 2.0 ||
            DistanceCm >= 199.0 ||
            Risk < 0.0 ||
            Risk > 100.0 ||
            FMath::FloorToDouble(Risk) != Risk)
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[RiskMap] Invalid risk data"));

            return;
        }

        // 등록된 AGV인지 확인
        if (!GetWorld() ||
            !IsValid(FindRobotById(AGVId)))
        {
            return;
        }

        // 레벨에 배치된 RiskMapManager 검색
        ARiskMapManager* Manager = nullptr;

        for (TActorIterator<ARiskMapManager>
            It(GetWorld()); It; ++It)
        {
            if (!IsValid(*It))
            {
                continue;
            }

            if (Manager)
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[RiskMap] Duplicate managers"));

                return;
            }

            Manager = *It;
        }

        if (!IsValid(Manager))
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[RiskMap] Manager not found"));

            return;
        }

        // 해당 좌표의 위험도 갱신
        const bool bUpdated = Manager->UpdateRisk(
            static_cast<float>(X),
            static_cast<float>(Y),
            static_cast<float>(DistanceCm),
            static_cast<int32>(Risk),
            Status
        );

        if (bUpdated)
        {
            UE_LOG(LogTemp, Log,
                TEXT("[RiskMap] Updated: %s "
                    "X=%.3f Y=%.3f Risk=%d"),
                *AGVId,
                X,
                Y,
                static_cast<int32>(Risk));
        }

        return;
    }

    if (MessageType == TEXT("robot.state"))
    {
        const TSharedPtr<FJsonObject>* DataObject = nullptr;

        if (!RootObject->TryGetObjectField(TEXT("data"), DataObject) ||
            !DataObject || !DataObject->IsValid())
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] robot.state missing data"));
            return;
        }

        FString AGVId;
        FString Status;
        FString CurrentNode;
        double Battery = 0.0;

        (*DataObject)->TryGetStringField(TEXT("agv_id"), AGVId);
        (*DataObject)->TryGetStringField(TEXT("status"), Status);
        (*DataObject)->TryGetStringField(TEXT("current_node"), CurrentNode);
        bool bReportedBatteryKnown = true;
        if ((*DataObject)->HasField(TEXT("battery_known")) &&
            !(*DataObject)->TryGetBoolField(TEXT("battery_known"), bReportedBatteryKnown))
        {
            bReportedBatteryKnown = false;
        }
        const bool bBatteryKnown = bReportedBatteryKnown &&
            (*DataObject)->TryGetNumberField(TEXT("battery"), Battery) &&
            FMath::IsFinite(Battery) && Battery >= 0.0 && Battery <= 100.0;

        // AGV ID가 없는 메시지는 처리하지 않음
        if (AGVId.IsEmpty())
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Missing agv_id in robot.state"));
            return;
        }

        // 해당 ID의 AGV 검색
        AAGVRobot* Robot = FindRobotById(AGVId);
        ARiskMapManager* RiskMap = FindUniqueRiskMap(GetWorld());

        if (!IsValid(Robot))
        {
            if (RiskMap) RiskMap->RobotPoses.Remove(AGVId);
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] AGV not found: %s"),
                *AGVId);
            return;
        }

        // 해당 AGV의 서버 상태 갱신
        Robot->UpdateServerObservation(
            Status,
            CurrentNode,
            static_cast<float>(Battery),
            bBatteryKnown
        );

        bool bPositionValid = true;
        const bool bHasValidity = (*DataObject)->HasField(TEXT("position_valid"));
        if (bHasValidity &&
            (!(*DataObject)->TryGetBoolField(TEXT("position_valid"), bPositionValid) || !bPositionValid))
        {
            // An offline/stale/error report carries no current coordinates.
            if (RiskMap) RiskMap->RobotPoses.Remove(AGVId);
            Robot->InvalidateExternalObservation();
            return;
        }

        // 서버 좌표 확인
        double X = 0.0;
        double Y = 0.0;
        double Yaw = 0.0;

        const bool bHasX =
            (*DataObject)->TryGetNumberField(TEXT("x"), X);

        const bool bHasY =
            (*DataObject)->TryGetNumberField(TEXT("y"), Y);

        const bool bHasYaw =
            (*DataObject)->TryGetNumberField(TEXT("yaw"), Yaw) && FMath::IsFinite(Yaw);

        if (bHasX && bHasY && FMath::IsFinite(X) && FMath::IsFinite(Y))
        {
            // Retain the actor rotation without reporting it as a measured heading.
            Robot->UpdateExternalPose(static_cast<float>(X), static_cast<float>(Y),
                static_cast<float>(bHasYaw ? Yaw : Robot->GetActorRotation().Yaw));
            if (RiskMap)
            {
                RiskMap->UpdateRobotPose(AGVId, static_cast<float>(X), static_cast<float>(Y),
                    bHasYaw ? static_cast<float>(Yaw) : 0.0f, bHasYaw, bHasValidity);
            }
        }
        else
        {
            if (RiskMap) RiskMap->RobotPoses.Remove(AGVId);
            if (!CurrentNode.IsEmpty()) Robot->UpdateExternalPosition(CurrentNode);
            else Robot->InvalidateExternalObservation();
        }

        // Native live snapshots carry the authoritative product or explicit
        // null. Passive tracking omits carrying entirely and must not clear it.
        if (AGVLocal::IsLiveInventory() && !InitializedCargo.Contains(AGVId))
        {
            const TSharedPtr<FJsonValue>* Carrying = (*DataObject)->Values.Find(TEXT("carrying"));
            if (Carrying && Carrying->IsValid())
            {
                TOptional<EProductType> Observed;
                FString ProductName;
                EProductType ProductType;
                const bool bKnownEmpty = (*Carrying)->Type == EJson::Null;
                const bool bKnownProduct = (*Carrying)->Type == EJson::String
                    && (*Carrying)->TryGetString(ProductName)
                    && TryParseProductType(ProductName, ProductType);
                if (bKnownProduct)
                {
                    Observed = ProductType;
                }
                if ((bKnownEmpty || bKnownProduct) && Robot->RestoreExternalCargo(Observed))
                {
                    InitializedCargo.Add(AGVId);
                }
            }
        }

        return;
    }

    // 실제 AGV의 집기 / 놓기 결과 처리
    if (MessageType == TEXT("robot.action"))
    {
        const TSharedPtr<FJsonObject>* DataObject = nullptr;

        if (!RootObject->TryGetObjectField(TEXT("data"), DataObject) ||
            !DataObject || !DataObject->IsValid())
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] robot.action missing data"));
            return;
        }

        FString AGVId;
        FString Action;
        FString Result;

        (*DataObject)->TryGetStringField(TEXT("agv_id"), AGVId);
        (*DataObject)->TryGetStringField(TEXT("action"), Action);
        (*DataObject)->TryGetStringField(TEXT("result"), Result);

        if (AGVId.IsEmpty() || Action.IsEmpty())
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Invalid robot.action fields"));
            return;
        }

        // 실제 AGV에서 성공한 작업만 반영
        if (Result != TEXT("success"))
        {
            UE_LOG(LogTemp, Log,
                TEXT("[WebSocket] Action ignored: %s, result=%s"),
                *Action, *Result);
            return;
        }

        AAGVRobot* Robot = FindRobotById(AGVId);

        if (!IsValid(Robot))
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Action target AGV not found: %s"),
                *AGVId);
            return;
        }

        bool bApplied = false;

        if (Action == TEXT("grab"))
        {
            FString ProductTypeString;
            FString ShelfId;
            double SlotIndexNumber = -1.0;

            if (!(*DataObject)->TryGetStringField(
                TEXT("product_type"), ProductTypeString) ||
                !(*DataObject)->TryGetStringField(
                    TEXT("shelf_id"), ShelfId) ||
                !(*DataObject)->TryGetNumberField(
                    TEXT("slot_index"), SlotIndexNumber))
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Missing grab fields"));

                return;
            }

            if (!FMath::IsFinite(SlotIndexNumber) ||
                SlotIndexNumber < 0.0 ||
                SlotIndexNumber >= 4.0 ||
                FMath::FloorToDouble(SlotIndexNumber)
                != SlotIndexNumber)
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Invalid grab slot"));

                return;
            }

            const int32 SlotIndex =
                static_cast<int32>(SlotIndexNumber);

            EProductType ProductType;

            if (!TryParseProductType(
                ProductTypeString,
                ProductType))
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Unknown product type"));

                return;
            }

            AAGVDisplayShelf* SourceShelf =
                FindShelfById(ShelfId);

            if (!IsValid(SourceShelf))
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Shelf not found: %s"),
                    *ShelfId);

                return;
            }

            bApplied = Robot->ApplyExternalGrabSuccessAtSlot(
                SourceShelf,
                SlotIndex,
                ProductType
            );
        }
        else if (Action == TEXT("release"))
        {
            bApplied = Robot->ApplyExternalReleaseSuccess();
        }
        else if (Action == TEXT("place"))
        {
            FString ShelfId;
            double SlotIndexNumber = -1.0;

            if (!(*DataObject)->TryGetStringField(
                TEXT("shelf_id"), ShelfId) ||
                !(*DataObject)->TryGetNumberField(
                    TEXT("slot_index"), SlotIndexNumber))
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] place missing shelf_id or slot_index"));
                return;
            }

            if (ShelfId.IsEmpty() ||
                !FMath::IsFinite(SlotIndexNumber) ||
                SlotIndexNumber < 0.0 ||
                SlotIndexNumber > 2147483647.0 ||
                FMath::FloorToDouble(SlotIndexNumber) != SlotIndexNumber)
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Invalid place destination"));
                return;
            }

            const int32 SlotIndex = static_cast<int32>(SlotIndexNumber);

            AAGVDisplayShelf* TargetShelf = nullptr;

            // ShelfId로 적재 대상 검색
            for (TActorIterator<AAGVDisplayShelf> It(GetWorld()); It; ++It)
            {
                AAGVDisplayShelf* Shelf = *It;

                if (!IsValid(Shelf) || Shelf->GetShelfId() != ShelfId)
                {
                    continue;
                }

                // 동일한 ShelfId가 두 개 이상 있으면 처리 중단
                if (TargetShelf)
                {
                    UE_LOG(LogTemp, Error,
                        TEXT("[WebSocket] Duplicate ShelfId: %s"),
                        *ShelfId);
                    return;
                }

                TargetShelf = Shelf;
            }

            if (!IsValid(TargetShelf))
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Shelf not found: %s"),
                    *ShelfId);
                return;
            }

            if (AGVLocal::IsLiveInventory() && (*DataObject)->HasField(TEXT("product_type")))
            {
                FString ProductTypeString;
                EProductType ProductType;
                if (!(*DataObject)->TryGetStringField(TEXT("product_type"), ProductTypeString)
                    || !TryParseProductType(ProductTypeString, ProductType))
                {
                    return;
                }
                bApplied = Robot->ApplyExternalPlaceResult(TargetShelf, SlotIndex, ProductType);
            }
            else
            {
                bApplied = Robot->ApplyExternalPlaceSuccess(TargetShelf, SlotIndex);
            }
        }
        else
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Unknown action: %s"),
                *Action);
            return;
        }

        if (AGVLocal::IsLiveInventory())
        {
            if (bApplied)
            {
                InitializedCargo.Add(AGVId);
            }
            else
            {
                // A failed visual transfer can be repaired by the next
                // authoritative robot state and independent inventory update.
                InitializedCargo.Remove(AGVId);
            }
        }
        UE_LOG(LogTemp, Log,
            TEXT("[WebSocket] Action %s: AGV=%s, action=%s"),
            bApplied ? TEXT("applied") : TEXT("not applied"),
            *AGVId,
            *Action);

        return;
    }

    if (MessageType != TEXT("robot.route"))
    {
        return;
    }

    const TSharedPtr<FJsonObject>* DataObject = nullptr;

    if (!RootObject->TryGetObjectField(
        TEXT("data"), DataObject)
        || !DataObject
        || !DataObject->IsValid())
    {
        return;
    }

    FString AgvId;
    FString ReleasedUntil;

    if (!(*DataObject)->TryGetStringField(
        TEXT("agv_id"), AgvId)
        || !(*DataObject)->TryGetStringField(
            TEXT("released_until"), ReleasedUntil))
    {
        return;
    }

    const TArray<TSharedPtr<FJsonValue>>* NodesArray = nullptr;

    if (!(*DataObject)->TryGetArrayField(
        TEXT("nodes"), NodesArray))
    {
        return;
    }

    TArray<FString> NodeIds;

    for (const TSharedPtr<FJsonValue>& Value : *NodesArray)
    {
        FString NodeId;

        if (!Value.IsValid() || !Value->TryGetString(NodeId))
        {
            UE_LOG(LogTemp, Error,
                TEXT("[WebSocket] Invalid route node"));
            return;
        }

        NodeIds.Add(NodeId);
    }

    UE_LOG(LogTemp, Warning,
        TEXT("[WebSocket] Route received: %s, nodes=%d, released_until=%s"),
        *AgvId,
        NodeIds.Num(),
        *ReleasedUntil);

    AAGVRobot* Robot = FindRobotById(AgvId);

    if (!IsValid(Robot))
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[WebSocket] Route target AGV not found: %s"),
            *AgvId);
        return;
    }

    Robot->StartServerRoute(
        NodeIds,
        ReleasedUntil
    );
}

AAGVRobot* AAGVWebSocketClient::FindRobotById(
    const FString& InAGVId) const
{
    if (!GetWorld() || InAGVId.IsEmpty())
    {
        return nullptr;
    }

    AAGVRobot* FoundRobot = nullptr;

    for (TActorIterator<AAGVRobot> It(GetWorld()); It; ++It)
    {
        AAGVRobot* Robot = *It;

        if (IsValid(Robot) &&
            Robot->GetAGVId() == InAGVId)
        {
            if (FoundRobot)
            {
                UE_LOG(LogTemp, Error,
                    TEXT("[WebSocket] Duplicate AGV ID: %s"),
                    *InAGVId);

                return nullptr;
            }

            FoundRobot = Robot;
        }
    }

    return FoundRobot;
}

AAGVDisplayShelf* AAGVWebSocketClient::FindShelfById(
    const FString& InShelfId
) const
{
    if (!GetWorld() || InShelfId.IsEmpty())
    {
        return nullptr;
    }

    AAGVDisplayShelf* TargetShelf = nullptr;

    for (TActorIterator<AAGVDisplayShelf>
        It(GetWorld()); It; ++It)
    {
        AAGVDisplayShelf* Shelf = *It;

        if (!IsValid(Shelf) ||
            Shelf->GetShelfId() != InShelfId)
        {
            continue;
        }

        if (TargetShelf)
        {
            UE_LOG(LogTemp, Error,
                TEXT("[WebSocket] Duplicate ShelfId: %s"),
                *InShelfId);

            return nullptr;
        }

        TargetShelf = Shelf;
    }

    return TargetShelf;
}

bool AAGVWebSocketClient::TryParseProductType(
    const FString& ProductTypeString,
    EProductType& OutProductType
) const
{
    if (ProductTypeString == TEXT("Milk"))
    {
        OutProductType = EProductType::Milk;
    }
    else if (ProductTypeString == TEXT("Tissue"))
    {
        OutProductType = EProductType::Tissue;
    }
    else if (ProductTypeString == TEXT("Egg"))
    {
        OutProductType = EProductType::Egg;
    }
    else if (ProductTypeString == TEXT("Juice"))
    {
        OutProductType = EProductType::Juice;
    }
    else
    {
        return false;
    }

    return true;
}

void AAGVWebSocketClient::HandleShelfInventory(
    const TSharedPtr<FJsonObject>& DataObject
)
{
    if (!DataObject.IsValid())
    {
        return;
    }

    FString ShelfId;
    double SlotIndexNumber = -1.0;
    bool bOccupied = false;

    if (!DataObject->TryGetStringField(
        TEXT("shelf_id"), ShelfId) ||
        !DataObject->TryGetNumberField(
            TEXT("slot_index"), SlotIndexNumber) ||
        !DataObject->TryGetBoolField(
            TEXT("occupied"), bOccupied))
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[Inventory] Missing fields"));

        return;
    }

    // Validate slot index
    if (!FMath::IsFinite(SlotIndexNumber) ||
        SlotIndexNumber < 0.0 ||
        SlotIndexNumber >= 4.0 ||
        FMath::FloorToDouble(SlotIndexNumber)
        != SlotIndexNumber)
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[Inventory] Invalid slot index"));

        return;
    }

    const int32 SlotIndex =
        static_cast<int32>(SlotIndexNumber);

    AAGVDisplayShelf* Shelf =
        FindShelfById(ShelfId);

    if (!IsValid(Shelf))
    {
        UE_LOG(LogTemp, Warning,
            TEXT("[Inventory] Shelf not found: %s"),
            *ShelfId);

        return;
    }

    bool bApplied = false;

    if (bOccupied)
    {
        FString ProductTypeString;

        if (!DataObject->TryGetStringField(
            TEXT("product_type"), ProductTypeString))
        {
            return;
        }

        EProductType ProductType;

        if (!TryParseProductType(
            ProductTypeString, ProductType))
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[Inventory] Unknown product: %s"),
                *ProductTypeString);

            return;
        }

        bApplied = Shelf->SetObservedSlotProduct(
            SlotIndex,
            ProductType
        );
    }
    else
    {
        bApplied = Shelf->ClearSlotProduct(
            SlotIndex
        );
    }

    Shelf->RecordInventoryObservation(SlotIndex, bApplied);
    UE_LOG(LogTemp, Log,
        TEXT("[Inventory] %s: Shelf=%s, Slot=%d, Occupied=%s"),
        bApplied ? TEXT("Applied") : TEXT("Failed"),
        *ShelfId,
        SlotIndex,
        bOccupied ? TEXT("true") : TEXT("false"));
}
