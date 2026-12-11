#include "AGVLogWidget.h"
#include "AGVLogManager.h"
#include "Kismet/GameplayStatics.h"
#include "Misc/DateTime.h"
#include "Misc/Timespan.h"

void UAGVLogWidget::NativeConstruct()
{
    Super::NativeConstruct();

    LogManager = Cast<AAGVLogManager>(
        UGameplayStatics::GetActorOfClass(
            this,
            AAGVLogManager::StaticClass()
        )
    );

    if (!IsValid(LogManager))
    {
        UE_LOG(
            LogTemp,
            Warning,
            TEXT("[AGVLogWidget] LogManager not found")
        );

        RefreshLogs();
        return;
    }

    LogManager->OnLogsUpdated.AddUniqueDynamic(
        this,
        &UAGVLogWidget::HandleLogsUpdated
    );

    RefreshLogs();

    LogManager->StartPolling();
}

void UAGVLogWidget::NativeDestruct()
{
    if (IsValid(LogManager))
    {
        LogManager->OnLogsUpdated.RemoveDynamic(
            this,
            &UAGVLogWidget::HandleLogsUpdated
        );

        LogManager->StopPolling();
    }

    Super::NativeDestruct();
}

void UAGVLogWidget::HandleLogsUpdated()
{
    RefreshLogs();
}

void UAGVLogWidget::SetAGVFilter(
    const FString& AGVId)
{
    SelectedAGV = AGVId.TrimStartAndEnd();
    if (SelectedAGV == TEXT("\uC804\uCCB4 AGV"))
    {
        SelectedAGV = TEXT("ALL");
    }

    RefreshLogs();
}

void UAGVLogWidget::SetEventFilter(
    const FString& EventType)
{
    SelectedEventType = EventType.TrimStartAndEnd();
    if (SelectedEventType == TEXT("\uC804\uCCB4 \uC774\uBCA4\uD2B8"))
    {
        SelectedEventType = TEXT("ALL");
    }
    else
    {
        const TCHAR* EventCodes[] = {
            TEXT("MOVE"), TEXT("ACTION"), TEXT("DEPARTURE"),
            TEXT("ARRIVAL"), TEXT("PICK_SUCCESS"), TEXT("PLACE_SUCCESS"),
            TEXT("PICK_FAILED"), TEXT("PLACE_FAILED")
        };
        for (const TCHAR* Code : EventCodes)
        {
            if (SelectedEventType == GetEventDisplayName(Code))
            {
                SelectedEventType = Code;
                break;
            }
        }
    }

    RefreshLogs();
}

void UAGVLogWidget::RefreshLogs()
{
    FilteredLogs.Reset();

    TotalLogCount = 0;
    PickSuccessCount = 0;
    PlaceSuccessCount = 0;
    bServerConnected = false;

    if (!IsValid(LogManager))
    {
        OnLogViewUpdated();
        return;
    }

    bServerConnected = LogManager->bServerConnected;

    TotalLogCount = LogManager->Logs.Num();

    for (const FAGVOperationLog& Log : LogManager->Logs)
    {
        // Count all operation results
        if (Log.EventType == TEXT("PICK_SUCCESS"))
        {
            PickSuccessCount++;
        }
        else if (Log.EventType == TEXT("PLACE_SUCCESS"))
        {
            PlaceSuccessCount++;
        }

        // AGV filter
        if (!SelectedAGV.IsEmpty() &&
            SelectedAGV != TEXT("ALL") &&
            Log.AGVId != SelectedAGV)
        {
            continue;
        }

        // Event filter
        if (!SelectedEventType.IsEmpty() &&
            SelectedEventType != TEXT("ALL") &&
            Log.EventType != SelectedEventType)
        {
            continue;
        }

        FilteredLogs.Add(Log);
    }

    // Display newest logs first
    FilteredLogs.Sort(
        [](const FAGVOperationLog& A,
            const FAGVOperationLog& B)
        {
            return A.Id > B.Id;
        }
    );

    OnLogViewUpdated();
}

void UAGVLogWidget::CloseLogWidget()
{
    RemoveFromParent();
}

FString UAGVLogWidget::GetEventDisplayName(
    const FString& EventType) const
{
    if (EventType == TEXT("MOVE"))
    {
        return TEXT("\uC774\uB3D9");
    }

    if (EventType == TEXT("ACTION"))
    {
        return TEXT("\uD589\uB3D9");
    }

    if (EventType == TEXT("DEPARTURE"))
    {
        return TEXT("\uCD9C\uBC1C");
    }

    if (EventType == TEXT("ARRIVAL"))
    {
        return TEXT("\uB3C4\uCC29");
    }

    if (EventType == TEXT("PICK_SUCCESS"))
    {
        return TEXT("\uC9D1\uAE30 \uC131\uACF5");
    }

    if (EventType == TEXT("PLACE_SUCCESS"))
    {
        return TEXT("\uC801\uC7AC \uC131\uACF5");
    }

    if (EventType == TEXT("PICK_FAILED"))
    {
        return TEXT("\uC9D1\uAE30 \uC2E4\uD328");
    }

    if (EventType == TEXT("PLACE_FAILED"))
    {
        return TEXT("\uC801\uC7AC \uC2E4\uD328");
    }

    return EventType;
}
FString UAGVLogWidget::FormatLogTimestamp(
    const FString& Timestamp) const
{
    // Python timestamps may contain six fractional digits.
    // Remove the fractional part while preserving the timezone.
    FString IsoTime = Timestamp;
    int32 DotIndex;
    if (IsoTime.FindChar(TEXT('.'), DotIndex))
    {
        int32 EndIndex = DotIndex + 1;
        while (EndIndex < IsoTime.Len() &&
               FChar::IsDigit(IsoTime[EndIndex]))
        {
            ++EndIndex;
        }
        IsoTime.RemoveAt(DotIndex, EndIndex - DotIndex);
    }

    FDateTime ParsedTime;
    if (!FDateTime::ParseIso8601(*IsoTime, ParsedTime))
    {
        return Timestamp;
    }

    const FDateTime KoreanTime = ParsedTime + FTimespan::FromHours(9);
    return KoreanTime.ToString(TEXT("%Y-%m-%d %H:%M:%S"));
}
