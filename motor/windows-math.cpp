// expf, sinf, cosf and erff for the Windows program.
//
// The ones MinGW links in go through the processor's old x87 unit and take around 45 ns each. The decoder calls them
// about a million times per second of audio on one thread, and erff another seven million on all of them: a third of the
// time a person waited. These take 3 or 4 ns.
//
// They compute in double, so expf, sinf and cosf are off by less than one unit in the last digit. erff is formula 7.1.26
// of Abramowitz and Stegun, error below 1.5e-7, the same one the engine itself uses on Macs.
#include <cmath>
#include <cstdint>
#include <cstring>

namespace {
inline double power_of_two(int64_t n) {
    const int64_t bits = (n + 1023) << 52;
    double value;
    std::memcpy(&value, &bits, sizeof value);
    return value;
}

inline double nearest_whole(double x) { return (x + 6755399441055744.0) - 6755399441055744.0; }     // for |x| < 2^51

inline double exponential(double x) {   // for -700 < x < 700
    const double n = nearest_whole(x * 1.44269504088896340736);
    const double r = x - n * 0.69314718055994530942;
    const double p = 1 + r * (1 + r * (1.0 / 2 + r * (1.0 / 6 + r * (1.0 / 24 + r * (1.0 / 120 + r * (1.0 / 720 + r / 5040))))));
    return p * power_of_two((int64_t) n);
}

inline float wave(float x, int quarter) {      // quarter 0: sine, 1: cosine
    if (!(std::fabs(x) < 1e6f)) return (float) (quarter ? std::cos((double) x) : std::sin((double) x));     // infinity and NaN too
    const double n = nearest_whole(x * 0.63661977236758134308);
    const double r = (x - n * 1.57079632673412561417) - n * 6.07710050650619224932e-11, s = r * r;          // pi/2 in two parts
    const int q = (int) (int64_t) n + quarter;
    const double v = q & 1 ? 1 + s * (-1.0 / 2 + s * (1.0 / 24 + s * (-1.0 / 720 + s * (1.0 / 40320 - s / 3628800))))
                           : r + r * s * (-1.0 / 6 + s * (1.0 / 120 + s * (-1.0 / 5040 + s / 362880)));
    return (float) (q & 2 ? -v : v);
}
} // namespace

extern "C" {
float expf(float x) {
    if (x != x) return x;
    if (x > 88.8f) return INFINITY;
    return x < -104.0f ? 0.0f : (float) exponential(x);
}

float sinf(float x) { return wave(x, 0); }
float cosf(float x) { return wave(x, 1); }

float erff(float x) {
    if (x != x) return x;
    const double a = std::fabs((double) x);
    if (a > 6) return x < 0 ? -1.0f : 1.0f;
    const double t = 1 / (1 + 0.3275911 * a);
    const double p = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))));
    const double v = 1 - p * exponential(-a * a);
    return (float) (x < 0 ? -v : v);
}
}
