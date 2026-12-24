// Compares windows-math.cpp with the double versions of the system. Runs anywhere: `ctest` after building.
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>

extern "C" { float expf(float); float sinf(float); float cosf(float); float erff(float); }

static double units(float got, double exact) {      // distance in units of the last digit
    const float near = std::fabs((float) exact);
    return std::fabs(got - exact) / (std::nextafter(near, INFINITY) - near);
}

int main() {
    double worst[4] = {};
    for (uint64_t bits = 0; bits < (1ull << 32); bits += 997) {
        const uint32_t b = (uint32_t) bits;
        float x;
        std::memcpy(&x, &b, sizeof x);
        if (x > -87 && x < 88.7f) worst[0] = std::fmax(worst[0], units(expf(x), std::exp((double) x)));
        if (std::fabs(x) < 1000) {
            worst[1] = std::fmax(worst[1], units(sinf(x), std::sin((double) x)));
            worst[2] = std::fmax(worst[2], units(cosf(x), std::cos((double) x)));
            worst[3] = std::fmax(worst[3], std::fabs(erff(x) - std::erf((double) x)));
        }
    }
    std::printf("expf %.2f, sinf %.2f, cosf %.2f units in the last digit; erff %.2g\n", worst[0], worst[1], worst[2], worst[3]);
    const bool edges = expf(200) == INFINITY && expf(-200) == 0 && expf(-INFINITY) == 0 && std::isnan(expf(NAN)) && cosf(0) == 1 &&
                       std::isnan(sinf(INFINITY)) && erff(INFINITY) == 1 && erff(-INFINITY) == -1 && std::isnan(erff(NAN));
    if (!edges) std::puts("wrong at the edges");
    return edges && worst[0] < 1 && worst[1] < 1 && worst[2] < 1 && worst[3] < 2e-7 ? 0 : 1;
}
