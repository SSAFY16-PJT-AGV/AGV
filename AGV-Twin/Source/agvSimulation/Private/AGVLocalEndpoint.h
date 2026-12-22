#pragma once

#include "CoreMinimal.h"
#include "HAL/PlatformMisc.h"

namespace AGVLocal
{
#if PLATFORM_WINDOWS
// Synchronous, read-only request. Call only from a worker thread.
FString ReadControlStatus();
#endif

struct FEndpoint
{
    const TCHAR* Host = nullptr;
    int32 Port = 0;
};

inline bool ParseTwinURL(const FString& URL, FEndpoint* Out = nullptr)
{
    const FString IPv4Prefix = TEXT("ws://127.0.0.1:");
    const FString IPv6Prefix = TEXT("ws://[::1]:");
    const FString Suffix = TEXT("/ws/digital-twin");
    const FString* Prefix = URL.StartsWith(IPv4Prefix, ESearchCase::CaseSensitive) ? &IPv4Prefix :
        URL.StartsWith(IPv6Prefix, ESearchCase::CaseSensitive) ? &IPv6Prefix : nullptr;
    if (!Prefix || !URL.EndsWith(Suffix, ESearchCase::CaseSensitive))
    {
        return false;
    }

    const int32 PortLength = URL.Len() - Prefix->Len() - Suffix.Len();
    if (PortLength < 1 || PortLength > 5)
    {
        return false;
    }
    const FString PortText = URL.Mid(Prefix->Len(), PortLength);
    for (const TCHAR Ch : PortText)
    {
        if (Ch < '0' || Ch > '9')
        {
            return false;
        }
    }
    const int32 Port = FCString::Atoi(*PortText);
    if (Port < 1 || Port > 65535)
    {
        return false;
    }
    if (Out)
    {
        Out->Host = Prefix == &IPv4Prefix ? TEXT("127.0.0.1") : TEXT("[::1]");
        Out->Port = Port;
    }
    return true;
}

inline bool IsLiveInventory()
{
    return FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_LIVE_INVENTORY")) == TEXT("1")
        && ParseTwinURL(FPlatformMisc::GetEnvironmentVariable(TEXT("AGV_TWIN_URL")));
}

inline bool IsValidObservationToken(const FString& Token)
{
    if (Token.Len() < 32 || Token.Len() > 512)
    {
        return false;
    }
    for (const TCHAR Ch : Token)
    {
        if (Ch < 33 || Ch > 126)
        {
            return false;
        }
    }
    return true;
}
}
