#pragma once

#include "../AGVGrabbableObject.h"
#include "Dom/JsonObject.h"

namespace AGVCargoSnapshot
{
enum class EUpdate : uint8 { Ignore, Hide, Clear, Restore };

// A missing live extension keeps legacy action-only streams unchanged.
// An explicit JSON null is distinct from a missing or malformed report.
inline EUpdate Read(const FJsonObject& Data, bool bLivePose, EProductType& OutProduct)
{
    if (!Data.HasField(TEXT("carrying_confirmed"))) return EUpdate::Ignore;
    bool bConfirmed = false;
    FString Mode;
    if (!bLivePose || !Data.TryGetStringField(TEXT("mode"), Mode) || Mode != TEXT("external") ||
        !Data.HasTypedField<EJson::Boolean>(TEXT("carrying_confirmed")) ||
        !Data.TryGetBoolField(TEXT("carrying_confirmed"), bConfirmed) || !bConfirmed)
    {
        return EUpdate::Hide;
    }
    if (Data.HasTypedField<EJson::Null>(TEXT("carrying"))) return EUpdate::Clear;
    FString Product;
    if (!Data.HasTypedField<EJson::String>(TEXT("carrying")) ||
        !Data.TryGetStringField(TEXT("carrying"), Product)) return EUpdate::Hide;
    if (Product.Equals(TEXT("Milk"), ESearchCase::CaseSensitive)) OutProduct = EProductType::Milk;
    else if (Product.Equals(TEXT("Tissue"), ESearchCase::CaseSensitive)) OutProduct = EProductType::Tissue;
    else if (Product.Equals(TEXT("Egg"), ESearchCase::CaseSensitive)) OutProduct = EProductType::Egg;
    else if (Product.Equals(TEXT("Juice"), ESearchCase::CaseSensitive)) OutProduct = EProductType::Juice;
    else return EUpdate::Hide;
    return EUpdate::Restore;
}
}
