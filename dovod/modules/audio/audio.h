// Module `audio`, native side (Windows only; other targets get trapping stubs).
// Decoding: Media Foundation Source Reader asked for 32-bit float (PCM 16 as a fallback), the file's own
// rate and channel count. Output: WASAPI, default render device, shared mode, 32-bit float, flags
// AUTOCONVERTPCM | SRC_DEFAULT_QUALITY so Windows converts the rate — the same way Winamp 5.9's out_wasapi
// opens the device (seen with /rex: Initialize(shared, 0x80000000, 1 s buffer); we use 400 ms).
// Nothing here owns a thread or a loop: the program calls in, every call returns at once.

#ifdef _WIN32
#define COBJMACROS
#include <mfapi.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <propsys.h>
#include <propvarutil.h>
#include <shobjidl.h>

static const GUID dv_a_float = {0x00000003, 0x0000, 0x0010, {0x80, 0x00, 0x00, 0xaa, 0x00, 0x38, 0x9b, 0x71}};
static const CLSID dv_a_clsid_enum = {0xBCDE0395, 0xE52F, 0x467C, {0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E}};
static const IID dv_a_iid_enum = {0xA95664D2, 0x9614, 0x4F35, {0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6}};
static const IID dv_a_iid_client = {0x1CB9AD4C, 0xDBFA, 0x4C32, {0xB1, 0x78, 0xC2, 0xF5, 0x68, 0xA7, 0x03, 0xB2}};
static const IID dv_a_iid_render = {0xF294ACFC, 0x3146, 0x4483, {0xA7, 0xBF, 0xAD, 0xDC, 0xA7, 0xC2, 0x60, 0xE2}};
static const IID dv_a_iid_clock = {0xCD63314F, 0x3FBA, 0x4A1B, {0x81, 0x2C, 0xEF, 0x96, 0x35, 0x87, 0x28, 0xE7}};
static const IID dv_a_iid_store = {0x886D8EEB, 0x8CF2, 0x4446, {0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99}};

static char dv_aerr[300] = "";
static FILE* dv_alogf = NULL;
static void dv_alog(const char* what, long hr) {
    static int tried = 0;
    if (!tried) { tried = 1; const char* p = getenv("DOVOD_AUDIO_LOG"); if (p && *p) dv_alogf = fopen(p, "a"); }
    if (!dv_alogf) return;
    fprintf(dv_alogf, "%lld %s hr=0x%08lX\n", (long long)dv_now_ms(), what, (unsigned long)hr);
    fflush(dv_alogf);
}
static void dv_aset_err(const char* what, HRESULT hr) {
    const char* why = "";
    switch ((unsigned long)hr) {
        case 0xC00D36C4UL: why = " (Windows cannot read this file type)"; break;
        case 0xC00D36B3UL: why = " (the file has no audio stream)"; break;
        case 0x80070002UL: case 0x80070003UL: why = " (file not found)"; break;
        case 0x88890004UL: why = " (no sound device)"; break;
        case 0x88890008UL: why = " (the device refused this format)"; break;
    }
    snprintf(dv_aerr, sizeof dv_aerr, "%s: 0x%08lX%s", what, (unsigned long)hr, why);
    dv_alog(dv_aerr, hr);
}
static int dv_astarted = 0;
static void dv_astart(void) {
    if (dv_astarted) return;
    dv_astarted = 1;
    CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    MFStartup(MF_VERSION, MFSTARTUP_LITE);
}

// ---- decoders
typedef struct {
    IMFSourceReader* r;
    int rate, ch, bits, isfloat, eof;
    int64_t ms;
    float* buf; int64_t n, cap, pos;   // decoded samples not yet given out: buf[pos .. n)
} dv_adec_t;
#define DV_ADECS 64
static dv_adec_t* dv_adecs[DV_ADECS + 1];

