/* Windows definitions that the MinGW headers don't have yet; ggml uses them to ask for full speed in the background. */
#ifndef EXPLICA_VOZ_MINGW_EXTRAS_H
#define EXPLICA_VOZ_MINGW_EXTRAS_H

#include <windows.h>

#ifndef THREAD_POWER_THROTTLING_CURRENT_VERSION
#define THREAD_POWER_THROTTLING_CURRENT_VERSION 1
#define THREAD_POWER_THROTTLING_EXECUTION_SPEED 0x1
typedef struct {
    ULONG Version;
    ULONG ControlMask;
    ULONG StateMask;
} THREAD_POWER_THROTTLING_STATE;
#endif

#endif
