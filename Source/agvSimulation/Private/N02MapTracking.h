#pragma once

#include "CoreMinimal.h"

class FJsonObject;
class UWorld;

namespace N02Tracking
{
// Chosen once at process start. The simulated action socket must stay off
// even while the read-only observation socket is down or misconfigured.
bool Enabled();

FString Present(UWorld* World, const TSharedPtr<FJsonObject>& Data, TMap<FString, double>& Deadlines);
bool Expire(UWorld* World, TMap<FString, double>& Deadlines, bool bConnected, double Now);
}
