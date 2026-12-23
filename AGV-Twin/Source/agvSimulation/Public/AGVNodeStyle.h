#pragma once

#include "CoreMinimal.h"

// The printed floor map uses sRGB swatches. Keep the 3D view and the risk
// overlay on the same palette, independent of lighting or path type.
namespace AGVNodeStyle
{
    inline bool FindColor(const FString& NodeId, FLinearColor& OutColor)
    {
        if (NodeId.Len() != 3 || NodeId[0] != 'N' || NodeId[1] != '0'
            || NodeId[2] < '1' || NodeId[2] > '8')
        {
            return false;
        }

        static const FColor Colors[] = {
            FColor(245, 158,  11), // N01 orange
            FColor( 59, 130, 246), // N02 blue
            FColor(239,  68,  68), // N03 red
            FColor(168,  85, 247), // N04 purple
            FColor( 34, 197,  94), // N05 green
            FColor(234, 179,   8), // N06 yellow
            FColor(236,  72, 153), // N07 pink
            FColor( 56, 189, 248)  // N08 sky blue
        };
        OutColor = FLinearColor::FromSRGBColor(Colors[NodeId[2] - '1']);
        return true;
    }
}
