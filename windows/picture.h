// The parts of the decoder that need no Windows header, so a test can run them on any system.
#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <vector>

// BGR rows as the picture is meant to be seen, on white. `bytes` is 3 for BGR and 4 for premultiplied BGRA.
// The orientation counts from 1 to 8 as in EXIF and System.Photo.Orientation.
inline std::vector<uint8_t> upright(const std::vector<uint8_t>& pixels, uint32_t width, uint32_t height,
                                    uint32_t bytes, uint32_t orientation) {
    if (orientation > 8) orientation = 1;
    const bool turned = orientation > 4;
    const bool fromRight = orientation == 2 || orientation == 3 || orientation == 7 || orientation == 8;
    const bool fromBottom = orientation == 3 || orientation == 4 || orientation == 6 || orientation == 7;
    std::vector<uint8_t> result(size_t(width) * height * 3);
    uint8_t* to = result.data();
    for (uint32_t y = 0; y < (turned ? width : height); ++y) {
        for (uint32_t x = 0; x < (turned ? height : width); ++x) {
            uint32_t column = turned ? y : x, row = turned ? x : y;
            if (fromRight) column = width - 1 - column;
            if (fromBottom) row = height - 1 - row;
            const uint8_t* from = pixels.data() + (size_t(row) * width + column) * bytes;
            const unsigned white = bytes == 4 ? 255u - from[3] : 0u;
            for (int channel = 0; channel < 3; ++channel) {
                *to++ = uint8_t((std::min)(255u, from[channel] + white));
            }
        }
    }
    return result;
}

// A seek lands on the key frame before the wanted moment, so read on to it. Out of time, the last picture counts.
// Only the first moment needs to wait for a picture when the budget has already expired.
template <class Sample, class Read, class Expired>
Sample read_on(int64_t wanted, Read read, Expired expired, bool needPicture = true) {
    Sample nearest{};
    for (bool ended = false; !ended && !((nearest || !needPicture) && expired());) {
        Sample sample{};
        int64_t time = 0;
        ended = read(sample, time);
        if (!sample) continue;
        nearest = sample;
        if (time >= wanted) break;
    }
    return nearest;
}
