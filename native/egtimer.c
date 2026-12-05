/* egtimer: asks Windows for a 1 ms timer for as long as FFmpeg has it loaded.

   FFmpeg never asks for a fine timer itself, so in its process a short wait can run on to Windows' next 15.6 ms tick.
   The screen grab (ddagrab) waits up to half a frame for a new picture; on a screen that shows a new picture only every
   few milliseconds (240 Hz) that wait often ran out, and ran on to the tick, so a grab came a frame late and the frame
   before was recorded twice (measured: about 2 such frames every 9 seconds; with this loaded, none).

   Windows 11 stops honouring the request a few seconds after start in a process it counts as unseen, and FFmpeg,
   started without a window, is one: the waits ran on to the tick again (grabs arrived in bursts every 15.6 ms; asked
   for 240 a second, 175 came, and about 3 frames in 10 s were repeats). So it also tells Windows to honour this
   process's timer requests always (its power throttling setting for timers, this process only; 240 came, no repeats).

   It is loaded through FFmpeg's frei0r plugin interface: a source of size 16x16 that makes nothing, its frames thrown
   away. Both settings affect only the process that makes them, and this is the one way into FFmpeg's.

   Built with:  python -m ziglang cc -target x86_64-windows-gnu -O2 -s -shared -o bin\egtimer.dll native\egtimer.c -lwinmm */
#define WIN32_LEAN_AND_MEAN
#include <stdint.h>
#include <stdlib.h>
#include <windows.h>
#include <mmsystem.h>

/* the frei0r 1.2 interface, as far as it is used */
typedef struct {
    const char *name;
    const char *author;
    int plugin_type;                /* 1: a source */
    int color_model;                /* 0: BGRA8888 */
    int frei0r_version;
    int major_version;
    int minor_version;
    int num_params;
    const char *explanation;
} f0r_plugin_info_t;

typedef struct {
    const char *name;
    int type;
    const char *explanation;
} f0r_param_info_t;

/* SetProcessInformation(ProcessPowerThrottling), looked up so the DLL still loads where it doesn't exist */
typedef struct {
    ULONG Version;
    ULONG ControlMask;
    ULONG StateMask;
} power_throttling_t;
#define POWER_THROTTLING_INFO 4                 /* ProcessPowerThrottling */
#define POWER_THROTTLING_IGNORE_TIMER_RESOLUTION 0x4
typedef BOOL (WINAPI *set_process_information_t)(HANDLE, int, void *, DWORD);

__declspec(dllexport) int f0r_init(void)
{
    /* the flag in ControlMask and not in StateMask: timer requests are never ignored (fails harmlessly before Windows 11) */
    power_throttling_t state = {1, POWER_THROTTLING_IGNORE_TIMER_RESOLUTION, 0};
    set_process_information_t set = (set_process_information_t)(void *)GetProcAddress(GetModuleHandleW(L"kernel32.dll"),
                                                                                     "SetProcessInformation");
    if (set)
        set(GetCurrentProcess(), POWER_THROTTLING_INFO, &state, sizeof state);
    timeBeginPeriod(1);
    return 1;
}

__declspec(dllexport) void f0r_deinit(void) { timeEndPeriod(1); }

__declspec(dllexport) void f0r_get_plugin_info(f0r_plugin_info_t *info)
{
    info->name = "egtimer";
    info->author = "Hindsight";
    info->plugin_type = 1;
    info->color_model = 0;
    info->frei0r_version = 1;
    info->major_version = 1;
    info->minor_version = 0;
    info->num_params = 0;
    info->explanation = "Asks Windows for a 1 ms timer while it is loaded; makes nothing";
}

__declspec(dllexport) void f0r_get_param_info(f0r_param_info_t *info, int index) { (void)info; (void)index; }

__declspec(dllexport) void *f0r_construct(unsigned int width, unsigned int height)
{
    (void)width; (void)height;
    return malloc(1);
}

__declspec(dllexport) void f0r_destruct(void *instance) { free(instance); }

__declspec(dllexport) void f0r_set_param_value(void *instance, void *param, int index)
{
    (void)instance; (void)param; (void)index;
}

__declspec(dllexport) void f0r_get_param_value(void *instance, void *param, int index)
{
    (void)instance; (void)param; (void)index;
}

__declspec(dllexport) void f0r_update(void *instance, double time, const uint32_t *in, uint32_t *out)
{
    (void)instance; (void)time; (void)in; (void)out;    /* the frames are thrown away unseen */
}
