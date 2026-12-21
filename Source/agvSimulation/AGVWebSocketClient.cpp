#include "AGVWebSocketClient.h"
#include "Private/N02MapTracking.h"
#include "RiskMapManager.h"
#include "WebSocketsModule.h"
#include "Modules/ModuleManager.h"
#include "AGVRobot.h"
#include "AGVGrabbableObject.h"
#include "AGVDisplayShelf.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonWriter.h"
#include "Serialization/JsonReader.h"
#include "EngineUtils.h"
#include "TimerManager.h"
#include "Async/Async.h"
#include "Dom/JsonValue.h"
#include "Engine/World.h"

AAGVWebSocketClient::AAGVWebSocketClient()
{
    PrimaryActorTick.bCanEverTick = false;
}

void AAGVWebSocketClient::BeginPlay()
{
    Super::BeginPlay();
    RecoveryWorld = GetWorld();
    if (RecoveryWorld.IsValid())
    {
        RecoveryWorldId = FGuid::NewGuid().ToString(EGuidFormats::Digits);
    }

    if (bConnectOnBeginPlay)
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
    if (bShuttingDown || N02Tracking::Enabled())
    {
        return;
    }

    bManualDisconnect = false;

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
    }

    FWebSocketsModule& WebSocketsModule =
        FModuleManager::LoadModuleChecked<FWebSocketsModule>(
            TEXT("WebSockets"));

    // The token is supplied at process start; never embed it in the project or URL.
    const FString TwinToken = FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_UNREAL_TOKEN"));
    TMap<FString, FString> UpgradeHeaders;
    if (!TwinToken.IsEmpty() && ServerURL.Equals(
            TEXT("ws://127.0.0.1:8000/ws/digital-twin"), ESearchCase::CaseSensitive))
    {
        UpgradeHeaders.Add(TEXT("X-AGV-Twin-Token"), TwinToken);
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
            }
        });

    Socket->OnConnectionError().AddLambda(
        [this](const FString& Error)
        {
            UE_LOG(LogTemp, Error,
                TEXT("[WebSocket] Connection error: %s"),
                *Error);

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

    // Team proposal for the authenticated, local web-order demo only.
    // The reply is tied to this exact connection and current game world.
    if (MessageType == TEXT("shelf.snapshot.request"))
    {
        const TSharedPtr<FJsonObject>* Data = nullptr;
        FString RequestId;
        const TArray<TSharedPtr<FJsonValue>>* ShelfIds = nullptr;
        if (!RootObject->TryGetObjectField(TEXT("data"), Data) ||
            !Data || !Data->IsValid() ||
            !(*Data)->TryGetStringField(TEXT("request_id"), RequestId) ||
            RequestId.IsEmpty() || RequestId.Len() > 128 ||
            !(*Data)->TryGetArrayField(TEXT("shelf_ids"), ShelfIds) ||
            !ShelfIds || ShelfIds->IsEmpty() || ShelfIds->Num() > 32 || !Socket.IsValid())
        {
            return;
        }

        TSet<FString> RequestedShelves;
        for (const TSharedPtr<FJsonValue>& Value : *ShelfIds)
        {
            FString ShelfId;
            if (!Value.IsValid() || !Value->TryGetString(ShelfId) || ShelfId.IsEmpty() ||
                ShelfId.Len() > 128 || RequestedShelves.Contains(ShelfId))
            {
                return;
            }
            RequestedShelves.Add(ShelfId);
        }

        TWeakObjectPtr<AAGVWebSocketClient> WeakSelf(this);
        TWeakPtr<IWebSocket> RequestSocket(Socket);
        AsyncTask(ENamedThreads::GameThread, [WeakSelf, RequestSocket, RequestId, RequestedShelves]()
        {
            AAGVWebSocketClient* Self = WeakSelf.Get();
            TSharedPtr<IWebSocket> Connection = RequestSocket.Pin();
            if (!IsValid(Self) || !Connection.IsValid() ||
                Self->Socket != Connection || !Connection->IsConnected() || !Self->GetWorld() ||
                Self->RecoveryWorld.Get() != Self->GetWorld() || Self->RecoveryWorldId.IsEmpty())
            {
                return;
            }

            TArray<TSharedPtr<FJsonValue>> ShelfValues;
            for (TActorIterator<AAGVDisplayShelf> It(Self->GetWorld()); It; ++It)
            {
                AAGVDisplayShelf* Shelf = *It;
                if (!IsValid(Shelf) || !RequestedShelves.Contains(Shelf->GetShelfId()))
                {
                    continue;
                }
                if (!Shelf->IsSlotSnapshotValid())
                {
                    // Fail closed; the server must not treat unknown slots as empty.
                    return;
                }
                FString ProductType = TEXT("Unknown");
                switch (Shelf->GetShelfProductType())
                {
                    case EProductType::Red: ProductType = TEXT("Red"); break;
                    case EProductType::Green: ProductType = TEXT("Green"); break;
                    case EProductType::Blue: ProductType = TEXT("Blue"); break;
                    default: break;
                }
                TSharedRef<FJsonObject> ShelfObject = MakeShared<FJsonObject>();
                ShelfObject->SetStringField(TEXT("shelf_id"), Shelf->GetShelfId());
                ShelfObject->SetStringField(TEXT("product_type"), ProductType);
                TArray<TSharedPtr<FJsonValue>> Slots;
                for (int32 Index = 0; Index < Shelf->GetSlotCount(); ++Index)
                {
                    Slots.Add(MakeShared<FJsonValueBoolean>(Shelf->IsSlotOccupied(Index)));
                }
                ShelfObject->SetArrayField(TEXT("slots"), Slots);
                ShelfValues.Add(MakeShared<FJsonValueObject>(ShelfObject));
            }

            TSharedRef<FJsonObject> Data = MakeShared<FJsonObject>();
            Data->SetStringField(TEXT("request_id"), RequestId);
            Data->SetArrayField(TEXT("shelves"), ShelfValues);
            // Display pose is a simulated observation, never physical evidence.
            // Missing, duplicate, or non-external demo AGVs fail closed.
            TArray<TSharedPtr<FJsonValue>> RobotValues;
            TSet<FString> SeenRobots;
            for (TActorIterator<AAGVRobot> It(Self->GetWorld()); It; ++It)
            {
                AAGVRobot* Robot = *It;
                if (!IsValid(Robot))
                {
                    return;
                }
                const FString Id = Robot->GetAGVId();
                if ((Id != TEXT("AGV_01") && Id != TEXT("AGV_02")) || SeenRobots.Contains(Id) ||
                    !Robot->IsRecoveryPoseValid())
                {
                    return;
                }
                SeenRobots.Add(Id);
                const FVector Position = Robot->GetActorLocation();
                const double Scale = Robot->GetExternalPositionScale();
                const double X = Position.X / Scale;
                const double Y = Position.Y / Scale;
                const double Yaw = Robot->GetActorRotation().Yaw;
                if (!FMath::IsFinite(X) || !FMath::IsFinite(Y) || !FMath::IsFinite(Yaw))
                {
                    return;
                }
                TSharedRef<FJsonObject> RobotObject = MakeShared<FJsonObject>();
                RobotObject->SetStringField(TEXT("agv_id"), Id);
                RobotObject->SetNumberField(TEXT("x"), X);
                RobotObject->SetNumberField(TEXT("y"), Y);
                RobotObject->SetNumberField(TEXT("yaw"), Yaw);
                RobotObject->SetBoolField(TEXT("carrying"), Robot->IsHoldingObject());
                RobotObject->SetBoolField(TEXT("interpolating"), Robot->IsRecoveryInterpolating());
                RobotValues.Add(MakeShared<FJsonValueObject>(RobotObject));
            }
            if (SeenRobots.Num() != 2 || !SeenRobots.Contains(TEXT("AGV_01")) ||
                !SeenRobots.Contains(TEXT("AGV_02")))
            {
                return;
            }
            Data->SetStringField(TEXT("world_id"), Self->RecoveryWorldId);
            TArray<TSharedPtr<FJsonValue>> PickupValues;
            for (int32 I = 0; I < 2; ++I)
            {
                const EProductType Type = I == 0 ? EProductType::Red : EProductType::Blue;
                int32 Available = 0;
                FVector Center;
                if (!AAGVRobot::GetPickupAvailability(Self->GetWorld(), Type, Available, Center)) return;
                TSharedRef<FJsonObject> Pickup = MakeShared<FJsonObject>();
                Pickup->SetStringField(TEXT("source_id"), I == 0 ? TEXT("D01") : TEXT("D06"));
                Pickup->SetStringField(TEXT("product_type"), I == 0 ? TEXT("Red") : TEXT("Blue"));
                Pickup->SetNumberField(TEXT("available"), Available);
                PickupValues.Add(MakeShared<FJsonValueObject>(Pickup));
            }
            Data->SetArrayField(TEXT("pickups"), PickupValues);
            Data->SetArrayField(TEXT("robots"), RobotValues);
            TSharedRef<FJsonObject> Reply = MakeShared<FJsonObject>();
            Reply->SetStringField(TEXT("type"), TEXT("shelf.snapshot"));
            Reply->SetObjectField(TEXT("data"), Data);
            FString Json;
            TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Json);
            if (FJsonSerializer::Serialize(Reply, Writer) && Self->Socket == Connection &&
                Connection->IsConnected())
            {
                Connection->Send(Json);
            }
        });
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
        (*DataObject)->TryGetNumberField(TEXT("battery"), Battery);

        UE_LOG(LogTemp, Warning,
            TEXT("[WebSocket] State received: %s, %s, %s, %.1f"),
            *AGVId,
            *Status,
            *CurrentNode,
            Battery);

        // AGV ID가 없는 메시지는 처리하지 않음
        if (AGVId.IsEmpty())
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Missing agv_id in robot.state"));
            return;
        }

        // 해당 ID의 AGV 검색
        AAGVRobot* Robot = FindRobotById(AGVId);

        if (!IsValid(Robot))
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] AGV not found: %s"),
                *AGVId);
            return;
        }

        // 해당 AGV의 서버 상태 갱신
        Robot->UpdateServerState(
            Status,
            CurrentNode,
            static_cast<float>(Battery)
        );

        // 서버 좌표 확인
        double X = 0.0;
        double Y = 0.0;
        double Yaw = 0.0;

        const bool bHasX =
            (*DataObject)->TryGetNumberField(TEXT("x"), X);

        const bool bHasY =
            (*DataObject)->TryGetNumberField(TEXT("y"), Y);

        const bool bHasYaw =
            (*DataObject)->TryGetNumberField(TEXT("yaw"), Yaw);

        if (bHasX && bHasY && bHasYaw &&
            FMath::IsFinite(X) && FMath::IsFinite(Y) && FMath::IsFinite(Yaw))
        {
            Robot->UpdateExternalPose(
                static_cast<float>(X),
                static_cast<float>(Y),
                static_cast<float>(Yaw)
            );

            if (GetWorld())
            {
                ARiskMapManager* Manager = nullptr;
                for (TActorIterator<ARiskMapManager> It(GetWorld()); It; ++It)
                {
                    if (!IsValid(*It)) continue;
                    if (Manager) { Manager = nullptr; break; }
                    Manager = *It;
                }
                if (IsValid(Manager))
                    Manager->UpdateRobotPose(AGVId, static_cast<float>(X),
                        static_cast<float>(Y), static_cast<float>(Yaw));
            }
        }
        else if (!CurrentNode.IsEmpty())
        {
            Robot->UpdateExternalPosition(CurrentNode);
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

        // Correlated local-demo actions must prove the rendered robot is
        // actually close to the requested map position before mutating items.
        // Legacy actions with no correlation metadata keep their old behaviour.
        FString OrderId;
        FString ActionId;
        const bool bHasOrderId = (*DataObject)->HasField(TEXT("order_id"));
        const bool bHasActionId = (*DataObject)->HasField(TEXT("action_id"));
        const bool bCorrelated =
            (*DataObject)->TryGetStringField(TEXT("order_id"), OrderId) &&
            (*DataObject)->TryGetStringField(TEXT("action_id"), ActionId) &&
            !OrderId.IsEmpty() && !ActionId.IsEmpty();

        if ((bHasOrderId || bHasActionId) && !bCorrelated)
        {
            UE_LOG(LogTemp, Warning, TEXT("[WebSocket] Invalid action correlation"));
            return;
        }

        bool bPositionAllowed = true;
        if (bCorrelated)
        {
            double ExpectedX = 0.0;
            double ExpectedY = 0.0;
            const float Scale = Robot->GetExternalPositionScale();
            const FVector Actual = Robot->GetActorLocation();
            bPositionAllowed =
                (*DataObject)->TryGetNumberField(TEXT("expected_x"), ExpectedX) &&
                (*DataObject)->TryGetNumberField(TEXT("expected_y"), ExpectedY) &&
                FMath::IsFinite(ExpectedX) && FMath::IsFinite(ExpectedY) &&
                FMath::Abs(ExpectedX) <= 1000.0 && FMath::Abs(ExpectedY) <= 1000.0 &&
                FMath::IsFinite(Scale) && Scale > 0.0f &&
                FMath::IsFinite(Actual.X) && FMath::IsFinite(Actual.Y);
            if (bPositionAllowed)
            {
                const FVector Expected(ExpectedX * Scale, ExpectedY * Scale, Actual.Z);
                bPositionAllowed = FVector::Dist2D(Actual, Expected) <= 25.0;
            }
            if (!bPositionAllowed)
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Correlated action blocked: AGV=%s, action=%s, position=%s"),
                    *AGVId, *Action, *Actual.ToString());
            }
        }

        bool bApplied = false;

        if (!bPositionAllowed)
        {
            // Reply applied=false below without attempting the action.
        }
        else if (Action == TEXT("grab"))
        {
            FString ProductTypeString;

            if (!(*DataObject)->TryGetStringField(
                TEXT("product_type"), ProductTypeString))
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Missing product_type"));
                return;
            }

            EProductType ProductType;

            if (ProductTypeString == TEXT("Milk"))
            {
                ProductType = EProductType::Milk;
            }
            else if (ProductTypeString == TEXT("Tissue"))
            {
                ProductType = EProductType::Tissue;
            }
            else if (ProductTypeString == TEXT("Egg"))
            {
                ProductType = EProductType::Egg;
            }
            else if (ProductTypeString == TEXT("Juice"))
            {
                ProductType = EProductType::Juice;
            }
            else if (ProductTypeString == TEXT("Red"))
            {
                ProductType = EProductType::Red;
            }
            else if (ProductTypeString == TEXT("Green"))
            {
                ProductType = EProductType::Green;
            }
            else if (ProductTypeString == TEXT("Blue"))
            {
                ProductType = EProductType::Blue;
            }
            else
            {
                UE_LOG(LogTemp, Warning,
                    TEXT("[WebSocket] Unknown product type: %s"),
                    *ProductTypeString);
                return;
            }

            int32 PickupCount = 0;
            FVector PickupCenter;
            double PickupX = 0.0;
            double PickupY = 0.0;
            const bool bSourceMatches = bCorrelated &&
                (*DataObject)->TryGetNumberField(TEXT("expected_x"), PickupX) &&
                (*DataObject)->TryGetNumberField(TEXT("expected_y"), PickupY) &&
                AAGVRobot::GetPickupAvailability(GetWorld(), ProductType, PickupCount, PickupCenter) &&
                FVector::Dist2D(PickupCenter, FVector(PickupX * Robot->GetExternalPositionScale(),
                    PickupY * Robot->GetExternalPositionScale(), PickupCenter.Z)) <= 1.0;
            bApplied = bSourceMatches && Robot->ApplyExternalGrabSuccess(ProductType);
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

            bApplied = Robot->ApplyExternalPlaceSuccess(
                TargetShelf,
                SlotIndex
            );
        }
        else
        {
            UE_LOG(LogTemp, Warning,
                TEXT("[WebSocket] Unknown action: %s"),
                *Action);
            return;
        }

        UE_LOG(LogTemp, Log,
            TEXT("[WebSocket] Action %s: AGV=%s, action=%s"),
            bApplied ? TEXT("applied") : TEXT("not applied"),
            *AGVId,
            *Action);

        // Optional local-demo correlation: existing action messages with no
        // metadata retain their original behaviour and generate no response.
        if (bCorrelated && Socket.IsValid() && Socket->IsConnected())
        {
            TSharedRef<FJsonObject> AckData = MakeShared<FJsonObject>();
            AckData->SetStringField(TEXT("order_id"), OrderId);
            AckData->SetStringField(TEXT("action_id"), ActionId);
            AckData->SetStringField(TEXT("agv_id"), AGVId);
            AckData->SetStringField(TEXT("action"), Action);
            AckData->SetBoolField(TEXT("applied"), bApplied);
            TSharedRef<FJsonObject> Ack = MakeShared<FJsonObject>();
            Ack->SetStringField(TEXT("type"), TEXT("robot.action.result"));
            Ack->SetObjectField(TEXT("data"), AckData);
            FString AckJson;
            TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&AckJson);
            if (FJsonSerializer::Serialize(Ack, Writer))
            {
                Socket->Send(AckJson);
            }
        }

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