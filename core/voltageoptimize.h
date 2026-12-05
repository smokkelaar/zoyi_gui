#pragma once

#include <algorithm>
#include <cmath>

namespace voltage {
struct Fit {
    bool valid = false;
    double scale = 0.0;  // Probe-adjusted volts/div sent over SCPI.
    double offset = 0.0;
};

// Smallest real OpenOSC frontend range whose eight screen divisions contain
// the requested voltage interval. Offset is a hardware display pixel (1/20 div),
// limited to +/-4 divisions; negative offset moves the input range upwards.
inline Fit fit(double minimum, double maximum, double probe)
{
    if (!std::isfinite(minimum) || !std::isfinite(maximum) || !std::isfinite(probe)
        || maximum <= minimum || probe <= 0.0)
        return {};
    constexpr int millivolts[] = {20, 40, 50, 100, 200, 500, 1000, 2000, 2500, 5000, 10000};
    const double center = minimum / 2.0 + maximum / 2.0;
    for (int mv : millivolts) {
        const double scale = mv / 1000.0 * probe;
        if (!std::isfinite(scale) || scale <= 0.0)
            continue;
        const double step = scale / 20.0;
        const double lower = std::max(-4.0 * scale, -4.0 * scale - minimum);
        const double upper = std::min(4.0 * scale, 4.0 * scale - maximum);
        const int lowPixel = int(std::ceil(std::max(-80.0, std::min(81.0, lower / step)) - 1e-8));
        const int highPixel = int(std::floor(std::max(-81.0, std::min(80.0, upper / step)) + 1e-8));
        if (lower > upper + step * 1e-8 || lowPixel > highPixel)
            continue;
        const double wanted = std::max(double(lowPixel), std::min(double(highPixel), -center / step));
        const int pixel = int(std::round(wanted));
        return {true, scale, pixel * step};
    }
    return {};
}
} // namespace voltage