static dv_adec_t* dv_adec_get(int64_t h) {
    if (h < 1 || h > DV_ADECS || !dv_adecs[h]) dv_trap("audio: no such decoder handle (closed, or audio_open failed)", "audio");
    return dv_adecs[h];
}

static int64_t dv_audio_open(dv_text path) {
    dv_astart();
    int64_t h = 0;
    for (int i = 1; i <= DV_ADECS; i++) if (!dv_adecs[i]) { h = i; break; }
    if (!h) { snprintf(dv_aerr, sizeof dv_aerr, "too many open files (%d)", DV_ADECS); return 0; }
    wchar_t* w = dv_wide(path.p, path.n);
    IMFSourceReader* r = NULL;
    HRESULT hr = MFCreateSourceReaderFromURL(w, NULL, &r);
    free(w);
    if (FAILED(hr)) { dv_aset_err("open", hr); return 0; }
    IMFSourceReader_SetStreamSelection(r, (DWORD)MF_SOURCE_READER_ALL_STREAMS, FALSE);
    hr = IMFSourceReader_SetStreamSelection(r, (DWORD)MF_SOURCE_READER_FIRST_AUDIO_STREAM, TRUE);
    if (FAILED(hr)) { dv_aset_err("select audio", hr); IMFSourceReader_Release(r); return 0; }
    int isfloat = 1;
    IMFMediaType* t = NULL;
    MFCreateMediaType(&t);
    IMFMediaType_SetGUID(t, &MF_MT_MAJOR_TYPE, &MFMediaType_Audio);
    IMFMediaType_SetGUID(t, &MF_MT_SUBTYPE, &MFAudioFormat_Float);
    hr = IMFSourceReader_SetCurrentMediaType(r, (DWORD)MF_SOURCE_READER_FIRST_AUDIO_STREAM, NULL, t);
    if (FAILED(hr)) {
        dv_alog("float refused, asking for PCM", hr);
        isfloat = 0;
        IMFMediaType_SetGUID(t, &MF_MT_SUBTYPE, &MFAudioFormat_PCM);
        IMFMediaType_SetUINT32(t, &MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
        hr = IMFSourceReader_SetCurrentMediaType(r, (DWORD)MF_SOURCE_READER_FIRST_AUDIO_STREAM, NULL, t);
    }
    IMFMediaType_Release(t);
    if (FAILED(hr)) { dv_aset_err("no decoder", hr); IMFSourceReader_Release(r); return 0; }
    IMFMediaType* cur = NULL;
    hr = IMFSourceReader_GetCurrentMediaType(r, (DWORD)MF_SOURCE_READER_FIRST_AUDIO_STREAM, &cur);
    if (FAILED(hr)) { dv_aset_err("media type", hr); IMFSourceReader_Release(r); return 0; }
    UINT32 ch = 0, rate = 0, bits = 0;
    IMFMediaType_GetUINT32(cur, &MF_MT_AUDIO_NUM_CHANNELS, &ch);
    IMFMediaType_GetUINT32(cur, &MF_MT_AUDIO_SAMPLES_PER_SECOND, &rate);
    IMFMediaType_GetUINT32(cur, &MF_MT_AUDIO_BITS_PER_SAMPLE, &bits);
    IMFMediaType_Release(cur);
    if (!ch || !rate) { snprintf(dv_aerr, sizeof dv_aerr, "the decoder reported %u channels at %u Hz", ch, rate); IMFSourceReader_Release(r); return 0; }
    dv_adec_t* d = calloc(1, sizeof *d);
    if (!d) dv_trap("out of memory", "audio");
    d->r = r; d->rate = (int)rate; d->ch = (int)ch; d->bits = (int)(bits ? bits : (isfloat ? 32 : 16)); d->isfloat = isfloat;
    PROPVARIANT pv; PropVariantInit(&pv);
    if (SUCCEEDED(IMFSourceReader_GetPresentationAttribute(r, (DWORD)MF_SOURCE_READER_MEDIASOURCE, &MF_PD_DURATION, &pv)) && pv.vt == VT_UI8)
        d->ms = (int64_t)(pv.uhVal.QuadPart / 10000);
    PropVariantClear(&pv);
    dv_adecs[h] = d;
    { char b[120]; snprintf(b, sizeof b, "open h=%lld rate=%d ch=%d bits=%d float=%d ms=%lld", (long long)h, d->rate, d->ch, d->bits, d->isfloat, (long long)d->ms); dv_alog(b, 0); }
    return h;
}

static dv_text dv_audio_error(void) { return dv_text_new(dv_aerr, (int64_t)strlen(dv_aerr)); }

static dv_text dv_audio_info_raw(int64_t h) {
    dv_adec_t* d = dv_adec_get(h);
    char b[80]; snprintf(b, sizeof b, "%d %d %lld", d->rate, d->ch, (long long)d->ms);
    return dv_text_new(b, (int64_t)strlen(b));
}

// decode one more piece into d->buf; false at the end of the stream or on an error
static int dv_adec_more(dv_adec_t* d) {
    if (d->eof) return 0;
    for (int tries = 0; tries < 64; tries++) {
        DWORD idx = 0, flags = 0; LONGLONG ts = 0; IMFSample* s = NULL;
        HRESULT hr = IMFSourceReader_ReadSample(d->r, (DWORD)MF_SOURCE_READER_FIRST_AUDIO_STREAM, 0, &idx, &flags, &ts, &s);
        if (FAILED(hr)) { dv_aset_err("read", hr); d->eof = 1; return 0; }
        if (flags & MF_SOURCE_READERF_ENDOFSTREAM) { if (s) IMFSample_Release(s); d->eof = 1; return 0; }
        if (!s) continue;   // a gap or a format note: ask again
        IMFMediaBuffer* mb = NULL;
        hr = IMFSample_ConvertToContiguousBuffer(s, &mb);
        IMFSample_Release(s);
        if (FAILED(hr)) { dv_aset_err("buffer", hr); d->eof = 1; return 0; }
        BYTE* p = NULL; DWORD len = 0;
        IMFMediaBuffer_Lock(mb, &p, NULL, &len);
        int64_t k = d->isfloat ? (int64_t)(len / 4) : (d->bits == 24 ? (int64_t)(len / 3) : (d->bits == 32 ? (int64_t)(len / 4) : (int64_t)(len / 2)));
        if (d->pos > 0 && d->pos == d->n) { d->pos = d->n = 0; }
        if (d->n + k > d->cap) {
            if (d->pos > 0) { memmove(d->buf, d->buf + d->pos, (size_t)(d->n - d->pos) * sizeof(float)); d->n -= d->pos; d->pos = 0; }
            if (d->n + k > d->cap) {
                int64_t nc = (d->n + k) * 2;
                float* nb = realloc(d->buf, (size_t)nc * sizeof(float));
                if (!nb) dv_trap("out of memory", "audio");
                d->buf = nb; d->cap = nc;
            }
        }
        float* o = d->buf + d->n;
        if (d->isfloat) memcpy(o, p, (size_t)k * 4);
        else if (d->bits == 24) for (int64_t i = 0; i < k; i++) { int32_t v = (int32_t)((uint32_t)p[3*i] << 8 | (uint32_t)p[3*i+1] << 16 | (uint32_t)p[3*i+2] << 24); o[i] = (float)v / 2147483648.0f; }
        else if (d->bits == 32) for (int64_t i = 0; i < k; i++) { int32_t v; memcpy(&v, p + 4*i, 4); o[i] = (float)v / 2147483648.0f; }
        else for (int64_t i = 0; i < k; i++) { int16_t v; memcpy(&v, p + 2*i, 2); o[i] = (float)v / 32768.0f; }
        d->n += k;
        IMFMediaBuffer_Unlock(mb);
        IMFMediaBuffer_Release(mb);
        return 1;
    }
    return 1;
}

static L_Float dv_audio_read(int64_t h, int64_t frames) {
    dv_adec_t* d = dv_adec_get(h);
    int64_t want = frames * d->ch;
    while (d->n - d->pos < want && dv_adec_more(d)) {}
    int64_t k = d->n - d->pos;
    if (k > want) k = want;
    k -= k % d->ch;
    L_Float r; r.n = r.cap = k;
    r.p = dv_alloc((size_t)(k ? k : 1) * sizeof(double));
    for (int64_t i = 0; i < k; i++) r.p[i] = (double)d->buf[d->pos + i];
    d->pos += k;
    return r;
}

static bool dv_audio_seek(int64_t h, int64_t ms) {
    dv_adec_t* d = dv_adec_get(h);
    PROPVARIANT pv; PropVariantInit(&pv);
    pv.vt = VT_I8; pv.hVal.QuadPart = (LONGLONG)ms * 10000;
    HRESULT hr = IMFSourceReader_SetCurrentPosition(d->r, &GUID_NULL, &pv);
    PropVariantClear(&pv);
    d->n = d->pos = 0; d->eof = 0;
    if (FAILED(hr)) { dv_aset_err("seek", hr); return false; }
    return true;
}

static void dv_audio_close(int64_t h) {
    dv_adec_t* d = dv_adec_get(h);
    IMFSourceReader_Release(d->r);
    free(d->buf); free(d);
    dv_adecs[h] = NULL;
}

// tags through the Windows property system (the same data Explorer shows)
static L_Text dv_audio_tags_raw(dv_text path) {
    dv_astart();
    L_Text out = {0};
    wchar_t* w = dv_wide(path.p, path.n);
    wchar_t full[1024];
    DWORD fl = GetFullPathNameW(w, 1024, full, NULL);
    free(w);
    if (!fl || fl >= 1024) { snprintf(dv_aerr, sizeof dv_aerr, "tags: path too long"); return out; }
    for (wchar_t* c = full; *c; c++) if (*c == L'/') *c = L'\\';
    IPropertyStore* ps = NULL;
    HRESULT hr = SHGetPropertyStoreFromParsingName(full, NULL, GPS_DEFAULT, &dv_a_iid_store, (void**)&ps);
    if (FAILED(hr) || !ps) { dv_aset_err("tags", hr); return out; }
    static const struct { const char* name; GUID fmt; DWORD pid; } keys[] = {
        {"title",  {0xF29F85E0, 0x4FF9, 0x1068, {0xAB, 0x91, 0x08, 0x00, 0x2B, 0x27, 0xB3, 0xD9}}, 2},
        {"artist", {0x56A3372E, 0xCE9C, 0x11D2, {0x9F, 0x0E, 0x00, 0x60, 0x97, 0xC6, 0x86, 0xF6}}, 2},
        {"album",  {0x56A3372E, 0xCE9C, 0x11D2, {0x9F, 0x0E, 0x00, 0x60, 0x97, 0xC6, 0x86, 0xF6}}, 4},
        {"year",   {0x56A3372E, 0xCE9C, 0x11D2, {0x9F, 0x0E, 0x00, 0x60, 0x97, 0xC6, 0x86, 0xF6}}, 5},
        {"track",  {0x56A3372E, 0xCE9C, 0x11D2, {0x9F, 0x0E, 0x00, 0x60, 0x97, 0xC6, 0x86, 0xF6}}, 7},
        {"genre",  {0x56A3372E, 0xCE9C, 0x11D2, {0x9F, 0x0E, 0x00, 0x60, 0x97, 0xC6, 0x86, 0xF6}}, 11},
    };
    for (int i = 0; i < (int)(sizeof keys / sizeof keys[0]); i++) {
        PROPERTYKEY k; k.fmtid = keys[i].fmt; k.pid = keys[i].pid;
        PROPVARIANT pv; PropVariantInit(&pv);
        if (SUCCEEDED(IPropertyStore_GetValue(ps, &k, &pv)) && pv.vt != VT_EMPTY) {
            wchar_t wb[512]; wb[0] = 0;
            if (SUCCEEDED(PropVariantToString(&pv, wb, 512)) && wb[0]) {
                char* s = dv_narrow(wb);
                char line[1200]; snprintf(line, sizeof line, "%s=%s", keys[i].name, s); free(s);
                for (char* c = line; *c; c++) if (*c == '\n' || *c == '\r') *c = ' ';
                L_Text_push(&out, dv_text_new(line, (int64_t)strlen(line)));
            }
        }
        PropVariantClear(&pv);
    }
    IPropertyStore_Release(ps);
    return out;
}

// ---- output
static IAudioClient* dv_aoc = NULL;
static IAudioRenderClient* dv_aor = NULL;
static IAudioClock* dv_aock = NULL;
static UINT32 dv_aobuf = 0;
static UINT64 dv_aofreq = 1;
static int dv_aoch = 2, dv_aorate = 44100, dv_aopaused = 0, dv_aonull = -1;
static double dv_aooff = 0;          // ms added to the device clock (set by flush)
// the silent clock for DOVOD_AUDIO_NULL: frames written, and when the device started counting
static int64_t dv_anwritten = 0, dv_anstart = 0, dv_anplayed_at_pause = 0;
static FILE* dv_adump = NULL;
static int64_t dv_adump_frames = 0;

static int dv_ais_null(void) {
    if (dv_aonull < 0) { const char* p = getenv("DOVOD_AUDIO_NULL"); dv_aonull = (p && *p && *p != '0') ? 1 : 0; }
    return dv_aonull;
}
static int64_t dv_anplayed(void) {   // frames the silent device has "played"
    if (dv_aopaused) return dv_anplayed_at_pause;
    int64_t p = dv_anplayed_at_pause + (dv_now_ms() - dv_anstart) * dv_aorate / 1000;
    return p < dv_anwritten ? p : dv_anwritten;
}
static void dv_adump_header(void) {
    if (!dv_adump) return;
    uint32_t data = (uint32_t)(dv_adump_frames * dv_aoch * 4);
    uint8_t h[44]; memcpy(h, "RIFF", 4); uint32_t v = 36 + data; memcpy(h + 4, &v, 4); memcpy(h + 8, "WAVEfmt ", 8);
    v = 16; memcpy(h + 16, &v, 4); uint16_t s = 3; memcpy(h + 20, &s, 2); s = (uint16_t)dv_aoch; memcpy(h + 22, &s, 2);
    v = (uint32_t)dv_aorate; memcpy(h + 24, &v, 4); v = (uint32_t)(dv_aorate * dv_aoch * 4); memcpy(h + 28, &v, 4);
    s = (uint16_t)(dv_aoch * 4); memcpy(h + 32, &s, 2); s = 32; memcpy(h + 34, &s, 2); memcpy(h + 36, "data", 4); memcpy(h + 40, &data, 4);
    long at = ftell(dv_adump); fseek(dv_adump, 0, SEEK_SET); fwrite(h, 1, 44, dv_adump); fseek(dv_adump, at, SEEK_SET); fflush(dv_adump);
}

static void dv_audio_out_close(void) {
    if (dv_aoc) IAudioClient_Stop(dv_aoc);
    if (dv_aock) { IAudioClock_Release(dv_aock); dv_aock = NULL; }
    if (dv_aor) { IAudioRenderClient_Release(dv_aor); dv_aor = NULL; }
    if (dv_aoc) { IAudioClient_Release(dv_aoc); dv_aoc = NULL; }
    if (dv_adump) { dv_adump_header(); fclose(dv_adump); dv_adump = NULL; }
    dv_aobuf = 0;
}

static bool dv_audio_out_open(int64_t rate, int64_t channels) {
    dv_astart();
    dv_audio_out_close();
    dv_aoch = (int)channels; dv_aorate = (int)rate; dv_aopaused = 0; dv_aooff = 0;
    const char* dp = getenv("DOVOD_AUDIO_DUMP");
    if (dp && *dp) { dv_adump = fopen(dp, "wb"); dv_adump_frames = 0; if (dv_adump) { uint8_t z[44] = {0}; fwrite(z, 1, 44, dv_adump); } }
    if (dv_ais_null()) {
        dv_aobuf = (UINT32)(rate * 400 / 1000);
        dv_anwritten = 0; dv_anplayed_at_pause = 0; dv_anstart = dv_now_ms();
        dv_alog("out open (null device)", 0);
        return true;
    }
    IMMDeviceEnumerator* en = NULL; IMMDevice* dev = NULL;
    HRESULT hr = CoCreateInstance(&dv_a_clsid_enum, NULL, CLSCTX_ALL, &dv_a_iid_enum, (void**)&en);
    if (FAILED(hr)) { dv_aset_err("device list", hr); return false; }
    hr = IMMDeviceEnumerator_GetDefaultAudioEndpoint(en, eRender, eConsole, &dev);
    IMMDeviceEnumerator_Release(en);
    if (FAILED(hr)) { dv_aset_err("default speakers", hr); return false; }
    hr = IMMDevice_Activate(dev, &dv_a_iid_client, CLSCTX_ALL, NULL, (void**)&dv_aoc);
    IMMDevice_Release(dev);
    if (FAILED(hr)) { dv_aset_err("activate", hr); dv_aoc = NULL; return false; }
    WAVEFORMATEXTENSIBLE f; memset(&f, 0, sizeof f);
    f.Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE; f.Format.nChannels = (WORD)channels; f.Format.nSamplesPerSec = (DWORD)rate;
    f.Format.wBitsPerSample = 32; f.Format.nBlockAlign = (WORD)(channels * 4); f.Format.nAvgBytesPerSec = (DWORD)(rate * channels * 4);
    f.Format.cbSize = 22; f.Samples.wValidBitsPerSample = 32;
    f.dwChannelMask = channels == 1 ? 0x4 : (channels == 2 ? 0x3 : 0);
    f.SubFormat = dv_a_float;
    // 0x80000000 AUTOCONVERTPCM | 0x08000000 SRC_DEFAULT_QUALITY: Windows converts our rate to the mixer's
    hr = IAudioClient_Initialize(dv_aoc, AUDCLNT_SHAREMODE_SHARED, 0x80000000 | 0x08000000, 4000000, 0, (WAVEFORMATEX*)&f, NULL);
    if (FAILED(hr)) {
        dv_alog("initialize with SRC_DEFAULT_QUALITY failed, retrying without", hr);
        hr = IAudioClient_Initialize(dv_aoc, AUDCLNT_SHAREMODE_SHARED, 0x80000000, 4000000, 0, (WAVEFORMATEX*)&f, NULL);
    }
    if (FAILED(hr)) { dv_aset_err("initialize", hr); dv_audio_out_close(); return false; }
    IAudioClient_GetBufferSize(dv_aoc, &dv_aobuf);
    hr = IAudioClient_GetService(dv_aoc, &dv_a_iid_render, (void**)&dv_aor);
    if (FAILED(hr)) { dv_aset_err("render client", hr); dv_audio_out_close(); return false; }
    if (SUCCEEDED(IAudioClient_GetService(dv_aoc, &dv_a_iid_clock, (void**)&dv_aock))) IAudioClock_GetFrequency(dv_aock, &dv_aofreq);
    else dv_aock = NULL;
    IAudioClient_Start(dv_aoc);
    { char b[100]; snprintf(b, sizeof b, "out open rate=%lld ch=%lld buffer=%u frames", (long long)rate, (long long)channels, dv_aobuf); dv_alog(b, 0); }
    return true;
}

static int64_t dv_audio_out_buffered(void) {
    if (dv_ais_null()) return dv_aobuf ? dv_anwritten - dv_anplayed() : 0;
    if (!dv_aoc) return 0;
    UINT32 pad = 0;
    if (FAILED(IAudioClient_GetCurrentPadding(dv_aoc, &pad))) return 0;
    return (int64_t)pad;
}
static int64_t dv_audio_out_free(void) {
    if (!dv_aobuf) return 0;
    int64_t f = (int64_t)dv_aobuf - dv_audio_out_buffered();
    return f < 0 ? 0 : f;
}

static bool dv_audio_out_write(L_Float xs) {
    if (!dv_aobuf) { snprintf(dv_aerr, sizeof dv_aerr, "the speakers are not open (audio_out_open)"); return false; }
    if (xs.n % dv_aoch) dv_trap("audio_out_write: the number of samples is not a multiple of the channel count", "audio");
    int64_t frames = xs.n / dv_aoch;
    if (frames == 0) return true;
    if (frames > dv_audio_out_free()) return false;
    if (dv_adump) {
        for (int64_t i = 0; i < xs.n; i++) { double v = xs.p[i]; float f = (float)(v > 1.0 ? 1.0 : (v < -1.0 ? -1.0 : v)); fwrite(&f, 4, 1, dv_adump); }
        dv_adump_frames += frames; dv_adump_header();
    }
    if (dv_ais_null()) { dv_anwritten += frames; return true; }
    BYTE* p = NULL;
    HRESULT hr = IAudioRenderClient_GetBuffer(dv_aor, (UINT32)frames, &p);
    if (FAILED(hr)) { dv_aset_err("get buffer", hr); return false; }
    float* o = (float*)p;
    for (int64_t i = 0; i < xs.n; i++) { double v = xs.p[i]; o[i] = (float)(v > 1.0 ? 1.0 : (v < -1.0 ? -1.0 : v)); }
    IAudioRenderClient_ReleaseBuffer(dv_aor, (UINT32)frames, 0);
    return true;
}

static int64_t dv_audio_out_pos(void) {
    if (dv_ais_null()) return (int64_t)(dv_aooff + (double)dv_anplayed() * 1000.0 / dv_aorate);
    if (!dv_aock) return (int64_t)dv_aooff;
    UINT64 pos = 0;
    if (FAILED(IAudioClock_GetPosition(dv_aock, &pos, NULL))) return (int64_t)dv_aooff;
    return (int64_t)(dv_aooff + (double)pos * 1000.0 / (double)dv_aofreq);
}

static void dv_audio_out_flush(int64_t ms) {
    dv_aooff = (double)ms;
    if (dv_ais_null()) { dv_anwritten = 0; dv_anplayed_at_pause = 0; dv_anstart = dv_now_ms(); return; }
    if (!dv_aoc) return;
    IAudioClient_Stop(dv_aoc);
    IAudioClient_Reset(dv_aoc);
    if (!dv_aopaused) IAudioClient_Start(dv_aoc);
}

static void dv_audio_out_pause(bool on) {
    if ((int)on == dv_aopaused) return;
    if (dv_ais_null()) {
        if (on) { dv_anplayed_at_pause = dv_anplayed(); dv_aopaused = 1; }
        else { dv_aopaused = 0; dv_anstart = dv_now_ms(); }
        return;
    }
    dv_aopaused = on ? 1 : 0;
    if (!dv_aoc) return;
    if (on) IAudioClient_Stop(dv_aoc); else IAudioClient_Start(dv_aoc);
}

static int64_t dv_audio_out_latency(void) { return dv_aorate ? (int64_t)dv_aobuf * 1000 / dv_aorate : 0; }
#endif
