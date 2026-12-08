/* EG Recorder's sound: microphones and what the PC plays, captured through WASAPI, measured and analysed, and played back.

   Capture keeps the device's own samples byte for byte: in shared mode the format Windows mixes in (32-bit float at the
   device's rate), in exclusive mode the converter's own (16, 24 or 32-bit integers). Raw mode asks Windows to leave out its
   effects (noise suppression, Voice Clarity, automatic gain, echo cancelling) where the driver allows it. Loopback captures
   what an output device plays; when nothing plays Windows sends nothing, so silence is put in its place to keep the clock.

   Threads: the caller's (Python), and one per capture that opens the device, takes its packets, writes them into a ring and
   feeds the meter (egmeter.h, the same meter as Lyrelight's). The caller reads the ring when it likes; nothing waits on it.

   Built with:  python -m ziglang cc -target x86_64-windows-gnu -O2 -s -shared -o bin\egcapture.dll native\egcapture.c -lole32 */
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <objbase.h>
#include <initguid.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <audiopolicy.h>
#include <propsys.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define API __declspec(dllexport)
#define PI 3.14159265358979323846

typedef struct Biquad { double b0, b1, b2, a1, a2; } Biquad;
#include "egmeter.h"

static void fft(double *re, double *im, int n) {
    for (int i = 1, j = 0; i < n; i++) {
        int bit = n >> 1;
        for (; j & bit; bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) { double t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
    }
    for (int len = 2; len <= n; len <<= 1) {
        double a = -2 * PI / len, wr = cos(a), wi = sin(a);
        for (int i = 0; i < n; i += len) {
            double cr = 1, ci = 0;
            for (int k = 0; k < len / 2; k++) {
                int p = i + k, q = p + len / 2;
                double xr = re[q] * cr - im[q] * ci, xi = re[q] * ci + im[q] * cr;
                re[q] = re[p] - xr; im[q] = im[p] - xi;
                re[p] += xr; im[p] += xi;
                double t = cr * wr - ci * wi;
                ci = cr * wi + ci * wr;
                cr = t;
            }
        }
    }
}
#include "egana.h"

DEFINE_GUID(EG_CLSID_Enum, 0xBCDE0395, 0xE52F, 0x467C, 0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E);
DEFINE_GUID(EG_IID_Enum, 0xA95664D2, 0x9614, 0x4F35, 0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6);
DEFINE_GUID(EG_IID_Client, 0x1CB9AD4C, 0xDBFA, 0x4C32, 0xB1, 0x78, 0xC2, 0xF5, 0x68, 0xA7, 0x03, 0xB2);
DEFINE_GUID(EG_IID_Client2, 0x726778CD, 0xF60A, 0x4EDA, 0x82, 0xDE, 0xE4, 0x76, 0x10, 0xCD, 0x78, 0xAA);
DEFINE_GUID(EG_IID_Capture, 0xC8ADBD64, 0xE71E, 0x48A0, 0xA4, 0xDE, 0x18, 0x5C, 0x39, 0x5C, 0xD3, 0x17);
DEFINE_GUID(EG_IID_Render, 0xF294ACFC, 0x3146, 0x4483, 0xA7, 0xBF, 0xAD, 0xDC, 0xA7, 0xC2, 0x60, 0xE2);
DEFINE_GUID(EG_IID_SessionMgr2, 0x77AA99A0, 0x1BD6, 0x484F, 0x8B, 0xC7, 0x2C, 0x65, 0x4C, 0x9A, 0x9B, 0x6F);
DEFINE_GUID(EG_IID_SessionCtl2, 0xBFB7FF88, 0x7239, 0x4FC9, 0x8F, 0xA2, 0x07, 0xC9, 0x50, 0xBE, 0x9C, 0x6D);
DEFINE_GUID(EG_FLOAT,0x00000003, 0x0000, 0x0010, 0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71);
DEFINE_GUID(EG_PCM, 0x00000001, 0x0000, 0x0010, 0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71);
static const PROPERTYKEY EG_NAME = {{0xA45C254E, 0xDF1C, 0x4EFD, {0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0}}, 14};
static const PROPERTYKEY EG_ADAPTER = {{0x026E516E, 0xB814, 0x414B, {0x83, 0xCD, 0x85, 0x6D, 0x6F, 0xEF, 0x48, 0x22}}, 2};
static const PROPERTYKEY EG_DEVFORMAT = {{0xF19F064D, 0x082C, 0x4E27, {0xBC, 0x73, 0x68, 0x82, 0xA1, 0xBB, 0x8E, 0x4C}}, 0};
static const PROPERTYKEY EG_FORMFACTOR = {{0x1DA5D803, 0xD492, 0x4EDD, {0x8C, 0x23, 0xE0, 0xC0, 0xFF, 0xEE, 0x7F, 0x0E}}, 0};
static const PROPERTYKEY EG_RAWOK = {{0x8943B373, 0x388C, 0x4395, {0xB5, 0x57, 0xBC, 0x6D, 0xBA, 0xFF, 0xAF, 0xDB}}, 2};

#define FLAGS_LOOPBACK 0x00020000
#define FLAGS_EVENT 0x00040000
#define FLAGS_AUTOCONVERT 0x80000000
#define FLAGS_SRC_QUALITY 0x08000000
#define STREAMOPTIONS_RAW 1

/* IAudioClient2::SetClientProperties, called through the table so it doesn't depend on the headers' version */
typedef struct ClientProps { UINT32 cbSize; BOOL bIsOffload; int eCategory; int Options; } ClientProps;
typedef HRESULT(STDMETHODCALLTYPE *SetPropsFn)(void *, const ClientProps *);
typedef HANDLE(WINAPI *AvSet)(LPCWSTR, LPDWORD);
typedef BOOL(WINAPI *AvRevert)(HANDLE);

static double qpc_seconds(void) {
    static LARGE_INTEGER f;
    LARGE_INTEGER c;
    if (!f.QuadPart) QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
}

static HANDLE mm_task(void) {
    static AvSet set;
    static int tried;
    if (!tried) {
        tried = 1;
        HMODULE av = LoadLibraryW(L"avrt.dll");
        if (av) set = (AvSet)(void *)GetProcAddress(av, "AvSetMmThreadCharacteristicsW");
    }
    DWORD idx = 0;
    return set ? set(L"Pro Audio", &idx) : NULL;
}

static void mm_untask(HANDLE h) {
    static AvRevert rev;
    static int tried;
    if (!tried) {
        tried = 1;
        HMODULE av = LoadLibraryW(L"avrt.dll");
        if (av) rev = (AvRevert)(void *)GetProcAddress(av, "AvRevertMmThreadCharacteristics");
    }
    if (h && rev) rev(h);
}

/* ------------------------------------------------------------------ devices */

static void prop_string(IPropertyStore *ps, const PROPERTYKEY *key, wchar_t *out, int cap) {
    PROPVARIANT v;
    PropVariantInit(&v);
    out[0] = 0;
    if (SUCCEEDED(IPropertyStore_GetValue(ps, key, &v)) && v.vt == VT_LPWSTR && v.pwszVal) {
        wcsncpy(out, v.pwszVal, cap - 1);
        out[cap - 1] = 0;
    }
    PropVariantClear(&v);
}

static int prop_uint(IPropertyStore *ps, const PROPERTYKEY *key, int dflt) {
    PROPVARIANT v;
    PropVariantInit(&v);
    int r = dflt;
    if (SUCCEEDED(IPropertyStore_GetValue(ps, key, &v))) {
        if (v.vt == VT_UI4) r = (int)v.ulVal;
        else if (v.vt == VT_BOOL) r = v.boolVal ? 1 : 0;
        else if (v.vt == VT_I4) r = (int)v.lVal;
    }
    PropVariantClear(&v);
    return r;
}

/* the format chosen in the Sound control panel ("Default format"): what the converter works in */
static int device_format(IPropertyStore *ps, WAVEFORMATEXTENSIBLE *w) {
    PROPVARIANT v;
    PropVariantInit(&v);
    int ok = 0;
    memset(w, 0, sizeof *w);
    if (SUCCEEDED(IPropertyStore_GetValue(ps, &EG_DEVFORMAT, &v)) && v.vt == VT_BLOB && v.blob.cbSize >= sizeof(WAVEFORMATEX)) {
        size_t n = v.blob.cbSize < sizeof *w ? v.blob.cbSize : sizeof *w;
        memcpy(w, v.blob.pBlobData, n);
        ok = 1;
    }
    PropVariantClear(&v);
    return ok;
}

static int is_float_format(const WAVEFORMATEX *f) {
    if (f->wFormatTag == WAVE_FORMAT_IEEE_FLOAT) return 1;
    if (f->wFormatTag == WAVE_FORMAT_EXTENSIBLE && f->cbSize >= 22)
        return IsEqualGUID(&((const WAVEFORMATEXTENSIBLE *)f)->SubFormat, &EG_FLOAT);
    return 0;
}

static int valid_bits(const WAVEFORMATEX *f) {
    if (f->wFormatTag == WAVE_FORMAT_EXTENSIBLE && f->cbSize >= 22) {
        int v = ((const WAVEFORMATEXTENSIBLE *)f)->Samples.wValidBitsPerSample;
        if (v > 0) return v;
    }
    return f->wBitsPerSample;
}

static int com_in(void) {
    HRESULT hr = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    return hr == S_OK || hr == S_FALSE;
}

/* One line per device, fields separated by tabs:
   id, name, adapter, default (console), default (communications), mix rate, mix channels,
   device rate, device channels, device bits, device valid bits, device float, raw supported, form factor, state.
   flow: 0 = inputs (microphones), 1 = outputs (for loopback). Returns the characters written, or -needed. */
API int egc_devices(int flow, wchar_t *out, int cap) {
    int uninit = com_in();
    IMMDeviceEnumerator *en = NULL;
    IMMDeviceCollection *col = NULL;
    int len = 0;
    wchar_t def_console[300] = L"", def_comm[300] = L"";
    if (out && cap > 0) out[0] = 0;
    if (FAILED(CoCreateInstance(&EG_CLSID_Enum, NULL, CLSCTX_ALL, &EG_IID_Enum, (void **)&en))) goto done;
    EDataFlow df = flow ? eRender : eCapture;
    for (int role = 0; role < 2; role++) {
        IMMDevice *d = NULL;
        if (SUCCEEDED(IMMDeviceEnumerator_GetDefaultAudioEndpoint(en, df, role ? eCommunications : eConsole, &d))) {
            wchar_t *id = NULL;
            if (SUCCEEDED(IMMDevice_GetId(d, &id))) { wcsncpy(role ? def_comm : def_console, id, 299); CoTaskMemFree(id); }
            IMMDevice_Release(d);
        }
    }
    if (FAILED(IMMDeviceEnumerator_EnumAudioEndpoints(en, df, DEVICE_STATE_ACTIVE, &col))) goto done;
    UINT count = 0;
    IMMDeviceCollection_GetCount(col, &count);
    for (UINT i = 0; i < count; i++) {
        IMMDevice *d = NULL;
        if (FAILED(IMMDeviceCollection_Item(col, i, &d))) continue;
        wchar_t *id = NULL, name[256] = L"", adapter[256] = L"";
        IPropertyStore *ps = NULL;
        WAVEFORMATEXTENSIBLE dev;
        int have_dev = 0, raw = 0, ff = 10, mix_rate = 0, mix_ch = 0;
        IMMDevice_GetId(d, &id);
        if (SUCCEEDED(IMMDevice_OpenPropertyStore(d, STGM_READ, &ps))) {
            prop_string(ps, &EG_NAME, name, 256);
            prop_string(ps, &EG_ADAPTER, adapter, 256);
            have_dev = device_format(ps, &dev);
            raw = prop_uint(ps, &EG_RAWOK, 0);
            ff = prop_uint(ps, &EG_FORMFACTOR, 10);
            IPropertyStore_Release(ps);
        }
        IAudioClient *c = NULL;
        if (SUCCEEDED(IMMDevice_Activate(d, &EG_IID_Client, CLSCTX_ALL, NULL, (void **)&c))) {
            WAVEFORMATEX *mix = NULL;
            if (SUCCEEDED(IAudioClient_GetMixFormat(c, &mix)) && mix) {
                mix_rate = mix->nSamplesPerSec;
                mix_ch = mix->nChannels;
                CoTaskMemFree(mix);
            }
            IAudioClient_Release(c);
        }
        for (wchar_t *p = name; *p; p++) if (*p == L'\t' || *p == L'\n') *p = L' ';
        for (wchar_t *p = adapter; *p; p++) if (*p == L'\t' || *p == L'\n') *p = L' ';
        wchar_t line[1400];
        int k = swprintf(line, 1400, L"%ls\t%ls\t%ls\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t1\n", id ? id : L"", name, adapter,
                         id && !wcscmp(id, def_console), id && !wcscmp(id, def_comm), mix_rate, mix_ch,
                         have_dev ? (int)dev.Format.nSamplesPerSec : mix_rate, have_dev ? dev.Format.nChannels : mix_ch,
                         have_dev ? dev.Format.wBitsPerSample : 32, have_dev ? valid_bits(&dev.Format) : 32,
                         have_dev ? is_float_format(&dev.Format) : 1, raw, ff);
        if (id) CoTaskMemFree(id);
        IMMDevice_Release(d);
        if (k <= 0) continue;
        if (out && len + k < cap) { wcscpy(out + len, line); }
        len += k;
    }
done:
    if (col) IMMDeviceCollection_Release(col);
    if (en) IMMDeviceEnumerator_Release(en);
    if (uninit) CoUninitialize();
    return (out && len < cap) ? len : -(len + 1);
}

/* ------------------------------------------------------------------ capture */

#define HIST 65536             /* frames kept for the spectrum, as left and right floats */

typedef struct Cap {
    wchar_t id[300];
    int loopback, mode_want;
    DWORD pid;                 /* one program's sound (and its children's) instead of a device; exclude: all but it */
    int exclude;
    int app_rate, app_ch;      /* the format a program's sound is asked for (0: 48 kHz stereo) */
    /* the format, as the caller sees it */
    int rate, ch, bits, valid, flt, align, mode, raw_ok;
    HANDLE thread, ready, stop;
    HRESULT open_hr;
    wchar_t err[300];
    /* the ring of bytes as they came */
    unsigned char *ring;
    LONG64 ring_cap, wr, rd;   /* bytes written and read since the start */
    SRWLOCK lock;
    LONG64 frames;             /* frames captured, silence included */
    LONG64 pkt_frame;          /* the newest packet: its first frame, and when it was recorded (QPC seconds) */
    double pkt_time, start_time, first_time;
    LONG64 glitches, overrun, silence, packets;
    volatile LONG lost, running;
    /* meter and spectrum */
    SRWLOCK mlock;
    Meter meter;
    float *hist;
    int hist_w;
    LONG64 hist_n;
    double *conv;
    int conv_n;
} Cap;

static void to_stereo(const unsigned char *src, int n, int ch, int bits, int flt, double *dst) {
    int bps = bits / 8, align = bps * ch;
    for (int i = 0; i < n; i++) {
        const unsigned char *f = src + (size_t)i * align;
        double v[2];
        for (int c = 0; c < 2; c++) {
            const unsigned char *s = f + (size_t)(c < ch ? c : 0) * bps;
            double x;
            if (flt) { float y; memcpy(&y, s, 4); x = y; }
            else if (bits == 16) { short y; memcpy(&y, s, 2); x = y / 32768.0; }
            else if (bits == 24) { int y = (int)((unsigned)s[0] << 8 | (unsigned)s[1] << 16 | (unsigned)s[2] << 24); x = (y >> 8) / 8388608.0; }
            else { int y; memcpy(&y, s, 4); x = y / 2147483648.0; }
            v[c] = x;
        }
        dst[i * 2] = v[0];
        dst[i * 2 + 1] = v[1];
    }
}

static void ring_put(Cap *c, const unsigned char *data, LONG64 bytes, int zero) {
    AcquireSRWLockExclusive(&c->lock);
    LONG64 used = c->wr - c->rd;
    if (used + bytes > c->ring_cap) {      /* nobody read in time: the oldest go */
        LONG64 drop = used + bytes - c->ring_cap;
        drop += (c->align - drop % c->align) % c->align;
        c->rd += drop;
        c->overrun += drop / c->align;
    }
    for (LONG64 done = 0; done < bytes;) {
        LONG64 at = c->wr % c->ring_cap, n = bytes - done;
        if (n > c->ring_cap - at) n = c->ring_cap - at;
        if (zero) memset(c->ring + at, 0, (size_t)n);
        else memcpy(c->ring + at, data + done, (size_t)n);
        c->wr += n;
        done += n;
    }
    ReleaseSRWLockExclusive(&c->lock);
}

static void feed(Cap *c, const unsigned char *data, int n, int zero) {
    if (n <= 0) return;
    if (c->conv_n < n) {
        free(c->conv);
        c->conv = malloc(sizeof(double) * 2 * (size_t)n);
        c->conv_n = c->conv ? n : 0;
        if (!c->conv) return;
    }
    if (zero) memset(c->conv, 0, sizeof(double) * 2 * (size_t)n);
    else to_stereo(data, n, c->ch, c->bits, c->flt, c->conv);
    AcquireSRWLockExclusive(&c->mlock);
    meter_run(&c->meter, c->conv, n, c->rate);
    for (int i = 0; i < n; i++) {
        c->hist[c->hist_w * 2] = (float)c->conv[i * 2];
        c->hist[c->hist_w * 2 + 1] = (float)c->conv[i * 2 + 1];
        c->hist_w = (c->hist_w + 1) % HIST;
    }
    c->hist_n += n;
    ReleaseSRWLockExclusive(&c->mlock);
}

static void put_silence(Cap *c, LONG64 frames) {
    static const unsigned char none[1] = {0};
    while (frames > 0) {
        int n = frames > 4800 ? 4800 : (int)frames;
        ring_put(c, none, (LONG64)n * c->align, 1);
        feed(c, none, n, 1);
        AcquireSRWLockExclusive(&c->lock);
        c->frames += n;
        c->silence += n;
        ReleaseSRWLockExclusive(&c->lock);
        frames -= n;
    }
}

static void wfx(WAVEFORMATEXTENSIBLE *w, int rate, int ch, int bits, int valid, int flt) {
    memset(w, 0, sizeof *w);
    w->Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE;
    w->Format.nChannels = (WORD)ch;
    w->Format.nSamplesPerSec = rate;
    w->Format.wBitsPerSample = (WORD)bits;
    w->Format.nBlockAlign = (WORD)(bits / 8 * ch);
    w->Format.nAvgBytesPerSec = rate * w->Format.nBlockAlign;
    w->Format.cbSize = 22;
    w->Samples.wValidBitsPerSample = (WORD)valid;
    w->dwChannelMask = ch == 1 ? 4 : ch == 2 ? 3 : ch == 4 ? 0x33 : ch == 6 ? 0x3F : ch == 8 ? 0x63F : 0;
    w->SubFormat = flt ? EG_FLOAT : EG_PCM;
}

static const int XFORMATS[][3] = {{32, 24, 0}, {24, 24, 0}, {32, 32, 0}, {16, 16, 0}, {32, 32, 1}};

/* exclusive mode: the device's own format if it takes it, else the best it takes at its own rate */
static HRESULT exclusive_format(IAudioClient *c, IPropertyStore *ps, WAVEFORMATEXTENSIBLE *w) {
    WAVEFORMATEXTENSIBLE dev;
    int rate = 48000, ch = 2;
    HRESULT first = AUDCLNT_E_UNSUPPORTED_FORMAT, hr;
    if (ps && device_format(ps, &dev)) {
        rate = dev.Format.nSamplesPerSec;
        ch = dev.Format.nChannels;
        first = IAudioClient_IsFormatSupported(c, AUDCLNT_SHAREMODE_EXCLUSIVE, (WAVEFORMATEX *)&dev, NULL);
        if (first == S_OK) { *w = dev; return S_OK; }
        /* the same, said the long way */
        wfx(w, rate, ch, dev.Format.wBitsPerSample, valid_bits(&dev.Format), is_float_format(&dev.Format));
        if (IAudioClient_IsFormatSupported(c, AUDCLNT_SHAREMODE_EXCLUSIVE, (WAVEFORMATEX *)w, NULL) == S_OK) return S_OK;
    }
    int chans[3] = {ch, 2, 1};
    for (int k = 0; k < 3; k++)
        for (int i = 0; i < 5; i++) {
            wfx(w, rate, chans[k], XFORMATS[i][0], XFORMATS[i][1], XFORMATS[i][2]);
            hr = IAudioClient_IsFormatSupported(c, AUDCLNT_SHAREMODE_EXCLUSIVE, (WAVEFORMATEX *)w, NULL);
            if (hr == S_OK) return S_OK;
            if (first == AUDCLNT_E_UNSUPPORTED_FORMAT && hr != AUDCLNT_E_UNSUPPORTED_FORMAT && FAILED(hr)) first = hr;
        }
    return FAILED(first) ? first : AUDCLNT_E_UNSUPPORTED_FORMAT;
}

static const wchar_t *exclusive_error(HRESULT hr) {
    if (hr == AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED) return L"Exclusive use is turned off for this device in Windows' sound settings";
    if (hr == AUDCLNT_E_DEVICE_IN_USE) return L"Another program is using the device";
    return L"The device doesn't take any format in exclusive mode";
}

static void say(Cap *c, const wchar_t *what, HRESULT hr) {
    swprintf(c->err, 300, L"%ls (0x%08lX)", what, (unsigned long)hr);
}

static IMMDevice *find(IMMDeviceEnumerator *en, const wchar_t *id, EDataFlow df) {
    IMMDevice *d = NULL;
    if (id && id[0]) {
        if (SUCCEEDED(IMMDeviceEnumerator_GetDevice(en, id, &d))) return d;
        return NULL;
    }
    if (SUCCEEDED(IMMDeviceEnumerator_GetDefaultAudioEndpoint(en, df, eConsole, &d))) return d;
    return NULL;
}

/* ------------------------------------------------------------------ one program's sound (process loopback)

   Windows 10 2004 and newer mix a program and the programs it started (Discord's, Chrome's sound helpers) into a stream
   of their own: ActivateAudioInterfaceAsync on the virtual device "VAD\Process_Loopback". The answer comes on another
   thread, through a small COM object of ours. The format is ours to choose: 48 kHz stereo float. */

typedef struct ActOp ActOp;
typedef struct ActOpVtbl {
    HRESULT(STDMETHODCALLTYPE *QueryInterface)(ActOp *, REFIID, void **);
    ULONG(STDMETHODCALLTYPE *AddRef)(ActOp *);
    ULONG(STDMETHODCALLTYPE *Release)(ActOp *);
    HRESULT(STDMETHODCALLTYPE *GetActivateResult)(ActOp *, HRESULT *, IUnknown **);
} ActOpVtbl;
struct ActOp { const ActOpVtbl *v; };

typedef struct ActHandler ActHandler;
typedef struct ActHandlerVtbl {
    HRESULT(STDMETHODCALLTYPE *QueryInterface)(ActHandler *, REFIID, void **);
    ULONG(STDMETHODCALLTYPE *AddRef)(ActHandler *);
    ULONG(STDMETHODCALLTYPE *Release)(ActHandler *);
    HRESULT(STDMETHODCALLTYPE *ActivateCompleted)(ActHandler *, ActOp *);
} ActHandlerVtbl;
struct ActHandler { const ActHandlerVtbl *v; volatile LONG refs; HANDLE done; HRESULT hr; IAudioClient *client; };

DEFINE_GUID(EG_IID_Unknown, 0x00000000, 0x0000, 0x0000, 0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46);
DEFINE_GUID(EG_IID_ActHandler, 0x41D949AB, 0x9862, 0x444A, 0x80, 0xF6, 0xC2, 0x61, 0x33, 0x4D, 0xA5, 0xEB);
DEFINE_GUID(EG_IID_Agile, 0x94EA2B94, 0xE9CC, 0x49E0, 0xC0, 0xFF, 0xEE, 0x64, 0xCA, 0x8F, 0x5B, 0x90);

static HRESULT STDMETHODCALLTYPE ah_qi(ActHandler *h, REFIID riid, void **out) {
    if (IsEqualIID(riid, &EG_IID_Unknown) || IsEqualIID(riid, &EG_IID_ActHandler) || IsEqualIID(riid, &EG_IID_Agile)) {
        *out = h;
        InterlockedIncrement(&h->refs);
        return S_OK;
    }
    *out = NULL;
    return E_NOINTERFACE;
}
static ULONG STDMETHODCALLTYPE ah_addref(ActHandler *h) { return (ULONG)InterlockedIncrement(&h->refs); }
static ULONG STDMETHODCALLTYPE ah_release(ActHandler *h) {
    LONG n = InterlockedDecrement(&h->refs);
    if (!n) {
        if (h->client) IAudioClient_Release(h->client);
        CloseHandle(h->done);
        free(h);
    }
    return (ULONG)n;
}
static HRESULT STDMETHODCALLTYPE ah_completed(ActHandler *h, ActOp *op) {
    IUnknown *unk = NULL;
    HRESULT hr = E_FAIL, r = op->v->GetActivateResult(op, &hr, &unk);
    if (FAILED(r)) hr = r;
    if (SUCCEEDED(hr) && unk) hr = IUnknown_QueryInterface(unk, &EG_IID_Client, (void **)&h->client);
    else if (SUCCEEDED(hr)) hr = E_NOINTERFACE;
    if (unk) IUnknown_Release(unk);
    h->hr = hr;
    SetEvent(h->done);
    return S_OK;
}
static const ActHandlerVtbl ACT_HANDLER = {ah_qi, ah_addref, ah_release, ah_completed};

typedef HRESULT(WINAPI *ActivateAsyncFn)(LPCWSTR, REFIID, PROPVARIANT *, ActHandler *, ActOp **);

/* exclude: everything the PC plays except that program instead */
static IAudioClient *activate_process(DWORD pid, int exclude, HRESULT *out) {
    static ActivateAsyncFn activate;
    if (!activate) {
        HMODULE m = LoadLibraryW(L"Mmdevapi.dll");
        activate = m ? (ActivateAsyncFn)(void *)GetProcAddress(m, "ActivateAudioInterfaceAsync") : NULL;
    }
    if (!activate) { *out = E_NOTIMPL; return NULL; }
    /* AUDIOCLIENT_ACTIVATION_PARAMS: PROCESS_LOOPBACK, then AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS */
    struct { int type; DWORD pid; int mode; } params = {1, pid, exclude ? 1 : 0};
    PROPVARIANT pv;
    memset(&pv, 0, sizeof pv);
    pv.vt = VT_BLOB;
    pv.blob.cbSize = sizeof params;
    pv.blob.pBlobData = (BYTE *)&params;
    ActHandler *h = calloc(1, sizeof *h);
    if (!h) { *out = E_OUTOFMEMORY; return NULL; }
    h->v = &ACT_HANDLER;
    h->refs = 1;
    h->hr = E_PENDING;
    h->done = CreateEventW(NULL, TRUE, FALSE, NULL);
    ActOp *op = NULL;
    IAudioClient *ac = NULL;
    HRESULT hr = activate(L"VAD\\Process_Loopback", &EG_IID_Client, &pv, h, &op);
    if (SUCCEEDED(hr)) {
        if (WaitForSingleObject(h->done, 5000) == WAIT_OBJECT_0) {
            hr = h->hr;
            if (SUCCEEDED(hr)) { ac = h->client; h->client = NULL; }
        } else {
            hr = HRESULT_FROM_WIN32(ERROR_TIMEOUT);
        }
    }
    if (op) op->v->Release(op);
    ah_release(h);
    *out = hr;
    return ac;
}

static DWORD WINAPI cap_thread(void *arg) {
    Cap *c = arg;
    CoInitializeEx(NULL, COINIT_MULTITHREADED);
    IMMDeviceEnumerator *en = NULL;
    IMMDevice *d = NULL;
    IPropertyStore *ps = NULL;
    IAudioClient *ac = NULL;
    IAudioCaptureClient *cc = NULL;
    HANDLE ev = CreateEventW(NULL, FALSE, FALSE, NULL), task = NULL;
    HRESULT hr = CoCreateInstance(&EG_CLSID_Enum, NULL, CLSCTX_ALL, &EG_IID_Enum, (void **)&en);
    if (FAILED(hr)) { say(c, L"Windows' sound system isn't available", hr); goto fail; }
    if (c->pid) {
        WAVEFORMATEXTENSIBLE w;
        ac = activate_process(c->pid, c->exclude, &hr);
        if (!ac) {
            say(c, hr == E_NOTIMPL ? L"This version of Windows can't record one program's sound"
                                   : L"The program's sound can't be recorded", hr);
            goto fail;
        }
        int ar = c->app_rate > 0 ? c->app_rate : 48000, ach = c->app_ch > 0 ? c->app_ch : 2;
        wfx(&w, ar, ach, 32, 32, 1);
        hr = IAudioClient_Initialize(ac, AUDCLNT_SHAREMODE_SHARED, FLAGS_EVENT | FLAGS_LOOPBACK, 2000000, 0, (WAVEFORMATEX *)&w, NULL);
        if (FAILED(hr)) { say(c, L"The program's sound can't be started", hr); goto fail; }
        c->rate = ar; c->ch = ach; c->bits = 32; c->valid = 32; c->flt = 1; c->mode = 0;
        goto opened;
    }
    d = find(en, c->id, c->loopback ? eRender : eCapture);
    if (!d) { hr = E_FAIL; say(c, L"The device isn't there", hr); goto fail; }
    IMMDevice_OpenPropertyStore(d, STGM_READ, &ps);
    hr = IMMDevice_Activate(d, &EG_IID_Client, CLSCTX_ALL, NULL, (void **)&ac);
    if (FAILED(hr)) { say(c, L"The device can't be opened", hr); goto fail; }
    c->mode = 0;
    if (c->mode_want == 2 && !c->loopback) {
        WAVEFORMATEXTENSIBLE w;
        REFERENCE_TIME def = 0, mn = 0;
        hr = exclusive_format(ac, ps, &w);
        if (FAILED(hr)) { say(c, exclusive_error(hr), hr); goto fail; }
        IAudioClient_GetDevicePeriod(ac, &def, &mn);
        if (def < 100000) def = 100000;    /* at least 10 ms: Python reads every 20 */
        hr = IAudioClient_Initialize(ac, AUDCLNT_SHAREMODE_EXCLUSIVE, FLAGS_EVENT, def, def, (WAVEFORMATEX *)&w, NULL);
        if (hr == AUDCLNT_E_BUFFER_SIZE_NOT_ALIGNED) {
            UINT32 f = 0;
            IAudioClient_GetBufferSize(ac, &f);
            IAudioClient_Release(ac);
            ac = NULL;
            def = (REFERENCE_TIME)(10000.0 * 1000 / w.Format.nSamplesPerSec * f + 0.5);
            hr = IMMDevice_Activate(d, &EG_IID_Client, CLSCTX_ALL, NULL, (void **)&ac);
            if (SUCCEEDED(hr)) hr = IAudioClient_Initialize(ac, AUDCLNT_SHAREMODE_EXCLUSIVE, FLAGS_EVENT, def, def, (WAVEFORMATEX *)&w, NULL);
        }
        if (FAILED(hr)) {
            say(c, exclusive_error(hr), hr);
            goto fail;
        }
        c->rate = w.Format.nSamplesPerSec; c->ch = w.Format.nChannels; c->bits = w.Format.wBitsPerSample;
        c->valid = valid_bits(&w.Format); c->flt = is_float_format(&w.Format);
        c->mode = 2;
    } else {
        if (c->mode_want == 1 && !c->loopback) {
            void *ac2 = NULL;
            if (SUCCEEDED(IAudioClient_QueryInterface(ac, &EG_IID_Client2, &ac2)) && ac2) {
                ClientProps p = {sizeof(ClientProps), FALSE, 0 /* AudioCategory_Other */, STREAMOPTIONS_RAW};
                SetPropsFn set = (SetPropsFn)((void **)*(void ***)ac2)[16];
                c->raw_ok = SUCCEEDED(set(ac2, &p));
                ((IUnknown *)ac2)->lpVtbl->Release((IUnknown *)ac2);
            }
            c->mode = c->raw_ok ? 1 : 0;
        }
        WAVEFORMATEX *mix = NULL;
        hr = IAudioClient_GetMixFormat(ac, &mix);
        if (FAILED(hr) || !mix) { say(c, L"The device's format can't be read", hr); goto fail; }
        hr = IAudioClient_Initialize(ac, AUDCLNT_SHAREMODE_SHARED, FLAGS_EVENT | (c->loopback ? FLAGS_LOOPBACK : 0), 2000000, 0, mix, NULL);
        c->rate = mix->nSamplesPerSec; c->ch = mix->nChannels; c->bits = mix->wBitsPerSample;
        c->valid = valid_bits(mix); c->flt = is_float_format(mix);
        CoTaskMemFree(mix);
        if (FAILED(hr)) { say(c, L"The device can't be started", hr); goto fail; }
    }
opened:
    if (!(c->flt && c->bits == 32) && !(!c->flt && (c->bits == 16 || c->bits == 24 || c->bits == 32))) {
        hr = AUDCLNT_E_UNSUPPORTED_FORMAT;
        say(c, L"The device's format isn't one EG Recorder knows", hr);
        goto fail;
    }
    c->align = c->bits / 8 * c->ch;
    IAudioClient_SetEventHandle(ac, ev);
    hr = IAudioClient_GetService(ac, &EG_IID_Capture, (void **)&cc);
    if (FAILED(hr)) { say(c, L"The device can't be read", hr); goto fail; }
    c->ring_cap = (LONG64)c->rate * c->align * 8;   /* 8 seconds */
    c->ring = malloc((size_t)c->ring_cap);
    c->hist = calloc(HIST * 2, sizeof(float));
    if (!c->ring || !c->hist) { hr = E_OUTOFMEMORY; say(c, L"Out of memory", hr); goto fail; }
    meter_init(&c->meter, c->rate);
    hr = IAudioClient_Start(ac);
    if (FAILED(hr)) { say(c, L"The device can't be started", hr); goto fail; }
    c->start_time = qpc_seconds();
    c->first_time = -1;
    c->open_hr = S_OK;
    InterlockedExchange(&c->running, 1);
    SetEvent(c->ready);
    task = mm_task();

    HANDLE waits[2] = {c->stop, ev};
    for (;;) {
        DWORD r = WaitForMultipleObjects(2, waits, FALSE, 10);
        if (r == WAIT_OBJECT_0) break;
        int got = 0;
        for (;;) {
            UINT32 next = 0;
            hr = IAudioCaptureClient_GetNextPacketSize(cc, &next);
            if (FAILED(hr)) break;
            if (!next && c->mode != 2) break;
            BYTE *data = NULL;
            UINT32 n = 0;
            DWORD flags = 0;
            UINT64 devpos = 0, qpc = 0;
            hr = IAudioCaptureClient_GetBuffer(cc, &data, &n, &flags, &devpos, &qpc);
            if (hr == AUDCLNT_S_BUFFER_EMPTY || n == 0) {
                if (SUCCEEDED(hr) && n == 0) IAudioCaptureClient_ReleaseBuffer(cc, 0);
                break;
            }
            if (FAILED(hr)) break;
            got = 1;
            double t = qpc ? qpc / 1e7 : qpc_seconds();
            if (c->first_time < 0) c->first_time = t;
            else if (flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY) InterlockedIncrement64(&c->glitches);
            /* loopback after a pause: what wasn't played was silence; keep the clock */
            if (c->loopback) {
                LONG64 want = (LONG64)((t - c->start_time) * c->rate);
                if (want - c->frames > c->rate / 50) put_silence(c, want - c->frames);
            }
            int silent = (flags & AUDCLNT_BUFFERFLAGS_SILENT) != 0;
            AcquireSRWLockExclusive(&c->lock);
            c->pkt_frame = c->frames;
            c->pkt_time = t;
            c->frames += n;
            c->packets++;
            ReleaseSRWLockExclusive(&c->lock);
            ring_put(c, data, (LONG64)n * c->align, silent);
            feed(c, data, (int)n, silent);
            IAudioCaptureClient_ReleaseBuffer(cc, n);
            if (c->mode == 2) break;
        }
        if (hr == AUDCLNT_E_DEVICE_INVALIDATED || hr == AUDCLNT_E_SERVICE_NOT_RUNNING) {
            InterlockedExchange(&c->lost, 1);
            break;
        }
        /* loopback while nothing plays: Windows sends nothing at all */
        if (c->loopback && !got) {
            LONG64 want = (LONG64)((qpc_seconds() - c->start_time) * c->rate) - c->rate / 50;
            if (want - c->frames > c->rate / 20) put_silence(c, want - c->frames);
        }
    }
    mm_untask(task);
    IAudioClient_Stop(ac);
    InterlockedExchange(&c->running, 0);
    goto done;
fail:
    c->open_hr = FAILED(hr) ? hr : E_FAIL;
    SetEvent(c->ready);
done:
    if (cc) IAudioCaptureClient_Release(cc);
    if (ac) IAudioClient_Release(ac);
    if (ps) IPropertyStore_Release(ps);
    if (d) IMMDevice_Release(d);
    if (en) IMMDeviceEnumerator_Release(en);
    if (ev) CloseHandle(ev);
    CoUninitialize();
    return 0;
}

/* info: rate, channels, bits, valid bits, float, bytes per frame, mode used (0 shared, 1 raw, 2 exclusive), raw accepted.
   mode: 0 shared, 1 shared without Windows' effects, 2 exclusive. Returns NULL and a sentence in err when it can't. */
static void *start_cap(Cap *c, int *info, wchar_t *err, int errcap);

API void *egc_open(const wchar_t *id, int loopback, int mode, int *info, wchar_t *err, int errcap) {
    Cap *c = calloc(1, sizeof(Cap));
    if (!c) return NULL;
    if (id) wcsncpy(c->id, id, 299);
    c->loopback = loopback;
    c->mode_want = mode;
    return start_cap(c, info, err, errcap);
}

/* one program's sound, with the programs it started (exclude: everything but them). Always 48 kHz stereo float. */
API void *egc_open_app(DWORD pid, int exclude, int *info, wchar_t *err, int errcap) {
    Cap *c = calloc(1, sizeof(Cap));
    if (!c) return NULL;
    c->pid = pid;
    c->exclude = exclude;
    c->loopback = 1;            /* like the PC's sound: nothing comes while it's quiet, so silence keeps the clock */
    return start_cap(c, info, err, errcap);
}

/* the same, in a format of the caller's choosing (float; the rate and channels of the device the rest is recorded
   from, so programs' sound can stand in for it) */
API void *egc_open_app_fmt(DWORD pid, int exclude, int rate, int ch, int *info, wchar_t *err, int errcap) {
    Cap *c = calloc(1, sizeof(Cap));
    if (!c) return NULL;
    c->pid = pid;
    c->exclude = exclude;
    c->app_rate = rate;
    c->app_ch = ch;
    c->loopback = 1;
    return start_cap(c, info, err, errcap);
}

/* the programs that have sound on any output: one line each, "pid<TAB>playing now (0/1)" */
API int egc_sessions(wchar_t *out, int cap) {
    int uninit = com_in(), len = 0;
    IMMDeviceEnumerator *en = NULL;
    IMMDeviceCollection *col = NULL;
    if (out && cap > 0) out[0] = 0;
    if (FAILED(CoCreateInstance(&EG_CLSID_Enum, NULL, CLSCTX_ALL, &EG_IID_Enum, (void **)&en))) goto done;
    if (FAILED(IMMDeviceEnumerator_EnumAudioEndpoints(en, eRender, DEVICE_STATE_ACTIVE, &col))) goto done;
    UINT count = 0;
    IMMDeviceCollection_GetCount(col, &count);
    for (UINT i = 0; i < count; i++) {
        IMMDevice *d = NULL;
        IAudioSessionManager2 *mgr = NULL;
        IAudioSessionEnumerator *se = NULL;
        if (FAILED(IMMDeviceCollection_Item(col, i, &d))) continue;
        if (SUCCEEDED(IMMDevice_Activate(d, &EG_IID_SessionMgr2, CLSCTX_ALL, NULL, (void **)&mgr)) &&
            SUCCEEDED(IAudioSessionManager2_GetSessionEnumerator(mgr, &se))) {
            int n = 0;
            IAudioSessionEnumerator_GetCount(se, &n);
            for (int k = 0; k < n; k++) {
                IAudioSessionControl *sc = NULL;
                IAudioSessionControl2 *sc2 = NULL;
                if (FAILED(IAudioSessionEnumerator_GetSession(se, k, &sc))) continue;
                if (SUCCEEDED(IAudioSessionControl_QueryInterface(sc, &EG_IID_SessionCtl2, (void **)&sc2))) {
                    DWORD pid = 0;
                    AudioSessionState st = AudioSessionStateInactive;
                    IAudioSessionControl2_GetProcessId(sc2, &pid);
                    IAudioSessionControl_GetState(sc, &st);
                    if (pid && IAudioSessionControl2_IsSystemSoundsSession(sc2) != S_OK) {
                        wchar_t line[40];
                        int m = swprintf(line, 40, L"%lu\t%d\n", (unsigned long)pid, st == AudioSessionStateActive);
                        if (m > 0) {
                            if (out && len + m < cap) wcscpy(out + len, line);
                            len += m;
                        }
                    }
                    IAudioSessionControl2_Release(sc2);
                }
                IAudioSessionControl_Release(sc);
            }
        }
        if (se) IAudioSessionEnumerator_Release(se);
        if (mgr) IAudioSessionManager2_Release(mgr);
        IMMDevice_Release(d);
    }
done:
    if (col) IMMDeviceCollection_Release(col);
    if (en) IMMDeviceEnumerator_Release(en);
    if (uninit) CoUninitialize();
    return (out && len < cap) ? len : -(len + 1);
}

static void *start_cap(Cap *c, int *info, wchar_t *err, int errcap) {
    InitializeSRWLock(&c->lock);
    InitializeSRWLock(&c->mlock);
    c->ready = CreateEventW(NULL, TRUE, FALSE, NULL);
    c->stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    c->open_hr = E_PENDING;
    c->thread = CreateThread(NULL, 0, cap_thread, c, 0, NULL);
    if (c->thread) WaitForSingleObject(c->ready, 8000);
    if (!c->thread || c->open_hr != S_OK) {
        if (err && errcap > 0) {
            wcsncpy(err, c->err[0] ? c->err : L"The device didn't answer", errcap - 1);
            err[errcap - 1] = 0;
        }
        if (c->thread) { SetEvent(c->stop); WaitForSingleObject(c->thread, 3000); CloseHandle(c->thread); }
        CloseHandle(c->ready); CloseHandle(c->stop);
        free(c->ring); free(c->hist); free(c->conv); free(c);
        return NULL;
    }
    if (info) {
        info[0] = c->rate; info[1] = c->ch; info[2] = c->bits; info[3] = c->valid; info[4] = c->flt;
        info[5] = c->align; info[6] = c->mode; info[7] = c->raw_ok;
    }
    return c;
}

/* bytes as the device gave them; first: the number of the first frame given. Returns the bytes copied. */
API int egc_read(void *h, unsigned char *buf, int maxbytes, LONG64 *first) {
    Cap *c = h;
    if (!c || !c->ring) return 0;
    AcquireSRWLockExclusive(&c->lock);
    LONG64 avail = c->wr - c->rd;
    if (avail > maxbytes) avail = maxbytes;
    avail -= avail % c->align;
    if (first) *first = c->rd / c->align;
    for (LONG64 done = 0; done < avail;) {
        LONG64 at = c->rd % c->ring_cap, n = avail - done;
        if (n > c->ring_cap - at) n = c->ring_cap - at;
        memcpy(buf + done, c->ring + at, (size_t)n);
        c->rd += n;
        done += n;
    }
    ReleaseSRWLockExclusive(&c->lock);
    return (int)avail;
}

/* out: frames captured, glitches, frames lost because nobody read, frames of silence put in, device gone (0/1), packets,
   frames waiting to be read */
API void egc_status(void *h, LONG64 *out) {
    Cap *c = h;
    if (!c) return;
    AcquireSRWLockShared(&c->lock);
    out[0] = c->frames; out[1] = c->glitches; out[2] = c->overrun; out[3] = c->silence; out[4] = c->lost;
    out[5] = c->packets; out[6] = c->align ? (c->wr - c->rd) / c->align : 0;
    ReleaseSRWLockShared(&c->lock);
}

/* the newest packet: its first frame and when it was recorded, plus when capture started and the first packet came (QPC s) */
API void egc_clock(void *h, LONG64 *frame, double *times) {
    Cap *c = h;
    if (!c) return;
    AcquireSRWLockShared(&c->lock);
    *frame = c->pkt_frame;
    times[0] = c->pkt_time; times[1] = c->start_time; times[2] = c->first_time;
    ReleaseSRWLockShared(&c->lock);
}

API double egc_now(void) { return qpc_seconds(); }

/* the meter as egmeter.h reads it: 40 doubles, see egcapture.py */
API void egc_meter(void *h, double *out) {
    Cap *c = h;
    if (!c) return;
    MeterOut o;
    AcquireSRWLockExclusive(&c->mlock);
    meter_read(&c->meter, &o);
    ReleaseSRWLockExclusive(&c->mlock);
    double v[40] = {o.m, o.s, o.i, o.lra, o.m_max, o.s_max, o.tp[0], o.tp[1], o.tp_max[0], o.tp_max[1],
                    o.peak[0], o.peak[1], o.peak_max[0], o.peak_max[1], o.vu[0], o.vu[1], o.ppm[0], o.ppm[1], o.rms[0], o.rms[1],
                    o.corr, o.balance, o.seconds, (double)o.clips[0], (double)o.clips[1], (double)o.overs[0], (double)o.overs[1]};
    memcpy(out, v, sizeof v);
}

API void egc_meter_reset(void *h) {
    Cap *c = h;
    if (!c) return;
    AcquireSRWLockExclusive(&c->mlock);
    meter_reset(&c->meter);
    ReleaseSRWLockExclusive(&c->mlock);
}

/* the spectrum of the newest n frames (a power of two, 256..65536) in cols columns from fmin to fmax, levels of sines in dBFS */
API int egc_spectrum(void *h, int n, int chan, int win, float *out, float *out2, int cols, double fmin, double fmax) {
    Cap *c = h;
    if (!c || !c->hist || n < 256 || n > HIST) return 0;
    float *tmp = malloc(sizeof(float) * 2 * (size_t)n);
    if (!tmp) return 0;
    AcquireSRWLockShared(&c->mlock);
    int have = c->hist_n >= n;
    for (int i = 0; i < n && have; i++) {
        int j = (c->hist_w - n + i + HIST) % HIST;
        tmp[i * 2] = c->hist[j * 2];
        tmp[i * 2 + 1] = c->hist[j * 2 + 1];
    }
    ReleaseSRWLockShared(&c->mlock);
    int ok = have && ana_core(tmp, n, c->rate, chan, win, 1, out, out2, cols, fmin, fmax);
    free(tmp);
    return ok;
}

API void egc_close(void *h) {
    Cap *c = h;
    if (!c) return;
    SetEvent(c->stop);
    WaitForSingleObject(c->thread, 5000);
    CloseHandle(c->thread);
    CloseHandle(c->ready);
    CloseHandle(c->stop);
    free(c->ring);
    free(c->hist);
    free(c->conv);
    free(c);
}

/* ------------------------------------------------------------------ samples and analysis */

/* native samples to floats, every channel, as they are (integers scaled exactly) */
API void egc_to_float(const unsigned char *src, LONG64 frames, int ch, int bits, int flt, float *dst) {
    int bps = bits / 8;
    LONG64 n = frames * ch;
    for (LONG64 i = 0; i < n; i++) {
        const unsigned char *s = src + i * bps;
        float x;
        if (flt) memcpy(&x, s, 4);
        else if (bits == 16) { short y; memcpy(&y, s, 2); x = (float)(y / 32768.0); }
        else if (bits == 24) { int y = (int)((unsigned)s[0] << 8 | (unsigned)s[1] << 16 | (unsigned)s[2] << 24); x = (float)((y >> 8) / 8388608.0); }
        else { int y; memcpy(&y, s, 4); x = (float)(y / 2147483648.0); }
        dst[i] = x;
    }
}

/* the smallest and largest sample in each of cols columns (all channels) */
API void egc_envelope(const float *x, LONG64 frames, int ch, int cols, float *mins, float *maxs) {
    for (int k = 0; k < cols; k++) {
        LONG64 a = frames * k / cols, b = frames * (k + 1) / cols;
        if (b <= a) b = a + 1;
        if (b > frames) b = frames;
        float lo = 0, hi = 0;
        for (LONG64 i = a; i < b; i++)
            for (int c = 0; c < ch; c++) {
                float v = x[i * ch + c];
                if (v < lo) lo = v;
                if (v > hi) hi = v;
            }
        mins[k] = lo;
        maxs[k] = hi;
    }
}

static double db(double x) { return x > 1e-30 ? 20 * log10(x) : NEG; }
static double dbp(double p) { return p > 1e-30 ? 10 * log10(p) : NEG; }

/* the mean power spectrum (dB per line, a sine reads its level) of a mono mix over [a, b), Hann windows half overlapping */
static int mean_spectrum(const float *x, LONG64 a, LONG64 b, int ch, int n, double *out) {
    if (b - a < n) return 0;
    double *re = malloc(sizeof(double) * n), *im = malloc(sizeof(double) * n), *acc = calloc(n / 2 + 1, sizeof(double));
    if (!re || !im || !acc) { free(re); free(im); free(acc); return 0; }
    double wsum = 0;
    for (int i = 0; i < n; i++) wsum += 0.5 - 0.5 * cos(2 * PI * i / n);
    int blocks = 0;
    for (LONG64 s = a; s + n <= b; s += n / 2) {
        for (int i = 0; i < n; i++) {
            double v = 0;
            for (int c = 0; c < ch; c++) v += x[(s + i) * ch + c];
            re[i] = v / ch * (0.5 - 0.5 * cos(2 * PI * i / n));
            im[i] = 0;
        }
        fft(re, im, n);
        for (int k = 0; k <= n / 2; k++) acc[k] += (re[k] * re[k] + im[k] * im[k]) * (2 / wsum) * (2 / wsum) / 2;
        blocks++;
        if (blocks > 4000) break;
    }
    for (int k = 0; k <= n / 2; k++) out[k] = dbp(acc[k] / (blocks ? blocks : 1));
    free(re); free(im); free(acc);
    return blocks;
}

/* Analysis of a take: x is frames of ch floats at rate. The quiet part is [q0, q1) seconds, the talking part [t0, t1).
   out (64 doubles), see egcapture.py ANALYSIS. */
API int egc_analyze(const float *x, LONG64 frames, int ch, int rate, double q0, double q1, double t0, double t1, double *out) {
    for (int i = 0; i < 64; i++) out[i] = 0;
    if (!x || frames <= 0 || ch <= 0 || rate <= 0) return 0;
    LONG64 qa = (LONG64)(q0 * rate), qb = (LONG64)(q1 * rate), ta = (LONG64)(t0 * rate), tb = (LONG64)(t1 * rate);
    if (qa < 0) qa = 0;
    if (qb > frames) qb = frames;
    if (ta < 0) ta = 0;
    if (tb > frames) tb = frames;
    int C = ch > 2 ? 2 : ch;
    out[0] = (double)frames / rate;
    /* whole take: peaks, DC, clipping, digital silence, resolution */
    double pk[2] = {0, 0}, sum[2] = {0, 0}, sq[2] = {0, 0};
    LONG64 clips = 0, clip_events = 0, zeros = 0, run[2] = {0, 0};
    int all16 = 1, all24 = 1;
    LONG64 nonzero = 0;
    for (LONG64 i = 0; i < frames; i++)
        for (int c = 0; c < C; c++) {
            double v = x[i * ch + c], a = fabs(v);
            if (a > pk[c]) pk[c] = a;
            sum[c] += v;
            sq[c] += v * v;
            if (a >= 0.99997) {
                clips++;
                if (++run[c] == 3) clip_events++;
            } else run[c] = 0;
            if (v == 0) zeros++;
            else {
                nonzero++;
                double s16 = v * 32768.0, s24 = v * 8388608.0;
                if (all16 && s16 != floor(s16)) all16 = 0;
                if (all24 && s24 != floor(s24)) all24 = 0;
            }
        }
    out[1] = db(C > 1 ? fmax(pk[0], pk[1]) : pk[0]);
    out[2] = db(pk[0]);
    out[3] = db(C > 1 ? pk[1] : pk[0]);
    out[5] = dbp((sq[0] + (C > 1 ? sq[1] : sq[0])) / 2 / frames);
    out[12] = (double)clips;
    out[13] = (double)clip_events;
    out[14] = sum[0] / frames;
    out[15] = (C > 1 ? sum[1] : sum[0]) / frames;
    out[23] = nonzero < 1000 ? 0 : all16 ? 16 : all24 ? 24 : 32;
    out[27] = (double)zeros / ((double)frames * C);
    /* loudness and true peak of the talking part, through the meter (mono counts once) */
    if (tb > ta) {
        Meter *m = calloc(1, sizeof(Meter));
        double *buf = malloc(sizeof(double) * 2 * 4800);
        if (m && buf) {
            meter_init(m, rate);
            for (LONG64 s = ta; s < tb; s += 4800) {
                int n = (int)(tb - s < 4800 ? tb - s : 4800);
                for (int i = 0; i < n; i++) {
                    buf[i * 2] = x[(s + i) * ch];
                    buf[i * 2 + 1] = C > 1 ? x[(s + i) * ch + 1] : (ch == 1 ? 0 : x[(s + i) * ch]);
                }
                meter_run(m, buf, n, rate);
            }
            MeterOut o;
            meter_read(m, &o);
            out[4] = fmax(o.tp_max[0], o.tp_max[1]);
            out[6] = o.i;
            out[7] = o.m_max;
            out[8] = o.lra;
        }
        free(m);
        free(buf);
        /* talking: RMS per channel, correlation, balance, peak; the active level from 50 ms windows above the quiet */
        double sl = 0, sr = 0, slr = 0, tpk = 0;
        for (LONG64 i = ta; i < tb; i++) {
            double l = x[i * ch], r = C > 1 ? x[i * ch + 1] : l;
            sl += l * l; sr += r * r; slr += l * r;
            if (fabs(l) > tpk) tpk = fabs(l);
            if (fabs(r) > tpk) tpk = fabs(r);
        }
        LONG64 tn = tb - ta;
        out[18] = dbp(sl / tn);
        out[19] = dbp(sr / tn);
        out[16] = sl * sr > 1e-30 ? slr / sqrt(sl * sr) : 0;
        out[17] = sl > 1e-30 && sr > 1e-30 ? 10 * log10(sr / sl) : 0;
        out[29] = db(tpk);
    }
    /* the quiet part: the noise */
    double noise = NEG;
    if (qb > qa) {
        double nl = 0, nr = 0, npk = 0;
        for (LONG64 i = qa; i < qb; i++) {
            double l = x[i * ch], r = C > 1 ? x[i * ch + 1] : l;
            nl += l * l; nr += r * r;
            if (fabs(l) > npk) npk = fabs(l);
            if (fabs(r) > npk) npk = fabs(r);
        }
        LONG64 qn = qb - qa;
        out[25] = dbp(nl / qn);
        out[26] = dbp(nr / qn);
        noise = dbp((nl + nr) / 2 / qn);
        out[9] = noise;
        out[30] = db(npk);
    } else out[9] = NEG;
    /* the level while talking, from the loudest windows of 50 ms (speech has pauses) */
    if (tb > ta) {
        int w = rate / 20;
        LONG64 nw = (tb - ta) / w;
        if (nw > 0) {
            double *e = malloc(sizeof(double) * (size_t)nw);
            if (e) {
                for (LONG64 k = 0; k < nw; k++) {
                    double s = 0;
                    for (LONG64 i = ta + k * w; i < ta + (k + 1) * w; i++)
                        for (int c = 0; c < C; c++) s += (double)x[i * ch + c] * x[i * ch + c];
                    e[k] = s / ((double)w * C);
                }
                /* windows more than 10 dB above the noise count as talking */
                double gate = noise > NEG ? pow(10, (noise + 10) / 10) : 1e-9, s = 0;
                LONG64 m = 0;
                for (LONG64 k = 0; k < nw; k++) if (e[k] > gate) { s += e[k]; m++; }
                out[10] = m ? dbp(s / m) : NEG;
                out[28] = (double)m / nw;      /* how much of the talking part was talking */
                free(e);
            }
        }
        out[11] = out[10] > NEG && noise > NEG ? out[10] - noise : 0;
        out[24] = out[29] > NEG && out[10] > NEG ? out[29] - out[10] : 0;
    }
    /* the band: a cliff of 40 dB or more within a third of an octave means the sound was made at a lower rate */
    {
        int n = 8192;
        double *sp = malloc(sizeof(double) * (n / 2 + 1));
        LONG64 a = ta < tb ? ta : 0, b = ta < tb ? tb : frames;
        if (sp && mean_spectrum(x, a, b, ch, n, sp)) {
            double nyq = rate / 2.0, bw = 0;
            for (double fc = 2500; fc < nyq * 0.8; fc *= 1.0293) {    /* 1/24 octave steps */
                int b0 = (int)(fc / 1.12 * n / rate), b1 = (int)(fc * n / rate), c0 = (int)(fc * 1.12 * n / rate), c1 = (int)(fc * 1.5 * n / rate);
                if (c1 > n / 2) c1 = n / 2;
                if (b1 <= b0 || c1 <= c0) continue;
                double below = 0, above = NEG;
                for (int k = b0; k < b1; k++) below += sp[k];
                below /= (b1 - b0);
                for (int k = c0; k < c1; k++) if (sp[k] > above) above = sp[k];
                if (below - above >= 40 && below > -140) { bw = fc; break; }
            }
            out[20] = bw;
        }
        free(sp);
    }
    /* hum: a line at 50 or 60 Hz (or their harmonics) standing out of the quiet part */
    if (qb - qa >= 16384) {
        int n = 16384;
        double *sp = malloc(sizeof(double) * (n / 2 + 1));
        if (sp && mean_spectrum(x, qa, qb, ch, n, sp)) {
            double best = 0, best_f = 0, best_l = NEG;
            for (int base = 50; base <= 60; base += 10)
                for (int hmn = 1; hmn <= 3; hmn++) {
                    double f = base * hmn;
                    int k = (int)(f * n / rate + 0.5);
                    double peak = NEG;
                    for (int j = k - 1; j <= k + 1; j++) if (sp[j] > peak) peak = sp[j];
                    /* the neighbourhood: 10 to 25 Hz away on both sides */
                    double s = 0;
                    int m = 0;
                    for (int j = (int)((f - 25) * n / rate); j <= (int)((f + 25) * n / rate); j++) {
                        double d = fabs(j * (double)rate / n - f);
                        if (d >= 10 && j > 0) { s += sp[j]; m++; }
                    }
                    double prom = m ? peak - s / m : 0;
                    if (prom > best) { best = prom; best_f = base; best_l = peak; }
                }
            if (best >= 12 && best_l > -110) { out[21] = best_f; out[22] = best; }
        }
        free(sp);
    }
    return 1;
}

/* a spectrum of [a, b) seconds for drawing: cols columns from fmin to fmax, mean of half-overlapping windows, dBFS of sines */
API int egc_spectrum_of(const float *x, LONG64 frames, int ch, int rate, double a, double b, int n, float *out, int cols, double fmin, double fmax) {
    LONG64 fa = (LONG64)(a * rate), fb = (LONG64)(b * rate);
    if (fa < 0) fa = 0;
    if (fb > frames) fb = frames;
    if (fb - fa < n || n < 256 || n > ANA_MAX) return 0;
    float *lr = malloc(sizeof(float) * 2 * n), *col = malloc(sizeof(float) * cols);
    double *acc = calloc(cols, sizeof(double));
    if (!lr || !col || !acc) { free(lr); free(col); free(acc); return 0; }
    int blocks = 0;
    for (LONG64 s = fa; s + n <= fb && blocks < 2000; s += n / 2) {
        for (int i = 0; i < n; i++) {
            float l = x[(s + i) * ch], r = ch > 1 ? x[(s + i) * ch + 1] : l;
            lr[i * 2] = l; lr[i * 2 + 1] = r;
        }
        if (!ana_core(lr, n, rate, CH_BOTH, WIN_HANN, 1, col, NULL, cols, fmin, fmax)) break;
        for (int k = 0; k < cols; k++) acc[k] += pow(10, col[k] / 10);
        blocks++;
    }
    for (int k = 0; k < cols; k++) out[k] = (float)(blocks ? 10 * log10(acc[k] / blocks + 1e-30) : -200);
    free(lr); free(col); free(acc);
    return blocks;
}

/* ------------------------------------------------------------------ playback of a take */

typedef struct Player {
    float *x;
    LONG64 frames, from;
    int ch, rate;
    HANDLE thread, stop;
    volatile LONG64 played;
    volatile LONG active;
} Player;
static Player P;

static DWORD WINAPI play_thread(void *arg) {
    (void)arg;
    CoInitializeEx(NULL, COINIT_MULTITHREADED);
    IMMDeviceEnumerator *en = NULL;
    IMMDevice *d = NULL;
    IAudioClient *ac = NULL;
    IAudioRenderClient *rc = NULL;
    HANDLE ev = CreateEventW(NULL, FALSE, FALSE, NULL), task = NULL;
    int out_ch = P.ch > 2 ? 2 : P.ch;
    WAVEFORMATEXTENSIBLE w;
    wfx(&w, P.rate, out_ch, 32, 32, 1);
    if (FAILED(CoCreateInstance(&EG_CLSID_Enum, NULL, CLSCTX_ALL, &EG_IID_Enum, (void **)&en))) goto done;
    if (FAILED(IMMDeviceEnumerator_GetDefaultAudioEndpoint(en, eRender, eConsole, &d))) goto done;
    if (FAILED(IMMDevice_Activate(d, &EG_IID_Client, CLSCTX_ALL, NULL, (void **)&ac))) goto done;
    if (FAILED(IAudioClient_Initialize(ac, AUDCLNT_SHAREMODE_SHARED, FLAGS_EVENT | FLAGS_AUTOCONVERT | FLAGS_SRC_QUALITY, 1000000, 0,
                                       (WAVEFORMATEX *)&w, NULL))) goto done;
    IAudioClient_SetEventHandle(ac, ev);
    if (FAILED(IAudioClient_GetService(ac, &EG_IID_Render, (void **)&rc))) goto done;
    UINT32 size = 0;
    IAudioClient_GetBufferSize(ac, &size);
    LONG64 pos = P.from, written = 0;
    task = mm_task();
    int started = 0;
    HANDLE waits[2] = {P.stop, ev};
    for (;;) {
        UINT32 pad = 0;
        if (FAILED(IAudioClient_GetCurrentPadding(ac, &pad))) break;
        InterlockedExchange64(&P.played, written - pad);
        if (pos >= P.frames && pad == 0) break;
        UINT32 room = size - pad;
        if (room > 0 && pos < P.frames) {
            BYTE *buf = NULL;
            UINT32 n = room;
            if (n > P.frames - pos) n = (UINT32)(P.frames - pos);
            if (SUCCEEDED(IAudioRenderClient_GetBuffer(rc, n, &buf))) {
                float *o = (float *)buf;
                for (UINT32 i = 0; i < n; i++)
                    for (int c = 0; c < out_ch; c++) o[i * out_ch + c] = P.x[(pos + i) * P.ch + c];
                IAudioRenderClient_ReleaseBuffer(rc, n, 0);
                pos += n;
                written += n;
            }
        }
        if (!started) { IAudioClient_Start(ac); started = 1; }
        if (WaitForMultipleObjects(2, waits, FALSE, 200) == WAIT_OBJECT_0) break;
    }
    IAudioClient_Stop(ac);
    mm_untask(task);
done:
    if (rc) IAudioRenderClient_Release(rc);
    if (ac) IAudioClient_Release(ac);
    if (d) IMMDevice_Release(d);
    if (en) IMMDeviceEnumerator_Release(en);
    CloseHandle(ev);
    CoUninitialize();
    InterlockedExchange(&P.active, 0);
    return 0;
}

API void egc_play_stop(void) {
    if (P.thread) {
        SetEvent(P.stop);
        WaitForSingleObject(P.thread, 3000);
        CloseHandle(P.thread);
        CloseHandle(P.stop);
        P.thread = NULL;
    }
    free(P.x);
    P.x = NULL;
    P.active = 0;
}

/* plays frames of ch floats at rate on the default output, from the given second; the data is copied */
API int egc_play(const float *x, LONG64 frames, int ch, int rate, double from) {
    egc_play_stop();
    if (!x || frames <= 0 || ch <= 0 || rate <= 0) return 0;
    P.x = malloc(sizeof(float) * (size_t)(frames * ch));
    if (!P.x) return 0;
    memcpy(P.x, x, sizeof(float) * (size_t)(frames * ch));
    P.frames = frames; P.ch = ch; P.rate = rate;
    P.from = (LONG64)(from * rate);
    if (P.from < 0 || P.from >= frames) P.from = 0;
    P.played = 0;
    P.active = 1;
    P.stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    P.thread = CreateThread(NULL, 0, play_thread, NULL, 0, NULL);
    return P.thread != NULL;
}

/* where playback is, in seconds of the take; -1 when it has ended */
API double egc_play_pos(void) {
    if (!P.active || !P.rate) return -1;
    return (double)(P.from + P.played) / P.rate;
}

BOOL WINAPI DllMain(HINSTANCE h, DWORD reason, LPVOID r) {
    (void)h; (void)r;
    if (reason == DLL_PROCESS_DETACH && r == NULL) egc_play_stop();
    return TRUE;
}

/* ------------------------------------------------------------------ on the way to a recording */

/* In place, in the device's own format: the volume (1 = as it is), and which channel the others take
   (0 as they are, 1 every channel takes the left, 2 every channel takes the right). Integers are kept in range. */
API void egc_process(unsigned char *buf, int frames, int ch, int bits, int flt, double gain, int chan) {
    if (gain == 1.0 && chan == 0) return;
    int bps = bits / 8;
    for (int i = 0; i < frames; i++) {
        unsigned char *f = buf + (size_t)i * bps * ch;
        double src = 0;
        for (int c = 0; c < ch; c++) {
            unsigned char *s = f + (size_t)c * bps;
            if (chan && c == 0) {
                unsigned char *from = f + (size_t)((chan == 2 && ch > 1) ? 1 : 0) * bps;
                if (flt) { float y; memcpy(&y, from, 4); src = y; }
                else if (bits == 16) { short y; memcpy(&y, from, 2); src = y; }
                else if (bits == 24) { src = (int)((unsigned)from[0] << 8 | (unsigned)from[1] << 16 | (unsigned)from[2] << 24) >> 8; }
                else { int y; memcpy(&y, from, 4); src = y; }
            }
            double x;
            if (chan) x = src;
            else if (flt) { float y; memcpy(&y, s, 4); x = y; }
            else if (bits == 16) { short y; memcpy(&y, s, 2); x = y; }
            else if (bits == 24) { x = (int)((unsigned)s[0] << 8 | (unsigned)s[1] << 16 | (unsigned)s[2] << 24) >> 8; }
            else { int y; memcpy(&y, s, 4); x = y; }
            x *= gain;
            if (flt) { float y = (float)x; memcpy(s, &y, 4); }
            else if (bits == 16) { short y = (short)(x > 32767 ? 32767 : x < -32768 ? -32768 : lrint(x)); memcpy(s, &y, 2); }
            else if (bits == 24) {
                int y = (int)(x > 8388607 ? 8388607 : x < -8388608 ? -8388608 : lrint(x));
                s[0] = (unsigned char)(y & 255); s[1] = (unsigned char)(y >> 8 & 255); s[2] = (unsigned char)(y >> 16 & 255);
            } else { int y = (int)(x > 2147483647.0 ? 2147483647 : x < -2147483648.0 ? (-2147483647 - 1) : llrint(x)); memcpy(s, &y, 4); }
        }
    }
}

/* ------------------------------------------------------------------ programs' sound mixed (Python's AppMix) */

/* dst += src * gain, n floats */
API void egc_mix_add(float *dst, const float *src, int n, double gain) {
    float g = (float)gain;
    for (int i = 0; i < n; i++) dst[i] += src[i] * g;
}

/* the loudest sample and the mean square of the first two channels (the left's for both when there's one):
   out[0..1] peak, out[2..3] mean square */
API void egc_levels(const float *x, int frames, int ch, double *out) {
    double pk[2] = {0, 0}, sq[2] = {0, 0};
    for (int i = 0; i < frames; i++) {
        for (int c = 0; c < 2; c++) {
            double v = x[(size_t)i * ch + (ch > 1 ? c : 0)];
            double a = v < 0 ? -v : v;
            if (a > pk[c]) pk[c] = a;
            sq[c] += v * v;
        }
    }
    out[0] = pk[0]; out[1] = pk[1];
    out[2] = frames ? sq[0] / frames : 0; out[3] = frames ? sq[1] / frames : 0;
}

/* ------------------------------------------------------------------ hearing yourself (Settings › Sound) */

/* A stream to Windows' default output, always stereo float: the caller writes blocks as they come (the microphone's, in its
   own format), a thread plays them a moment later. About 25 ms wait before playing starts again after a gap, and never
   more than about 70 ms, so the delay doesn't grow; when nothing comes it plays silence. */
typedef struct Out {
    float *ring;                /* stereo frames */
    LONG64 size, w, r;          /* in frames; w and r only grow */
    int rate;
    volatile LONG vol;          /* the volume, in thousandths */
    volatile LONG state;        /* 0 starting, 1 playing, -1 ended (device gone, or it couldn't open) */
    CRITICAL_SECTION cs;
    HANDLE thread, stop;
    float *conv;
    LONG64 conv_cap;
} Out;

static DWORD WINAPI out_thread(void *arg) {
    Out *o = arg;
    CoInitializeEx(NULL, COINIT_MULTITHREADED);
    IMMDeviceEnumerator *en = NULL;
    IMMDevice *d = NULL;
    IAudioClient *ac = NULL;
    IAudioRenderClient *rc = NULL;
    HANDLE ev = CreateEventW(NULL, FALSE, FALSE, NULL), task = NULL;
    WAVEFORMATEXTENSIBLE w;
    wfx(&w, o->rate, 2, 32, 32, 1);
    if (FAILED(CoCreateInstance(&EG_CLSID_Enum, NULL, CLSCTX_ALL, &EG_IID_Enum, (void **)&en))) goto done;
    if (FAILED(IMMDeviceEnumerator_GetDefaultAudioEndpoint(en, eRender, eConsole, &d))) goto done;
    if (FAILED(IMMDevice_Activate(d, &EG_IID_Client, CLSCTX_ALL, NULL, (void **)&ac))) goto done;
    if (FAILED(IAudioClient_Initialize(ac, AUDCLNT_SHAREMODE_SHARED, FLAGS_EVENT | FLAGS_AUTOCONVERT | FLAGS_SRC_QUALITY, 200000, 0,
                                       (WAVEFORMATEX *)&w, NULL))) goto done;
    IAudioClient_SetEventHandle(ac, ev);
    if (FAILED(IAudioClient_GetService(ac, &EG_IID_Render, (void **)&rc))) goto done;
    UINT32 size = 0;
    IAudioClient_GetBufferSize(ac, &size);
    task = mm_task();
    LONG64 target = o->rate * 25 / 1000, most = o->rate * 70 / 1000;
    int primed = 0, started = 0;
    HANDLE waits[2] = {o->stop, ev};
    InterlockedExchange(&o->state, 1);
    for (;;) {
        UINT32 pad = 0;
        if (FAILED(IAudioClient_GetCurrentPadding(ac, &pad))) break;
        UINT32 room = size - pad;
        if (room > 0) {
            BYTE *buf = NULL;
            if (FAILED(IAudioRenderClient_GetBuffer(rc, room, &buf))) break;
            float *out = (float *)buf, g = (float)o->vol / 1000.0f;
            EnterCriticalSection(&o->cs);
            LONG64 have = o->w - o->r;
            if (!primed && have >= target) primed = 1;
            if (primed && have > most) { o->r = o->w - target; have = target; }
            UINT32 n = primed ? (UINT32)(have < room ? have : room) : 0;
            for (UINT32 i = 0; i < n; i++) {
                LONG64 k = (o->r + i) % o->size;
                out[i * 2] = o->ring[k * 2] * g;
                out[i * 2 + 1] = o->ring[k * 2 + 1] * g;
            }
            o->r += n;
            if (primed && o->w == o->r) primed = 0;       /* ran dry: wait for a little again */
            LeaveCriticalSection(&o->cs);
            memset(out + n * 2, 0, sizeof(float) * 2 * (room - n));
            IAudioRenderClient_ReleaseBuffer(rc, room, 0);
        }
        if (!started) { IAudioClient_Start(ac); started = 1; }
        if (WaitForMultipleObjects(2, waits, FALSE, 200) == WAIT_OBJECT_0) break;
    }
    IAudioClient_Stop(ac);
done:
    if (task) mm_untask(task);
    if (rc) IAudioRenderClient_Release(rc);
    if (ac) IAudioClient_Release(ac);
    if (d) IMMDevice_Release(d);
    if (en) IMMDeviceEnumerator_Release(en);
    CloseHandle(ev);
    CoUninitialize();
    InterlockedExchange(&o->state, -1);
    return 0;
}

API void *egc_out_open(int rate) {
    if (rate <= 0) return NULL;
    Out *o = calloc(1, sizeof(Out));
    if (!o) return NULL;
    o->rate = rate;
    o->size = rate;             /* a second */
    o->ring = calloc((size_t)o->size * 2, sizeof(float));
    if (!o->ring) { free(o); return NULL; }
    o->vol = 1000;
    InitializeCriticalSection(&o->cs);
    o->stop = CreateEventW(NULL, TRUE, FALSE, NULL);
    o->thread = CreateThread(NULL, 0, out_thread, o, 0, NULL);
    if (!o->thread) { DeleteCriticalSection(&o->cs); CloseHandle(o->stop); free(o->ring); free(o); return NULL; }
    return o;
}

/* frames in the capture's own format (ch channels, bits, float or not): the first two channels, or the one for both */
API int egc_out_write(void *h, const unsigned char *src, int frames, int ch, int bits, int flt) {
    Out *o = h;
    if (!o || !src || frames <= 0 || ch <= 0 || o->state < 0) return 0;
    if ((LONG64)frames * ch > o->conv_cap) {
        free(o->conv);
        o->conv_cap = (LONG64)frames * ch;
        o->conv = malloc(sizeof(float) * (size_t)o->conv_cap);
        if (!o->conv) { o->conv_cap = 0; return 0; }
    }
    egc_to_float(src, frames, ch, bits, flt, o->conv);
    EnterCriticalSection(&o->cs);
    for (int i = 0; i < frames; i++) {
        LONG64 k = o->w % o->size;
        o->ring[k * 2] = o->conv[(size_t)i * ch];
        o->ring[k * 2 + 1] = o->conv[(size_t)i * ch + (ch > 1 ? 1 : 0)];
        o->w++;
    }
    if (o->w - o->r > o->size) o->r = o->w - o->size;
    LeaveCriticalSection(&o->cs);
    return frames;
}

API void egc_out_volume(void *h, double v) {
    Out *o = h;
    if (o) InterlockedExchange(&o->vol, (LONG)(v < 0 ? 0 : v > 4 ? 4000 : v * 1000));
}

API int egc_out_state(void *h) { return h ? ((Out *)h)->state : -1; }

API void egc_out_close(void *h) {
    Out *o = h;
    if (!o) return;
    SetEvent(o->stop);
    WaitForSingleObject(o->thread, 3000);
    CloseHandle(o->thread);
    CloseHandle(o->stop);
    DeleteCriticalSection(&o->cs);
    free(o->ring);
    free(o->conv);
    free(o);
}

/* ------------------------------------------------------------------ programs starting their sound */

/* Windows says when a program opens sound on an output (IAudioSessionNotification), so its track can start at once
   instead of at the next look round. A count the caller compares; the outputs there when the watch started are watched. */
DEFINE_GUID(EG_IID_SesNote, 0x641DD20B, 0x4D41, 0x49CC, 0xAB, 0xA3, 0x17, 0x4B, 0x94, 0x77, 0xBB, 0x08);

static volatile LONG g_sessions_seen;
static HANDLE g_watch_thread, g_watch_stop;

static HRESULT STDMETHODCALLTYPE sn_qi(IAudioSessionNotification *t, REFIID r, void **o) {
    if (IsEqualIID(r, &EG_IID_Unknown) || IsEqualIID(r, &EG_IID_SesNote)) { *o = t; return S_OK; }
    *o = NULL;
    return E_NOINTERFACE;
}
static ULONG STDMETHODCALLTYPE sn_addref(IAudioSessionNotification *t) { (void)t; return 2; }
static ULONG STDMETHODCALLTYPE sn_release(IAudioSessionNotification *t) { (void)t; return 1; }
static HRESULT STDMETHODCALLTYPE sn_created(IAudioSessionNotification *t, IAudioSessionControl *s) {
    (void)t; (void)s;
    InterlockedIncrement(&g_sessions_seen);
    return S_OK;
}
static IAudioSessionNotificationVtbl SN_VTBL = {sn_qi, sn_addref, sn_release, sn_created};
static IAudioSessionNotification SN = {&SN_VTBL};

static DWORD WINAPI watch_thread(void *arg) {
    (void)arg;
    CoInitializeEx(NULL, COINIT_MULTITHREADED);
    IMMDeviceEnumerator *en = NULL;
    IMMDeviceCollection *col = NULL;
    IAudioSessionManager2 *mgrs[32];
    int n = 0;
    if (SUCCEEDED(CoCreateInstance(&EG_CLSID_Enum, NULL, CLSCTX_ALL, &EG_IID_Enum, (void **)&en)) &&
        SUCCEEDED(IMMDeviceEnumerator_EnumAudioEndpoints(en, eRender, DEVICE_STATE_ACTIVE, &col))) {
        UINT count = 0;
        IMMDeviceCollection_GetCount(col, &count);
        for (UINT i = 0; i < count && n < 32; i++) {
            IMMDevice *d = NULL;
            IAudioSessionManager2 *mgr = NULL;
            if (FAILED(IMMDeviceCollection_Item(col, i, &d))) continue;
            if (SUCCEEDED(IMMDevice_Activate(d, &EG_IID_SessionMgr2, CLSCTX_ALL, NULL, (void **)&mgr))) {
                if (SUCCEEDED(IAudioSessionManager2_RegisterSessionNotification(mgr, &SN))) {
                    IAudioSessionEnumerator *se = NULL;      /* notifications start once the sessions have been listed */
                    if (SUCCEEDED(IAudioSessionManager2_GetSessionEnumerator(mgr, &se))) IAudioSessionEnumerator_Release(se);
                    mgrs[n++] = mgr;
                } else {
                    IAudioSessionManager2_Release(mgr);
                }
            }
            IMMDevice_Release(d);
        }
    }
    WaitForSingleObject(g_watch_stop, INFINITE);
    for (int k = 0; k < n; k++) {
        IAudioSessionManager2_UnregisterSessionNotification(mgrs[k], &SN);
        IAudioSessionManager2_Release(mgrs[k]);
    }
    if (col) IMMDeviceCollection_Release(col);
    if (en) IMMDeviceEnumerator_Release(en);
    CoUninitialize();
    return 0;
}

/* on: start watching (again, to take in outputs added since); off: stop */
API void egc_watch_sessions(int on) {
    if (g_watch_thread) {
        SetEvent(g_watch_stop);
        WaitForSingleObject(g_watch_thread, 3000);
        CloseHandle(g_watch_thread);
        CloseHandle(g_watch_stop);
        g_watch_thread = NULL;
    }
    if (on) {
        g_watch_stop = CreateEventW(NULL, TRUE, FALSE, NULL);
        g_watch_thread = CreateThread(NULL, 0, watch_thread, NULL, 0, NULL);
    }
}

API LONG egc_sessions_seen(void) { return g_sessions_seen; }

/* ------------------------------------------------------------------ the crash log
   Written only for an exception nothing handled (Windows' last chance before the process ends): the code, the module
   and offset it happened in, then the Python stack of the thread it happened on and of the others. Python's own
   faulthandler is a first-chance handler on Windows: it wrote every access violation a driver or a shell extension
   (the folder picker's) raised and caught itself as "fatal", reading every thread's stack while they ran, and that
   read crashed Hindsight (in python312.dll's _Py_DumpTraceback, 2026-12-06). */

typedef void (*py_dump_fn)(int fd, void *tstate);
typedef const char *(*py_dump_all_fn)(int fd, void *interp, void *tstate);
typedef void *(*py_tstate_fn)(void);
static HANDLE g_crash_file;
static int g_crash_fd = -1;
static py_dump_fn g_py_dump;
static py_dump_all_fn g_py_dump_all;
static py_tstate_fn g_py_tstate;
static LPTOP_LEVEL_EXCEPTION_FILTER g_crash_prev;
static volatile LONG g_crashed;

static void crash_put(const char *s) {
    DWORD n;
    SetFilePointer(g_crash_file, 0, NULL, FILE_END);
    WriteFile(g_crash_file, s, (DWORD)lstrlenA(s), &n, NULL);
}

static char *crash_hex(char *p, ULONG_PTR v) {
    char tmp[17];
    int n = 0;
    do { tmp[n++] = "0123456789ABCDEF"[v & 15]; v >>= 4; } while (v && n < 16);
    *p++ = '0'; *p++ = 'x';
    while (n) *p++ = tmp[--n];
    *p = 0;
    return p;
}

static LONG WINAPI crash_filter(EXCEPTION_POINTERS *e) {
    if (InterlockedExchange(&g_crashed, 1) == 0 && g_crash_file) {
        EXCEPTION_RECORD *r = e->ExceptionRecord;
        char path[MAX_PATH] = "an unknown module", line[MAX_PATH + 160], *p;
        HMODULE m = NULL;
        if (GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                               (LPCSTR)r->ExceptionAddress, &m) && m)
            GetModuleFileNameA(m, path, MAX_PATH);
        const char *base = strrchr(path, '\\');
        base = base ? base + 1 : path;
        lstrcpyA(line, "\nWindows fatal exception ");
        p = crash_hex(line + lstrlenA(line), r->ExceptionCode);
        lstrcpyA(p, " in ");
        lstrcatA(line, base);
        lstrcatA(line, "+");
        crash_hex(line + lstrlenA(line), (ULONG_PTR)r->ExceptionAddress - (ULONG_PTR)m);
        if (r->ExceptionCode == EXCEPTION_ACCESS_VIOLATION && r->NumberParameters >= 2) {
            lstrcatA(line, r->ExceptionInformation[0] == 1 ? ", writing " : r->ExceptionInformation[0] == 8 ?
                     ", running " : ", reading ");
            crash_hex(line + lstrlenA(line), r->ExceptionInformation[1]);
        }
        lstrcatA(line, "\n");
        crash_put(line);
        void *ts = g_py_tstate ? g_py_tstate() : NULL;
        if (ts && g_py_dump) {
            g_py_dump(g_crash_fd, ts);                  /* "Stack (most recent call first):" and its lines */
        } else {
            crash_put("(on a thread that isn't running Python)\n");
        }
        FlushFileBuffers(g_crash_file);
        if (g_py_dump_all) {                        /* the process ends anyway: the others, for what they were doing */
            crash_put("All threads:\n");
            g_py_dump_all(g_crash_fd, NULL, ts);
            FlushFileBuffers(g_crash_file);
        }
    }
    return g_crash_prev ? g_crash_prev(e) : EXCEPTION_CONTINUE_SEARCH;
}

/* file: the log's handle (for the lines written here); fd: the same file as Python's C runtime knows it (for Python's
   stack dumps); the three Python functions by address (ctypes.pythonapi). */
API int egc_crash_log(void *file, int fd, void *dump, void *dump_all, void *tstate) {
    g_crash_file = (HANDLE)file;
    g_crash_fd = fd;
    g_py_dump = (py_dump_fn)dump;
    g_py_dump_all = (py_dump_all_fn)dump_all;
    g_py_tstate = (py_tstate_fn)tstate;
    g_crash_prev = SetUnhandledExceptionFilter(crash_filter);
    return 1;
}

/* ------------------------------------------------------------------ filters on a source (egfx.h) */

#include "egfx.h"
