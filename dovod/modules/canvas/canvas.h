// Module `canvas`, native side (Windows only; other targets get trapping stubs).
// One window. The program sends the whole picture (8 numbers per command + a list of texts); we draw it
// into an off-screen bitmap with GDI and copy it to the window, so repainting never asks the program.
// Events go into a queue as Text and come out one per `canvas_event_raw` call, which pumps the window
// for at most the given time. Logical pixels × zoom = screen pixels.

#ifdef _WIN32
#include <commdlg.h>
#include <shlobj.h>

#define DV_CQ 512
static dv_text dv_cq[DV_CQ];
static int dv_cq_head = 0, dv_cq_len = 0;
static HWND dv_cwin = NULL;
static HDC dv_cmem = NULL;
static HBITMAP dv_cbmp = NULL, dv_cbmp_old = NULL;
static int dv_cbw = 0, dv_cbh = 0;          // back buffer, screen pixels
static int dv_clw = 100, dv_clh = 100;      // drawing area, logical pixels
static int dv_czoom = 200;                  // percent
static int64_t* dv_cops = NULL; static int64_t dv_cops_n = 0;      // the last picture
static wchar_t** dv_ctexts = NULL; static int64_t dv_ctexts_n = 0;
static int dv_cin_size = 0;                 // we are resizing the window ourselves

static void dv_cpush(const char* s, int64_t n) {
    // a move right after a move replaces it: the program wants where the mouse is, not where it was
    if (n >= 5 && memcmp(s, "move ", 5) == 0 && dv_cq_len > 0) {
        dv_text* last = &dv_cq[(dv_cq_head + dv_cq_len - 1) % DV_CQ];
        if (last->n >= 5 && memcmp(last->p, "move ", 5) == 0) { dv_text_free(*last); *last = dv_text_new(s, n); return; }
    }
    if (dv_cq_len == DV_CQ) return;
    dv_cq[(dv_cq_head + dv_cq_len) % DV_CQ] = dv_text_new(s, n);
    dv_cq_len++;
}
static void dv_cpushf(const char* fmt, int a, int b, int c) {
    char t[64]; int k = snprintf(t, sizeof t, fmt, a, b, c); dv_cpush(t, k);
}
static int dv_cl(int screen) { return (int)((int64_t)screen * 100 / dv_czoom); }     // screen -> logical
static int dv_cs(int64_t logical) { return (int)(logical * dv_czoom / 100); }       // logical -> screen

static const char* dv_ckey(WPARAM k) {
    static char b[8];
    switch (k) {
        case VK_SPACE: return "SPACE"; case VK_LEFT: return "LEFT"; case VK_RIGHT: return "RIGHT";
        case VK_UP: return "UP"; case VK_DOWN: return "DOWN"; case VK_PRIOR: return "PGUP"; case VK_NEXT: return "PGDN";
        case VK_HOME: return "HOME"; case VK_END: return "END"; case VK_ESCAPE: return "ESC"; case VK_RETURN: return "ENTER";
        case VK_DELETE: return "DEL"; case VK_BACK: return "BACKSPACE"; case VK_TAB: return "TAB";
        case VK_OEM_PLUS: case VK_ADD: return "+"; case VK_OEM_MINUS: case VK_SUBTRACT: return "-";
        case VK_OEM_COMMA: return ","; case VK_OEM_PERIOD: return "."; case VK_OEM_2: return "/";
        case VK_OEM_4: return "["; case VK_OEM_6: return "]";
    }
    if (k >= VK_F1 && k <= VK_F12) { snprintf(b, sizeof b, "F%d", (int)(k - VK_F1 + 1)); return b; }
    if ((k >= 'A' && k <= 'Z') || (k >= '0' && k <= '9')) { b[0] = (char)k; b[1] = 0; return b; }
    if (k >= VK_NUMPAD0 && k <= VK_NUMPAD9) { b[0] = (char)('0' + (k - VK_NUMPAD0)); b[1] = 0; return b; }
    return NULL;
}

static HFONT dv_cfont(int size, int flags) {
    static HFONT cache[64]; static int csize[64], cflags[64], czoom[64], n = 0;
    int px = dv_cs(size); if (px < 6) px = 6;
    for (int i = 0; i < n; i++) if (csize[i] == size && cflags[i] == flags && czoom[i] == dv_czoom) return cache[i];
    HFONT f = CreateFontW(-px, 0, 0, 0, (flags & 1) ? FW_BOLD : FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0,
                          CLEARTYPE_QUALITY, 0, (flags & 8) ? L"Consolas" : L"Segoe UI");
    if (n == 64) { DeleteObject(cache[0]); memmove(cache, cache + 1, 63 * sizeof cache[0]); memmove(csize, csize + 1, 63 * sizeof csize[0]);
                   memmove(cflags, cflags + 1, 63 * sizeof cflags[0]); memmove(czoom, czoom + 1, 63 * sizeof czoom[0]); n = 63; }
    cache[n] = f; csize[n] = size; cflags[n] = flags; czoom[n] = dv_czoom; n++;
    return f;
}
static COLORREF dv_crgb(int64_t c) { return RGB((c >> 16) & 255, (c >> 8) & 255, c & 255); }

static void dv_crender(void) {
    if (!dv_cmem) return;
    RECT all = {0, 0, dv_cbw, dv_cbh};
    HBRUSH bk = CreateSolidBrush(RGB(0, 0, 0)); FillRect(dv_cmem, &all, bk); DeleteObject(bk);
    SetBkMode(dv_cmem, TRANSPARENT);
    for (int64_t i = 0; i + 8 <= dv_cops_n; i += 8) {
        int64_t* o = dv_cops + i;
        int x = dv_cs(o[1]), y = dv_cs(o[2]);
        switch (o[0]) {
            case 1: { RECT r = {x, y, dv_cs(o[1] + o[3]), dv_cs(o[2] + o[4])}; HBRUSH b = CreateSolidBrush(dv_crgb(o[5])); FillRect(dv_cmem, &r, b); DeleteObject(b); break; }
            case 2: { RECT r = {x, y, dv_cs(o[1] + o[3]), dv_cs(o[2] + o[4])}; HBRUSH b = CreateSolidBrush(dv_crgb(o[5])); FrameRect(dv_cmem, &r, b); DeleteObject(b); break; }
            case 3: {
                int w = dv_czoom / 100; if (w < 1) w = 1;
                HPEN p = CreatePen(PS_SOLID, w, dv_crgb(o[5])); HGDIOBJ old = SelectObject(dv_cmem, p);
                MoveToEx(dv_cmem, x, y, NULL); LineTo(dv_cmem, dv_cs(o[3]), dv_cs(o[4]));
                SelectObject(dv_cmem, old); DeleteObject(p); break;
            }
            case 5: {
                TRIVERTEX v[2]; GRADIENT_RECT g = {0, 1};
                v[0].x = x; v[0].y = y; v[0].Red = (COLOR16)(((o[5] >> 16) & 255) << 8); v[0].Green = (COLOR16)(((o[5] >> 8) & 255) << 8); v[0].Blue = (COLOR16)((o[5] & 255) << 8); v[0].Alpha = 0;
                v[1].x = dv_cs(o[1] + o[3]); v[1].y = dv_cs(o[2] + o[4]); v[1].Red = (COLOR16)(((o[6] >> 16) & 255) << 8); v[1].Green = (COLOR16)(((o[6] >> 8) & 255) << 8); v[1].Blue = (COLOR16)((o[6] & 255) << 8); v[1].Alpha = 0;
                GradientFill(dv_cmem, v, 2, &g, 1, GRADIENT_FILL_RECT_V); break;
            }
            case 4: {
                int64_t ti = o[7]; if (ti < 0 || ti >= dv_ctexts_n) break;
                int size = (int)(o[6] & 255), flags = (int)(o[6] >> 8);
                HGDIOBJ old = SelectObject(dv_cmem, dv_cfont(size, flags));
                SetTextColor(dv_cmem, dv_crgb(o[5]));
                RECT r = {x, y, dv_cs(o[1] + o[3]), dv_cs(o[2] + o[4])};
                UINT how = DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | ((flags & 16) ? 0 : DT_END_ELLIPSIS) | ((flags & 2) ? DT_CENTER : ((flags & 4) ? DT_RIGHT : DT_LEFT));
                DrawTextW(dv_cmem, dv_ctexts[ti], -1, &r, how);
                SelectObject(dv_cmem, old); break;
            }
        }
    }
}

static void dv_cbackbuffer(void) {
    RECT rc; GetClientRect(dv_cwin, &rc);
    int w = rc.right > 0 ? rc.right : 1, h = rc.bottom > 0 ? rc.bottom : 1;
    if (dv_cmem && w == dv_cbw && h == dv_cbh) return;
    HDC wdc = GetDC(dv_cwin);
    if (!dv_cmem) dv_cmem = CreateCompatibleDC(wdc);
    if (dv_cbmp) { SelectObject(dv_cmem, dv_cbmp_old); DeleteObject(dv_cbmp); }
    // a DIB section: drawing happens in our memory (fast everywhere, and under wine it does not
    // turn every rectangle into a request to the X server)
    BITMAPINFO bi = {0};
    bi.bmiHeader.biSize = sizeof bi.bmiHeader; bi.bmiHeader.biWidth = w; bi.bmiHeader.biHeight = -h;
    bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
    void* bits = NULL;
    dv_cbmp = CreateDIBSection(wdc, &bi, DIB_RGB_COLORS, &bits, NULL, 0);
    if (!dv_cbmp) dv_cbmp = CreateCompatibleBitmap(wdc, w, h);
    dv_cbmp_old = SelectObject(dv_cmem, dv_cbmp);
    ReleaseDC(dv_cwin, wdc);
    dv_cbw = w; dv_cbh = h;
    dv_crender();
}

static void dv_cfit(void) {   // make the window's drawing area match logical size × zoom
    RECT r = {0, 0, dv_cs(dv_clw), dv_cs(dv_clh)};
    DWORD st = (DWORD)GetWindowLongW(dv_cwin, GWL_STYLE), ex = (DWORD)GetWindowLongW(dv_cwin, GWL_EXSTYLE);
    AdjustWindowRectEx(&r, st, FALSE, ex);
    dv_cin_size = 1;
    SetWindowPos(dv_cwin, NULL, 0, 0, r.right - r.left, r.bottom - r.top, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
    dv_cin_size = 0;
    dv_cbackbuffer();
}

static LRESULT CALLBACK dv_cproc(HWND h, UINT m, WPARAM w, LPARAM l) {
    switch (m) {
        case WM_PAINT: {
            PAINTSTRUCT ps; HDC dc = BeginPaint(h, &ps);
            if (dv_cmem) BitBlt(dc, 0, 0, dv_cbw, dv_cbh, dv_cmem, 0, 0, SRCCOPY);
            EndPaint(h, &ps); return 0;
        }
        case WM_ERASEBKGND: return 1;
        case WM_SIZE: {
            if (w == SIZE_MINIMIZED) return 0;
            dv_cbackbuffer();
            if (!dv_cin_size) {
                int lw = dv_cl(LOWORD(l)), lh = dv_cl(HIWORD(l));
                if (lw > 0 && lh > 0 && (lw != dv_clw || lh != dv_clh)) { dv_clw = lw; dv_clh = lh; dv_cpushf("size %d %d", lw, lh, 0); }
            }
            return 0;
        }
        case WM_LBUTTONDOWN: case WM_RBUTTONDOWN:
            SetCapture(h); SetFocus(h);
            dv_cpushf("down %d %d %d", dv_cl((short)LOWORD(l)), dv_cl((short)HIWORD(l)), m == WM_RBUTTONDOWN); return 0;
        case WM_LBUTTONUP: case WM_RBUTTONUP:
            ReleaseCapture(); dv_cpushf("up %d %d", dv_cl((short)LOWORD(l)), dv_cl((short)HIWORD(l)), 0); return 0;
        case WM_LBUTTONDBLCLK:
            dv_cpushf("down %d %d %d", dv_cl((short)LOWORD(l)), dv_cl((short)HIWORD(l)), 0);
            dv_cpushf("dbl %d %d", dv_cl((short)LOWORD(l)), dv_cl((short)HIWORD(l)), 0); SetCapture(h); return 0;
        case WM_MOUSEMOVE: dv_cpushf("move %d %d", dv_cl((short)LOWORD(l)), dv_cl((short)HIWORD(l)), 0); return 0;
        case WM_MOUSEWHEEL: {
            POINT p = {(short)LOWORD(l), (short)HIWORD(l)}; ScreenToClient(h, &p);
            dv_cpushf("wheel %d %d %d", dv_cl(p.x), dv_cl(p.y), GET_WHEEL_DELTA_WPARAM(w) > 0); return 0;
        }
        case WM_KEYDOWN: case WM_SYSKEYDOWN: {
            const char* k = dv_ckey(w);
            if (!k) break;
            char b[48];
            snprintf(b, sizeof b, "key %s%s%s%s", (GetKeyState(VK_CONTROL) & 0x8000) ? "ctrl+" : "",
                     (GetKeyState(VK_MENU) & 0x8000) ? "alt+" : "", (GetKeyState(VK_SHIFT) & 0x8000) ? "shift+" : "", k);
            dv_cpush(b, (int64_t)strlen(b));
            if (m == WM_SYSKEYDOWN && w != VK_F4) return 0;
            break;
        }
        case WM_DROPFILES: {
            HDROP d = (HDROP)w; UINT n = DragQueryFileW(d, 0xFFFFFFFF, NULL, 0);
            dv_buf b = {0}; dv_buf_put(&b, "drop ", 5);
            for (UINT i = 0; i < n; i++) {
                wchar_t p[1024]; DragQueryFileW(d, i, p, 1024);
                char* s = dv_narrow(p); for (char* c = s; *c; c++) if (*c == '\\') *c = '/';
                if (i) dv_buf_put(&b, "\n", 1);
                dv_buf_put(&b, s, strlen(s)); free(s);
            }
            DragFinish(d);
            dv_text t = dv_buf_take(&b); dv_cpush(t.p, t.n); dv_text_free(t);
            SetForegroundWindow(h);
            return 0;
        }
        case WM_CLOSE: dv_cpush("closed", 6); return 0;
    }
    return DefWindowProcW(h, m, w, l);
}

static bool dv_canvas_open(dv_text title, int64_t w, int64_t h) {
    if (dv_cwin) { dv_clw = (int)w; dv_clh = (int)h; dv_cfit(); return true; }
    SetProcessDPIAware();
    HDC sdc = GetDC(NULL); int dpi = sdc ? GetDeviceCaps(sdc, LOGPIXELSY) : 96; if (sdc) ReleaseDC(NULL, sdc);
    dv_czoom = 2 * dpi * 100 / 96;
    const char* z = getenv("DOVOD_CANVAS_ZOOM"); if (z && atoi(z) >= 50) dv_czoom = atoi(z);
    dv_clw = (int)w; dv_clh = (int)h;
    HINSTANCE hi = GetModuleHandleW(NULL);
    WNDCLASSW wc = {0};
    wc.style = CS_DBLCLKS; wc.lpfnWndProc = dv_cproc; wc.hInstance = hi; wc.lpszClassName = L"DovodCanvas";
    wc.hCursor = LoadCursor(NULL, IDC_ARROW); wc.hIcon = LoadIcon(NULL, IDI_APPLICATION);
    RegisterClassW(&wc);
    wchar_t* t = dv_wide(title.p, title.n);
    DWORD st = WS_OVERLAPPEDWINDOW & ~WS_MAXIMIZEBOX;
    RECT r = {0, 0, dv_cs(w), dv_cs(h)}; AdjustWindowRectEx(&r, st, FALSE, WS_EX_ACCEPTFILES);
    int sw = GetSystemMetrics(SM_CXSCREEN), sh = GetSystemMetrics(SM_CYSCREEN);
    int ww = r.right - r.left, wh = r.bottom - r.top;
    dv_cwin = CreateWindowExW(WS_EX_ACCEPTFILES, L"DovodCanvas", t, st, (sw - ww) / 2, (sh - wh) / 3, ww, wh, NULL, NULL, hi, NULL);
    free(t);
    if (!dv_cwin) return false;
    DragAcceptFiles(dv_cwin, TRUE);
    dv_cbackbuffer();
    ShowWindow(dv_cwin, SW_SHOW); UpdateWindow(dv_cwin); SetForegroundWindow(dv_cwin); SetFocus(dv_cwin);
    return true;
}

static void dv_canvas_resize(int64_t w, int64_t h) { dv_clw = (int)w; dv_clh = (int)h; if (dv_cwin) dv_cfit(); }
static void dv_canvas_zoom(int64_t pct) { dv_czoom = (int)pct; if (dv_cwin) { dv_cfit(); dv_crender(); InvalidateRect(dv_cwin, NULL, FALSE); } }
static int64_t dv_canvas_zoom_now(void) { return dv_czoom; }
static void dv_canvas_title(dv_text text) { if (!dv_cwin) return; wchar_t* t = dv_wide(text.p, text.n); SetWindowTextW(dv_cwin, t); free(t); }

static void dv_canvas_draw_raw(L_Int ops, L_Text texts) {
    if (!dv_cwin) dv_trap("canvas_show before canvas_open", "canvas");
    free(dv_cops);
    dv_cops = malloc((size_t)(ops.n ? ops.n : 1) * sizeof(int64_t));
    if (!dv_cops) dv_trap("out of memory", "canvas");
    memcpy(dv_cops, ops.p, (size_t)ops.n * sizeof(int64_t)); dv_cops_n = ops.n;
    for (int64_t i = 0; i < dv_ctexts_n; i++) free(dv_ctexts[i]);
    free(dv_ctexts);
    dv_ctexts = malloc((size_t)(texts.n ? texts.n : 1) * sizeof(wchar_t*));
    if (!dv_ctexts) dv_trap("out of memory", "canvas");
    for (int64_t i = 0; i < texts.n; i++) dv_ctexts[i] = dv_wide(texts.p[i].p, texts.p[i].n);
    dv_ctexts_n = texts.n;
    dv_crender();
    InvalidateRect(dv_cwin, NULL, FALSE);
    UpdateWindow(dv_cwin);
}

static dv_text dv_canvas_event_raw(int64_t wait_ms) {
    MSG msg;
    while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    if (dv_cq_len == 0 && wait_ms > 0) {
        MsgWaitForMultipleObjects(0, NULL, FALSE, (DWORD)wait_ms, QS_ALLINPUT);
        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    }
    if (dv_cq_len == 0) return dv_text_new("tick", 4);
    dv_text e = dv_cq[dv_cq_head];
    dv_cq_head = (dv_cq_head + 1) % DV_CQ; dv_cq_len--;
    return e;
}

static int64_t dv_canvas_text_width(dv_text text, int64_t size, int64_t flags) {
    HDC dc = dv_cmem ? dv_cmem : GetDC(NULL);
    HGDIOBJ old = SelectObject(dc, dv_cfont((int)size, (int)flags));
    wchar_t* t = dv_wide(text.p, text.n);
    SIZE s = {0, 0}; GetTextExtentPoint32W(dc, t, (int)wcslen(t), &s);
    free(t);
    SelectObject(dc, old);
    if (!dv_cmem) ReleaseDC(NULL, dc);
    return dv_cl(s.cx) + 1;
}

// filter: "Sound files|*.mp3;*.flac|All files|*.*" (pairs separated by |)
static L_Text dv_canvas_pick(bool many, dv_text filter) {
    L_Text out = {0};
    wchar_t* f = dv_wide(filter.p, filter.n);
    size_t fl = wcslen(f);
    wchar_t* ff = calloc(fl + 2, sizeof(wchar_t));
    for (size_t i = 0; i < fl; i++) ff[i] = f[i] == L'|' ? 0 : f[i];
    free(f);
    wchar_t* buf = calloc(65536, sizeof(wchar_t));
    OPENFILENAMEW o = {0};
    o.lStructSize = sizeof o; o.hwndOwner = dv_cwin; o.lpstrFilter = ff; o.lpstrFile = buf; o.nMaxFile = 65536;
    o.Flags = OFN_FILEMUSTEXIST | OFN_EXPLORER | OFN_HIDEREADONLY | (many ? OFN_ALLOWMULTISELECT : 0);
    if (GetOpenFileNameW(&o)) {
        wchar_t* first = buf; wchar_t* next = buf + wcslen(buf) + 1;
        if (!many || !*next) {
            char* s = dv_narrow(first); for (char* c = s; *c; c++) if (*c == '\\') *c = '/';
            L_Text_push(&out, dv_text_new(s, (int64_t)strlen(s))); free(s);
        } else {
            while (*next) {
                size_t need = wcslen(first) + wcslen(next) + 2;
                wchar_t* full = calloc(need, sizeof(wchar_t));
                wcscpy(full, first); wcscat(full, L"\\"); wcscat(full, next);
                char* s = dv_narrow(full); for (char* c = s; *c; c++) if (*c == '\\') *c = '/';
                L_Text_push(&out, dv_text_new(s, (int64_t)strlen(s))); free(s); free(full);
                next += wcslen(next) + 1;
            }
        }
    }
    free(buf); free(ff);
    return out;
}

static O_Text dv_canvas_pick_folder(void) {
    O_Text r = {0};
    BROWSEINFOW bi = {0};
    bi.hwndOwner = dv_cwin; bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE;
    CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    LPITEMIDLIST id = SHBrowseForFolderW(&bi);
    if (id) {
        wchar_t p[MAX_PATH];
        if (SHGetPathFromIDListW(id, p)) {
            char* s = dv_narrow(p); for (char* c = s; *c; c++) if (*c == '\\') *c = '/';
            r.has = true; r.v = dv_text_new(s, (int64_t)strlen(s)); free(s);
        }
        CoTaskMemFree(id);
    }
    return r;
}

static O_Text dv_canvas_pick_save(dv_text name, dv_text filter) {
    O_Text r = {0};
    wchar_t* f = dv_wide(filter.p, filter.n);
    size_t fl = wcslen(f);
    wchar_t* ff = calloc(fl + 2, sizeof(wchar_t));
    for (size_t i = 0; i < fl; i++) ff[i] = f[i] == L'|' ? 0 : f[i];
    free(f);
    wchar_t buf[1024] = {0};
    wchar_t* n = dv_wide(name.p, name.n); wcsncpy(buf, n, 1023); free(n);
    OPENFILENAMEW o = {0};
    o.lStructSize = sizeof o; o.hwndOwner = dv_cwin; o.lpstrFilter = ff; o.lpstrFile = buf; o.nMaxFile = 1024;
    o.Flags = OFN_OVERWRITEPROMPT | OFN_EXPLORER | OFN_HIDEREADONLY;
    if (GetSaveFileNameW(&o)) {
        char* s = dv_narrow(buf); for (char* c = s; *c; c++) if (*c == '\\') *c = '/';
        r.has = true; r.v = dv_text_new(s, (int64_t)strlen(s)); free(s);
    }
    free(ff);
    return r;
}

static void dv_canvas_close(void) { if (dv_cwin) { DestroyWindow(dv_cwin); dv_cwin = NULL; } }
#else
// ---- Linux (any POSIX with X11, or none): the picture is drawn by our own code into memory, so it looks the
// same on every machine and needs no library. The window speaks the X11 protocol on its socket itself (an X
// server or XWayland is on every Linux desktop). DOVOD_CANVAS_PNG=file.png: no window — every picture is written
// to that PNG instead; DOVOD_CANVAS_EVENTS=file: its lines are the events (e.g. "down 10 20 0", "key A"),
// one per canvas_event_raw call, then "closed" — so a canvas program can be tested on a machine with no screen.
#include <sys/socket.h>
#include <sys/un.h>
#include <poll.h>
#include <unistd.h>
#include <errno.h>
#include <stddef.h>
#include "canvas_font.h"

static void dv_canvas_resize(int64_t w, int64_t h);

#define DV_CQ 512
static dv_text dv_cq[DV_CQ];
static int dv_cq_head = 0, dv_cq_len = 0;
static int dv_cmode = 0;                    // 0 closed, 1 X11 window, 2 PNG file
static int dv_cbw = 0, dv_cbh = 0;          // frame buffer, screen pixels
static uint32_t* dv_cfb = NULL;             // 0x00RRGGBB
static int dv_clw = 100, dv_clh = 100;      // drawing area, logical pixels
static int dv_czoom = 200;                  // percent
static int64_t* dv_cops = NULL; static int64_t dv_cops_n = 0;      // the last picture
static char** dv_ctexts = NULL; static int64_t* dv_ctexts_len = NULL; static int64_t dv_ctexts_n = 0;
static char* dv_cpng_path = NULL;
static char* dv_cev = NULL; static size_t dv_cev_at = 0, dv_cev_n = 0; static int dv_cev_on = 0;

static void dv_cpush(const char* s, int64_t n) {
    if (n >= 5 && memcmp(s, "move ", 5) == 0 && dv_cq_len > 0) {
        dv_text* last = &dv_cq[(dv_cq_head + dv_cq_len - 1) % DV_CQ];
        if (last->n >= 5 && memcmp(last->p, "move ", 5) == 0) { dv_text_free(*last); *last = dv_text_new(s, n); return; }
    }
    if (dv_cq_len == DV_CQ) return;
    dv_cq[(dv_cq_head + dv_cq_len) % DV_CQ] = dv_text_new(s, n);
    dv_cq_len++;
}
static void dv_cpushf(const char* fmt, int a, int b, int c) {
    char t[64]; int k = snprintf(t, sizeof t, fmt, a, b, c); dv_cpush(t, k);
}
static int dv_cl(int screen) { return (int)((int64_t)screen * 100 / dv_czoom); }     // screen -> logical
static int dv_cs(int64_t logical) { return (int)(logical * dv_czoom / 100); }       // logical -> screen

// ---- pixels
static void dv_cfill(int x0, int y0, int x1, int y1, uint32_t c) {
    if (x0 < 0) x0 = 0; if (y0 < 0) y0 = 0; if (x1 > dv_cbw) x1 = dv_cbw; if (y1 > dv_cbh) y1 = dv_cbh;
    for (int y = y0; y < y1; y++) { uint32_t* r = dv_cfb + (size_t)y * dv_cbw; for (int x = x0; x < x1; x++) r[x] = c; }
}
static void dv_cblend(int x, int y, uint32_t c, int a) {     // a: 0..255 of colour c over the pixel
    if (x < 0 || y < 0 || x >= dv_cbw || y >= dv_cbh || a <= 0) return;
    uint32_t* p = dv_cfb + (size_t)y * dv_cbw + x;
    if (a >= 255) { *p = c; return; }
    uint32_t d = *p; int out = 0;
    for (int sh = 0; sh <= 16; sh += 8) {
        int dc = (int)((d >> sh) & 255), sc = (int)((c >> sh) & 255);
        out |= ((dc + (sc - dc) * a / 255) & 255) << sh;
    }
    *p = (uint32_t)out;
}
static void dv_cline(int x0, int y0, int x1, int y1, int w, uint32_t c) {   // like a GDI pen: the end point is not drawn
    int dx = abs(x1 - x0), dy = -abs(y1 - y0), sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1, e = dx + dy, h = w / 2;
    while (!(x0 == x1 && y0 == y1)) {
        dv_cfill(x0 - h, y0 - h, x0 - h + w, y0 - h + w, c);
        int e2 = 2 * e;
        if (e2 >= dy) { e += dy; x0 += sx; }
        if (e2 <= dx) { e += dx; y0 += sy; }
    }
}

// ---- letters: outlines from canvas_font.h, filled by signed-area accumulation (any size, smooth edges)
static int dv_cglyph(const dv_font* f, int32_t cp) {
    int lo = 0, hi = f->n - 1;
    while (lo <= hi) { int m = (lo + hi) / 2; int32_t c = f->g[4 * m]; if (c == cp) return m; if (c < cp) lo = m + 1; else hi = m - 1; }
    return -1;
}
static const dv_font* dv_cface(int flags, int32_t cp, int* gi) {   // mono when asked and present, else sans, else U+FFFD
    if (flags & 8) { *gi = dv_cglyph(&dv_font_mono, cp); if (*gi >= 0) return &dv_font_mono; }
    *gi = dv_cglyph(&dv_font_sans, cp); if (*gi >= 0) return &dv_font_sans;
    *gi = dv_cglyph(&dv_font_sans, 0xFFFD); if (*gi < 0) *gi = dv_cglyph(&dv_font_sans, '?');
    return &dv_font_sans;
}
static void dv_cacc(float* a, int w, int h, float x0, float y0, float x1, float y1) {
    if (y0 == y1) return;
    float dir = 1.0f;
    if (y0 > y1) { dir = -1.0f; float t = x0; x0 = x1; x1 = t; t = y0; y0 = y1; y1 = t; }
    float dxdy = (x1 - x0) / (y1 - y0), x = x0;
    if (y0 < 0) { x -= y0 * dxdy; y0 = 0; }
    if (y1 > h) y1 = (float)h;
    for (int y = (int)y0; y < h && (float)y < y1; y++) {
        float* row = a + (size_t)y * w;
        float dy = fminf((float)(y + 1), y1) - fmaxf((float)y, y0), xn = x + dxdy * dy, d = dy * dir;
        float xa = x < xn ? x : xn, xb = x < xn ? xn : x;
        float xaf = floorf(xa); int xai = (int)xaf; float xbc = ceilf(xb); int xbi = (int)xbc;
        if (xai < 0) xai = 0;
        if (xbi > w - 1) xbi = w - 1;
        if (xbi <= xai + 1) {
            float xm = 0.5f * (x + xn) - xaf;
            row[xai] += d - d * xm; if (xai + 1 < w) row[xai + 1] += d * xm;
        } else {
            float s = 1.0f / (xb - xa), x0f = xa - xaf, a0 = 0.5f * s * (1 - x0f) * (1 - x0f);
            float x1f = xb - xbc + 1, am = 0.5f * s * x1f * x1f;
            row[xai] += d * a0;
            if (xbi == xai + 2) row[xai + 1] += d * (1 - a0 - am);
            else {
                float a1 = s * (1.5f - x0f);
                row[xai + 1] += d * (a1 - a0);
                for (int xi = xai + 2; xi < xbi - 1; xi++) row[xi] += d * s;
                float a2 = a1 + (float)(xbi - xai - 3) * s;
                row[xbi - 1] += d * (1 - a2 - am);
            }
            row[xbi] += d * am;
        }
        x = xn;
    }
}
typedef struct { const dv_font* f; int gi, px, bold, frac; int w, h, ox, oy; uint8_t* a; } dv_cgl;
#define DV_CGC 1024
static dv_cgl dv_cgc[DV_CGC];
static const dv_cgl* dv_cglyph_bits(const dv_font* f, int gi, int px, int bold, int frac) {
    unsigned hsh = ((unsigned)gi * 2654435761u) ^ ((unsigned)px * 40503u) ^ ((unsigned)bold << 7) ^ ((unsigned)frac << 9) ^ (f == &dv_font_mono ? 0x5bd1e995u : 0);
    dv_cgl* e = &dv_cgc[hsh % DV_CGC];
    if (e->a && e->f == f && e->gi == gi && e->px == px && e->bold == bold && e->frac == frac) return e;
    free(e->a); memset(e, 0, sizeof *e);
    e->f = f; e->gi = gi; e->px = px; e->bold = bold; e->frac = frac;
    const int16_t* o = f->ops + f->g[4 * gi + 2]; int n = f->g[4 * gi + 3];
    float sc = (float)px / (float)f->units, fx = (float)frac / 4.0f, ob = bold ? fmaxf(1.0f, (float)px / 16.0f) : 0.0f;
    float minx = 1e9f, miny = 1e9f, maxx = -1e9f, maxy = -1e9f;
    for (int i = 0; i < n;) {
        int op = o[i++], k = op == 1 || op == 2 ? 1 : op == 3 ? 2 : 0;
        for (int j = 0; j < k; j++, i += 2) {
            float X = o[i] * sc, Y = -o[i + 1] * sc;
            if (X < minx) minx = X; if (X > maxx) maxx = X; if (Y < miny) miny = Y; if (Y > maxy) maxy = Y;
        }
    }
    if (minx > maxx) return e;   // a space: nothing to draw
    e->ox = (int)floorf(minx + fx) - 1; e->oy = (int)floorf(miny) - 1;
    e->w = (int)ceilf(maxx + fx + ob) - e->ox + 3; e->h = (int)ceilf(maxy) - e->oy + 2;
    float* acc = calloc((size_t)e->w * e->h + 1, sizeof(float));
    for (int pass = 0; pass < (bold ? 2 : 1); pass++) {
        float dx = fx - (float)e->ox + (pass ? ob : 0.0f), dy = -(float)e->oy;
        float cx = 0, cy = 0, sx = 0, sy = 0;
        for (int i = 0; i < n;) {
            int op = o[i++];
            if (op == 1) { if (cx != sx || cy != sy) dv_cacc(acc, e->w, e->h, cx, cy, sx, sy);
                           cx = sx = o[i] * sc + dx; cy = sy = -o[i + 1] * sc + dy; i += 2; }
            else if (op == 2) { float X = o[i] * sc + dx, Y = -o[i + 1] * sc + dy; i += 2; dv_cacc(acc, e->w, e->h, cx, cy, X, Y); cx = X; cy = Y; }
            else if (op == 3) {
                float qx = o[i] * sc + dx, qy = -o[i + 1] * sc + dy, X = o[i + 2] * sc + dx, Y = -o[i + 3] * sc + dy; i += 4;
                float ddx = cx - 2 * qx + X, ddy = cy - 2 * qy + Y;
                int seg = 1 + (int)sqrtf(sqrtf(ddx * ddx + ddy * ddy) * 3.0f); if (seg > 16) seg = 16;
                float px0 = cx, py0 = cy;
                for (int t = 1; t <= seg; t++) {
                    float u = (float)t / seg, v = 1 - u;
                    float nx = v * v * cx + 2 * u * v * qx + u * u * X, ny = v * v * cy + 2 * u * v * qy + u * u * Y;
                    dv_cacc(acc, e->w, e->h, px0, py0, nx, ny); px0 = nx; py0 = ny;
                }
                cx = X; cy = Y;
            } else { if (cx != sx || cy != sy) dv_cacc(acc, e->w, e->h, cx, cy, sx, sy); cx = sx; cy = sy; }
        }
        if (cx != sx || cy != sy) dv_cacc(acc, e->w, e->h, cx, cy, sx, sy);
    }
    e->a = malloc((size_t)e->w * e->h);
    float s = 0;
    for (size_t i = 0; i < (size_t)e->w * e->h; i++) { s += acc[i]; float c = fabsf(s); e->a[i] = (uint8_t)(c >= 1.0f ? 255 : (int)(c * 255.0f + 0.5f)); }
    free(acc);
    return e;
}
static int32_t dv_cutf8(const char* p, int64_t n, int64_t* i) {   // next code point; bad bytes become U+FFFD
    unsigned char c = (unsigned char)p[*i];
    int k = c < 0x80 ? 0 : (c & 0xE0) == 0xC0 ? 1 : (c & 0xF0) == 0xE0 ? 2 : (c & 0xF8) == 0xF0 ? 3 : -1;
    if (k < 0 || *i + k >= n + (k ? 0 : 1)) { (*i)++; return 0xFFFD; }
    int32_t cp = k == 0 ? c : k == 1 ? (c & 0x1F) : k == 2 ? (c & 0x0F) : (c & 0x07);
    for (int j = 1; j <= k; j++) {
        unsigned char d = (unsigned char)p[*i + j];
        if ((d & 0xC0) != 0x80) { (*i)++; return 0xFFFD; }
        cp = (cp << 6) | (d & 0x3F);
    }
    *i += k + 1;
    return cp;
}
static float dv_cadv(int32_t cp, int px, int flags) {
    int gi; const dv_font* f = dv_cface(flags, cp, &gi);
    if (gi < 0) return 0;
    return (float)f->g[4 * gi + 1] * px / f->units + ((flags & 1) ? fmaxf(1.0f, (float)px / 16.0f) : 0.0f);
}
static float dv_cwidth(const char* p, int64_t n, int px, int flags) {
    float w = 0; for (int64_t i = 0; i < n;) w += dv_cadv(dv_cutf8(p, n, &i), px, flags);
    return w;
}
static void dv_cdrawtext(const char* p, int64_t n, int rx0, int ry0, int rx1, int ry1, uint32_t col, int px, int flags) {
    float w = dv_cwidth(p, n, px, flags), box = (float)(rx1 - rx0);
    int64_t shown = n; int ell = 0;
    if (w > box && !(flags & 16)) {   // end in "…": the longest start that fits together with it
        float e = dv_cadv(0x2026, px, flags), acc = 0; int64_t i = 0, last = 0;
        while (i < n) { int64_t j = i; float a = dv_cadv(dv_cutf8(p, n, &j), px, flags); if (acc + a + e > box) break; acc += a; i = j; last = i; }
        shown = last; ell = 1; w = acc + e;
    }
    float x = (float)rx0;
    if (flags & 2) x = (float)rx0 + (box - w) / 2; else if (flags & 4) x = (float)rx1 - w;
    const dv_font* f0 = (flags & 8) ? &dv_font_mono : &dv_font_sans;
    float sc = (float)px / f0->units;
    int cell = (int)((f0->asc - f0->desc) * sc + 0.5f), top = (ry0 + ry1 - cell) / 2, base = top + (int)(f0->asc * sc + 0.5f);
    int cx0 = rx0 < 0 ? 0 : rx0, cy0 = ry0 < 0 ? 0 : ry0, cx1 = rx1 > dv_cbw ? dv_cbw : rx1, cy1 = ry1 > dv_cbh ? dv_cbh : ry1;
    for (int64_t i = 0; i < shown + ell;) {
        int32_t cp;
        if (i < shown) cp = dv_cutf8(p, n, &i); else { cp = 0x2026; i++; }
        int gi; const dv_font* f = dv_cface(flags, cp, &gi);
        if (gi < 0) continue;
        int ix = (int)floorf(x), frac = (int)((x - (float)ix) * 4.0f) & 3;
        const dv_cgl* g = dv_cglyph_bits(f, gi, px, flags & 1, frac);
        if (g->a)
            for (int yy = 0; yy < g->h; yy++) {
                int Y = base + g->oy + yy; if (Y < cy0 || Y >= cy1) continue;
                for (int xx = 0; xx < g->w; xx++) {
                    int X = ix + g->ox + xx; if (X < cx0 || X >= cx1) continue;
                    dv_cblend(X, Y, col, g->a[yy * g->w + xx]);
                }
            }
        x += dv_cadv(cp, px, flags);
    }
}
static int dv_cpx(int size) { int px = dv_cs(size); return px < 6 ? 6 : px; }

static void dv_crender(void) {
    if (!dv_cfb) return;
    dv_cfill(0, 0, dv_cbw, dv_cbh, 0);
    for (int64_t i = 0; i + 8 <= dv_cops_n; i += 8) {
        int64_t* o = dv_cops + i;
        int x = dv_cs(o[1]), y = dv_cs(o[2]);
        uint32_t c = (uint32_t)(o[5] & 0xFFFFFF);
        switch (o[0]) {
            case 1: dv_cfill(x, y, dv_cs(o[1] + o[3]), dv_cs(o[2] + o[4]), c); break;
            case 2: {
                int x1 = dv_cs(o[1] + o[3]), y1 = dv_cs(o[2] + o[4]);
                if (x1 <= x || y1 <= y) break;
                dv_cfill(x, y, x1, y + 1, c); dv_cfill(x, y1 - 1, x1, y1, c);
                dv_cfill(x, y, x + 1, y1, c); dv_cfill(x1 - 1, y, x1, y1, c); break;
            }
            case 3: { int w = dv_czoom / 100; if (w < 1) w = 1; dv_cline(x, y, dv_cs(o[3]), dv_cs(o[4]), w, c); break; }
            case 5: {
                int x1 = dv_cs(o[1] + o[3]), y1 = dv_cs(o[2] + o[4]), h = y1 - y;
                for (int r = 0; r < h; r++) {
                    uint32_t m = 0;
                    for (int sh = 0; sh <= 16; sh += 8) {
                        int a = (int)((o[5] >> sh) & 255), b = (int)((o[6] >> sh) & 255);
                        m |= (uint32_t)((a + (b - a) * r / (h > 1 ? h - 1 : 1)) & 255) << sh;
                    }
                    dv_cfill(x, y + r, x1, y + r + 1, m);
                }
                break;
            }
            case 4: {
                int64_t ti = o[7]; if (ti < 0 || ti >= dv_ctexts_n) break;
                int size = (int)(o[6] & 255), flags = (int)(o[6] >> 8);
                dv_cdrawtext(dv_ctexts[ti], dv_ctexts_len[ti], x, y, dv_cs(o[1] + o[3]), dv_cs(o[2] + o[4]), c, dv_cpx(size), flags);
                break;
            }
        }
    }
}
static void dv_cframe(int w, int h) {   // (re)size the frame buffer and draw the last picture into it
    if (w < 1) w = 1; if (h < 1) h = 1;
    if (dv_cfb && w == dv_cbw && h == dv_cbh) return;
    free(dv_cfb); dv_cfb = calloc((size_t)w * h, 4);
    if (!dv_cfb) dv_trap("out of memory", "canvas");
    dv_cbw = w; dv_cbh = h;
    dv_crender();
}

// ---- PNG (no compression: stored deflate blocks; small pictures, no library)
static uint32_t dv_ccrc_t[256];
static uint32_t dv_ccrc(uint32_t c, const uint8_t* p, size_t n) {
    if (!dv_ccrc_t[1]) for (uint32_t i = 0; i < 256; i++) { uint32_t k = i; for (int j = 0; j < 8; j++) k = k & 1 ? 0xEDB88320u ^ (k >> 1) : k >> 1; dv_ccrc_t[i] = k; }
    c = ~c; for (size_t i = 0; i < n; i++) c = dv_ccrc_t[(c ^ p[i]) & 255] ^ (c >> 8); return ~c;
}
static void dv_cbe32(uint8_t* p, uint32_t v) { p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
static void dv_cchunk(FILE* f, const char* type, const uint8_t* d, size_t n) {
    uint8_t h[8]; dv_cbe32(h, (uint32_t)n); memcpy(h + 4, type, 4); fwrite(h, 1, 8, f); if (n) fwrite(d, 1, n, f);
    uint32_t c = dv_ccrc(0, (const uint8_t*)type, 4); c = dv_ccrc(c, d, n); dv_cbe32(h, c); fwrite(h, 1, 4, f);
}
static void dv_cpng(const char* path) {
    size_t row = (size_t)dv_cbw * 3 + 1, raw = row * dv_cbh, blocks = (raw + 65534) / 65535;
    uint8_t* z = malloc(raw + blocks * 5 + 6); if (!z) return;
    uint8_t* r = malloc(raw); if (!r) { free(z); return; }
    for (int y = 0; y < dv_cbh; y++) {
        uint8_t* q = r + y * row; *q++ = 0;
        for (int x = 0; x < dv_cbw; x++) { uint32_t c = dv_cfb[(size_t)y * dv_cbw + x]; *q++ = (uint8_t)(c >> 16); *q++ = (uint8_t)(c >> 8); *q++ = (uint8_t)c; }
    }
    size_t k = 0; z[k++] = 0x78; z[k++] = 0x01;
    for (size_t at = 0; at < raw || at == 0;) {
        size_t n = raw - at > 65535 ? 65535 : raw - at;
        z[k++] = at + n >= raw ? 1 : 0; z[k++] = (uint8_t)n; z[k++] = (uint8_t)(n >> 8); z[k++] = (uint8_t)~n; z[k++] = (uint8_t)(~n >> 8);
        memcpy(z + k, r + at, n); k += n; at += n;
        if (n == 0) break;
    }
    uint32_t a = 1, b = 0; for (size_t i = 0; i < raw; i++) { a = (a + r[i]) % 65521; b = (b + a) % 65521; }
    dv_cbe32(z + k, (b << 16) | a); k += 4;
    char tmp[4096]; snprintf(tmp, sizeof tmp, "%s.part", path);
    FILE* f = fopen(tmp, "wb");
    if (f) {
        static const uint8_t sig[8] = {137, 80, 78, 71, 13, 10, 26, 10};
        uint8_t ih[13]; dv_cbe32(ih, (uint32_t)dv_cbw); dv_cbe32(ih + 4, (uint32_t)dv_cbh); ih[8] = 8; ih[9] = 2; ih[10] = ih[11] = ih[12] = 0;
        fwrite(sig, 1, 8, f); dv_cchunk(f, "IHDR", ih, 13); dv_cchunk(f, "IDAT", z, k); dv_cchunk(f, "IEND", NULL, 0);
        fclose(f); rename(tmp, path);   // a reader never sees half a picture
    }
    free(r); free(z);
}
// ---- X11: the protocol spoken on the socket (little-endian requests, 32-byte events)
static int dv_xfd = -1;
static uint32_t dv_xid_base, dv_xid_mask, dv_xid_next = 1, dv_xwin, dv_xgc, dv_xroot, dv_xvisual;
static int dv_xdepth = 24, dv_xmaxreq = 65535, dv_xmink = 8, dv_xmaxk = 255, dv_xkpk = 0;
static uint32_t* dv_xkeysyms = NULL;
static uint32_t dv_xa_proto, dv_xa_delete, dv_xa_netname, dv_xa_utf8;
static uint8_t dv_xin[1 << 16]; static size_t dv_xin_n = 0;
static int dv_xdirty = 0;
static uint32_t dv_xlast_t = 0; static int dv_xlast_x = -100, dv_xlast_y = -100;

static uint32_t dv_xid(void) { return dv_xid_base | (dv_xid_next++ & dv_xid_mask); }
static int dv_xsend(const void* p, size_t n) {
    const uint8_t* b = p;
    while (n) { ssize_t k = write(dv_xfd, b, n); if (k < 0 && errno == EINTR) continue; if (k <= 0) return 0; b += k; n -= (size_t)k; }
    return 1;
}
static int dv_xread_full(void* p, size_t n) {
    uint8_t* b = p;
    while (n) { ssize_t k = read(dv_xfd, b, n); if (k < 0 && errno == EINTR) continue; if (k <= 0) return 0; b += k; n -= (size_t)k; }
    return 1;
}
static void dv_xput16(uint8_t* p, unsigned v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void dv_xput32(uint8_t* p, uint32_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24); }
static unsigned dv_xg16(const uint8_t* p) { return (unsigned)p[0] | (unsigned)p[1] << 8; }
static uint32_t dv_xg32(const uint8_t* p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
static void dv_xevent(const uint8_t* e);
// wait for the reply to the last request; events that come first are handled on the way
static uint8_t* dv_xreply(void) {
    for (;;) {
        uint8_t h[32];
        if (!dv_xread_full(h, 32)) return NULL;
        if (h[0] == 0) return NULL;                       // an error for our request
        if (h[0] != 1) { dv_xevent(h); continue; }
        size_t extra = (size_t)dv_xg32(h + 4) * 4;
        uint8_t* r = malloc(32 + extra); if (!r) return NULL;
        memcpy(r, h, 32);
        if (extra && !dv_xread_full(r + 32, extra)) { free(r); return NULL; }
        return r;
    }
}
static uint32_t dv_xatom(const char* name) {
    size_t n = strlen(name), len = 2 + (n + 3) / 4;
    uint8_t b[96] = {0};
    b[0] = 16; dv_xput16(b + 2, (unsigned)len); dv_xput16(b + 4, (unsigned)n); memcpy(b + 8, name, n);
    if (!dv_xsend(b, len * 4)) return 0;
    uint8_t* r = dv_xreply(); if (!r) return 0;
    uint32_t a = dv_xg32(r + 8); free(r); return a;
}
static void dv_xprop(uint32_t prop, uint32_t type, int format, const void* data, size_t n_units) {
    size_t bytes = n_units * (size_t)(format / 8), len = 6 + (bytes + 3) / 4;
    uint8_t* b = calloc(len * 4, 1); if (!b) return;
    b[0] = 18; b[1] = 0; dv_xput16(b + 2, (unsigned)len); dv_xput32(b + 4, dv_xwin); dv_xput32(b + 8, prop); dv_xput32(b + 12, type);
    b[16] = (uint8_t)format; dv_xput32(b + 20, (uint32_t)n_units); memcpy(b + 24, data, bytes);
    dv_xsend(b, len * 4); free(b);
}
static void dv_xtitle(const char* t, size_t n) {
    dv_xprop(39, dv_xa_utf8 ? dv_xa_utf8 : 31, 8, t, n);   // WM_NAME (UTF-8, as GTK and Qt set it)
    if (dv_xa_netname && dv_xa_utf8) dv_xprop(dv_xa_netname, dv_xa_utf8, 8, t, n);
}
static void dv_xshow(void) {   // the frame buffer to the window, in pieces that fit a request
    if (dv_cmode != 1 || !dv_cfb) return;
    size_t rowb = (size_t)dv_cbw * 4, maxb = (size_t)dv_xmaxreq * 4 - 24;
    int rows = (int)(maxb / rowb); if (rows < 1) rows = 1;
    for (int y = 0; y < dv_cbh; y += rows) {
        int h = dv_cbh - y < rows ? dv_cbh - y : rows;
        size_t bytes = rowb * h, len = 6 + bytes / 4;
        uint8_t hd[24];
        hd[0] = 72; hd[1] = 2; dv_xput16(hd + 2, (unsigned)len); dv_xput32(hd + 4, dv_xwin); dv_xput32(hd + 8, dv_xgc);
        dv_xput16(hd + 12, (unsigned)dv_cbw); dv_xput16(hd + 14, (unsigned)h); dv_xput16(hd + 16, 0); dv_xput16(hd + 18, (unsigned)y);
        hd[20] = 0; hd[21] = (uint8_t)dv_xdepth; hd[22] = hd[23] = 0;
        if (!dv_xsend(hd, 24) || !dv_xsend(dv_cfb + (size_t)y * dv_cbw, bytes)) return;
    }
    dv_xdirty = 0;
}
static const char* dv_xkeyname(uint32_t ks) {
    static char b[8];
    switch (ks) {
        case 0x20: return "SPACE"; case 0xff51: return "LEFT"; case 0xff53: return "RIGHT"; case 0xff52: return "UP";
        case 0xff54: return "DOWN"; case 0xff55: return "PGUP"; case 0xff56: return "PGDN"; case 0xff50: return "HOME";
        case 0xff57: return "END"; case 0xff1b: return "ESC"; case 0xff0d: case 0xff8d: return "ENTER"; case 0xffff: return "DEL";
        case 0xff08: return "BACKSPACE"; case 0xff09: return "TAB";
        case '=': case '+': case 0xffab: return "+"; case '-': case 0xffad: return "-";
        case ',': return ","; case '.': return "."; case '/': return "/"; case '[': return "["; case ']': return "]";
    }
    if (ks >= 0xffbe && ks <= 0xffc9) { snprintf(b, sizeof b, "F%d", (int)(ks - 0xffbe + 1)); return b; }
    if (ks >= 'a' && ks <= 'z') { b[0] = (char)(ks - 32); b[1] = 0; return b; }
    if ((ks >= 'A' && ks <= 'Z') || (ks >= '0' && ks <= '9')) { b[0] = (char)ks; b[1] = 0; return b; }
    if (ks >= 0xffb0 && ks <= 0xffb9) { b[0] = (char)('0' + ks - 0xffb0); b[1] = 0; return b; }
    return NULL;
}
static void dv_xevent(const uint8_t* e) {
    int code = e[0] & 0x7f;
    int ex = (int16_t)dv_xg16(e + 24), ey = (int16_t)dv_xg16(e + 26); unsigned st = dv_xg16(e + 28);
    switch (code) {
        case 2: {   // KeyPress
            int kc = e[1];
            if (!dv_xkeysyms || kc < dv_xmink || kc > dv_xmaxk) break;
            const char* k = dv_xkeyname(dv_xkeysyms[(size_t)(kc - dv_xmink) * dv_xkpk]);
            if (!k) break;
            char b[48];
            snprintf(b, sizeof b, "key %s%s%s%s", (st & 4) ? "ctrl+" : "", (st & 8) ? "alt+" : "", (st & 1) ? "shift+" : "", k);
            dv_cpush(b, (int64_t)strlen(b)); break;
        }
        case 4: {   // ButtonPress: 1 left, 3 right, 4/5 the wheel
            int bt = e[1];
            if (bt == 4 || bt == 5) { dv_cpushf("wheel %d %d %d", dv_cl(ex), dv_cl(ey), bt == 4); break; }
            if (bt != 1 && bt != 3) break;
            uint32_t t = dv_xg32(e + 4);
            dv_cpushf("down %d %d %d", dv_cl(ex), dv_cl(ey), bt == 3);
            if (bt == 1 && t - dv_xlast_t < 400 && abs(ex - dv_xlast_x) <= 4 && abs(ey - dv_xlast_y) <= 4) {
                dv_cpushf("dbl %d %d", dv_cl(ex), dv_cl(ey), 0); dv_xlast_t = 0; dv_xlast_x = dv_xlast_y = -100;
            } else if (bt == 1) { dv_xlast_t = t; dv_xlast_x = ex; dv_xlast_y = ey; }
            break;
        }
        case 5: if (e[1] == 1 || e[1] == 3) dv_cpushf("up %d %d", dv_cl(ex), dv_cl(ey), 0); break;
        case 6: dv_cpushf("move %d %d", dv_cl(ex), dv_cl(ey), 0); break;
        case 12: dv_xdirty = 1; break;   // Expose
        case 22: {   // ConfigureNotify: the window got a new size
            int w = (int)dv_xg16(e + 20), h = (int)dv_xg16(e + 22);
            if (w == dv_cbw && h == dv_cbh) break;
            dv_cframe(w, h); dv_xdirty = 1;
            int lw = dv_cl(w), lh = dv_cl(h);
            if (lw > 0 && lh > 0 && (lw != dv_clw || lh != dv_clh)) { dv_clw = lw; dv_clh = lh; dv_cpushf("size %d %d", lw, lh, 0); }
            break;
        }
        case 33: if (dv_xg32(e + 8) == dv_xa_proto && dv_xg32(e + 12) == dv_xa_delete) dv_cpush("closed", 6); break;
    }
}
static void dv_xpump(int wait_ms) {   // read what the server sent (waiting at most wait_ms for the first bytes)
    struct pollfd pf = { dv_xfd, POLLIN, 0 };
    int first = 1;
    while (poll(&pf, 1, first ? wait_ms : 0) > 0) {
        first = 0;
        ssize_t k = read(dv_xfd, dv_xin + dv_xin_n, sizeof dv_xin - dv_xin_n);
        if (k <= 0) { if (k < 0 && errno == EINTR) continue; dv_cpush("closed", 6); dv_cmode = 0; close(dv_xfd); dv_xfd = -1; return; }
        dv_xin_n += (size_t)k;
        size_t at = 0;
        while (dv_xin_n - at >= 32) {
            uint8_t* e = dv_xin + at; size_t need = 32;
            if (e[0] == 1) need += (size_t)dv_xg32(e + 4) * 4;   // a late reply: skip it
            if (dv_xin_n - at < need) break;
            if (e[0] > 1) dv_xevent(e);
            at += need;
        }
        memmove(dv_xin, dv_xin + at, dv_xin_n - at); dv_xin_n -= at;
        if (dv_xfd < 0) return;
        pf.revents = 0;
    }
    if (dv_xdirty) dv_xshow();
}
// the cookie for this display from ~/.Xauthority (MIT-MAGIC-COOKIE-1); none = connect without one
static int dv_xcookie(const char* disp_num, uint8_t* cookie) {
    const char* path = getenv("XAUTHORITY"); char buf[1024];
    if (!path || !*path) { const char* h = getenv("HOME"); if (!h) return 0; snprintf(buf, sizeof buf, "%s/.Xauthority", h); path = buf; }
    FILE* f = fopen(path, "rb"); if (!f) return 0;
    char host[256] = {0}; gethostname(host, sizeof host - 1);
    int found = 0;
    for (;;) {
        uint8_t fam[2]; if (fread(fam, 1, 2, f) != 2) break;
        char* field[4]; size_t len[4]; int ok = 1;
        for (int i = 0; i < 4; i++) {
            uint8_t l[2]; if (fread(l, 1, 2, f) != 2) { ok = 0; break; }
            len[i] = (size_t)l[0] << 8 | l[1]; field[i] = malloc(len[i] + 1);
            if (!field[i] || fread(field[i], 1, len[i], f) != len[i]) { ok = 0; if (field[i]) free(field[i]); for (int j = 0; j < i; j++) free(field[j]); break; }
            field[i][len[i]] = 0;
        }
        if (!ok) break;
        unsigned family = (unsigned)fam[0] << 8 | fam[1];
        int host_ok = family == 65535 || (family == 256 && strcmp(field[0], host) == 0);
        int num_ok = len[1] == 0 || strcmp(field[1], disp_num) == 0;
        if (host_ok && num_ok && strcmp(field[2], "MIT-MAGIC-COOKIE-1") == 0 && len[3] == 16) { memcpy(cookie, field[3], 16); found = 1; }
        for (int i = 0; i < 4; i++) free(field[i]);
        if (found) break;
    }
    fclose(f); return found;
}
static int dv_xopen(const char* title, size_t tn, int w, int h) {
    const char* d = getenv("DISPLAY");
    if (!d || !*d) return 0;
    const char* colon = strrchr(d, ':');
    if (!colon || (colon != d && strncmp(d, "unix:", 5) != 0)) return 0;   // a display on another machine: not supported
    char num[16] = {0}; for (int i = 0; i < 15 && colon[1 + i] && colon[1 + i] != '.'; i++) num[i] = colon[1 + i];
    struct sockaddr_un a; memset(&a, 0, sizeof a); a.sun_family = AF_UNIX;
    snprintf(a.sun_path, sizeof a.sun_path, "/tmp/.X11-unix/X%s", num);
    dv_xfd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (dv_xfd < 0) return 0;
    if (connect(dv_xfd, (struct sockaddr*)&a, sizeof a) != 0) {   // the abstract name some servers use
        memset(a.sun_path, 0, sizeof a.sun_path); snprintf(a.sun_path + 1, sizeof a.sun_path - 1, "/tmp/.X11-unix/X%s", num);
        socklen_t al = (socklen_t)(offsetof(struct sockaddr_un, sun_path) + 1 + strlen(a.sun_path + 1));
        if (connect(dv_xfd, (struct sockaddr*)&a, al) != 0) { close(dv_xfd); dv_xfd = -1; return 0; }
    }
    uint8_t cookie[16]; int have = dv_xcookie(num, cookie);
    uint8_t s[48] = {0};
    s[0] = 'l'; dv_xput16(s + 2, 11); dv_xput16(s + 4, 0);
    if (have) { dv_xput16(s + 6, 18); dv_xput16(s + 8, 16); memcpy(s + 12, "MIT-MAGIC-COOKIE-1", 18); memcpy(s + 32, cookie, 16); }
    if (!dv_xsend(s, have ? 48 : 12)) goto fail;
    uint8_t h8[8]; if (!dv_xread_full(h8, 8)) goto fail;
    size_t more = (size_t)dv_xg16(h8 + 6) * 4;
    uint8_t* r = malloc(more + 1); if (!r || !dv_xread_full(r, more)) { free(r); goto fail; }
    if (h8[0] != 1) { free(r); goto fail; }    // refused (no cookie, or a wrong one)
    dv_xid_base = dv_xg32(r + 4); dv_xid_mask = dv_xg32(r + 8);
    size_t vlen = dv_xg16(r + 16); dv_xmaxreq = (int)dv_xg16(r + 18); int nfmt = r[21];
    dv_xmink = r[26]; dv_xmaxk = r[27];
    size_t at = 32 + ((vlen + 3) & ~(size_t)3);
    int bpp24 = 0;
    for (int i = 0; i < nfmt; i++, at += 8) if (r[at] == 24) bpp24 = r[at + 1];
    dv_xroot = dv_xg32(r + at); dv_xvisual = dv_xg32(r + at + 32); dv_xdepth = r[at + 38];
    free(r);
    if (dv_xdepth != 24 || bpp24 != 32) goto fail;   // only the usual true-colour screen
    // keyboard: the first symbol of every key
    { uint8_t q[8] = {101, 0, 2, 0, (uint8_t)dv_xmink, (uint8_t)(dv_xmaxk - dv_xmink + 1), 0, 0};
      if (!dv_xsend(q, 8)) goto fail;
      uint8_t* k = dv_xreply(); if (!k) goto fail;
      dv_xkpk = k[1]; size_t n = (size_t)dv_xg32(k + 4);
      dv_xkeysyms = malloc(n * 4 + 4); if (dv_xkeysyms) for (size_t i = 0; i < n; i++) dv_xkeysyms[i] = dv_xg32(k + 32 + 4 * i);
      if (!dv_xkpk) { free(dv_xkeysyms); dv_xkeysyms = NULL; }
      free(k); }
    dv_xa_proto = dv_xatom("WM_PROTOCOLS"); dv_xa_delete = dv_xatom("WM_DELETE_WINDOW");
    dv_xa_netname = dv_xatom("_NET_WM_NAME"); dv_xa_utf8 = dv_xatom("UTF8_STRING");
    dv_xwin = dv_xid(); dv_xgc = dv_xid();
    { uint8_t c[40] = {0};
      c[0] = 1; c[1] = 0; dv_xput16(c + 2, 10); dv_xput32(c + 4, dv_xwin); dv_xput32(c + 8, dv_xroot);
      dv_xput16(c + 12, 0); dv_xput16(c + 14, 0); dv_xput16(c + 16, (unsigned)w); dv_xput16(c + 18, (unsigned)h);
      dv_xput16(c + 20, 0); dv_xput16(c + 22, 1); dv_xput32(c + 24, 0); dv_xput32(c + 28, 0x2 | 0x800);
      dv_xput32(c + 32, 0); dv_xput32(c + 36, 0x1 | 0x4 | 0x8 | 0x40 | 0x8000 | 0x20000);
      if (!dv_xsend(c, 40)) goto fail; }
    { uint8_t g[16] = {55, 0, 4, 0}; dv_xput32(g + 4, dv_xgc); dv_xput32(g + 8, dv_xwin); dv_xput32(g + 12, 0); if (!dv_xsend(g, 16)) goto fail; }
    if (dv_xa_proto && dv_xa_delete) dv_xprop(dv_xa_proto, 4, 32, &dv_xa_delete, 1);   // ATOM: ask for "closed", not a kill
    dv_xprop(67, 31, 8, "dovod\0Dovod\0", 12);                                         // WM_CLASS
    dv_xtitle(title, tn);
    { uint8_t m[8] = {8, 0, 2, 0}; dv_xput32(m + 4, dv_xwin); if (!dv_xsend(m, 8)) goto fail; }
    return 1;
fail:
    if (dv_xfd >= 0) close(dv_xfd);
    dv_xfd = -1; return 0;
}

// ---- the module's functions
static bool dv_canvas_open(dv_text title, int64_t w, int64_t h) {
    dv_clw = (int)w; dv_clh = (int)h;
    if (dv_cmode) { dv_canvas_resize(w, h); return true; }
    const char* png = getenv("DOVOD_CANVAS_PNG"), *z = getenv("DOVOD_CANVAS_ZOOM");
    dv_czoom = png && *png ? 100 : 200;
    if (z && atoi(z) >= 50) dv_czoom = atoi(z);
    const char* evf = getenv("DOVOD_CANVAS_EVENTS");
    if (evf && *evf) {
        FILE* f = fopen(evf, "rb");
        if (f) { dv_buf b = {0}; char t[4096]; size_t k; while ((k = fread(t, 1, sizeof t, f)) > 0) dv_buf_put(&b, t, k); fclose(f);
                 dv_cev = b.p; dv_cev_n = b.n; dv_cev_at = 0; }
        dv_cev_on = 1;
    }
    if (png && *png) { free(dv_cpng_path); dv_cpng_path = strdup(png); dv_cmode = 2; dv_cframe(dv_cs(w), dv_cs(h)); return true; }
    if (!dv_xopen(title.p, (size_t)title.n, dv_cs(w), dv_cs(h))) return false;
    dv_cmode = 1;
    dv_cframe(dv_cs(w), dv_cs(h));
    dv_xpump(0);
    return true;
}
static void dv_canvas_resize(int64_t w, int64_t h) {
    dv_clw = (int)w; dv_clh = (int)h;
    if (!dv_cmode) return;
    dv_cframe(dv_cs(w), dv_cs(h));
    if (dv_cmode == 1) {
        uint8_t c[20] = {12, 0, 5, 0}; dv_xput32(c + 4, dv_xwin); dv_xput16(c + 8, 4 | 8);
        dv_xput32(c + 12, (uint32_t)dv_cbw); dv_xput32(c + 16, (uint32_t)dv_cbh); dv_xsend(c, 20); dv_xshow();
    }
}
static void dv_canvas_zoom(int64_t pct) {
    dv_czoom = (int)pct;
    if (!dv_cmode) return;
    free(dv_cfb); dv_cfb = NULL; dv_cbw = dv_cbh = 0;
    dv_canvas_resize(dv_clw, dv_clh);
}
static int64_t dv_canvas_zoom_now(void) { return dv_czoom; }
static void dv_canvas_title(dv_text text) { if (dv_cmode == 1) dv_xtitle(text.p, (size_t)text.n); }

static void dv_canvas_draw_raw(L_Int ops, L_Text texts) {
    if (!dv_cmode) dv_trap("canvas_show before canvas_open", "canvas");
    free(dv_cops);
    dv_cops = malloc((size_t)(ops.n ? ops.n : 1) * sizeof(int64_t));
    if (!dv_cops) dv_trap("out of memory", "canvas");
    memcpy(dv_cops, ops.p, (size_t)ops.n * sizeof(int64_t)); dv_cops_n = ops.n;
    for (int64_t i = 0; i < dv_ctexts_n; i++) free(dv_ctexts[i]);
    free(dv_ctexts); free(dv_ctexts_len);
    dv_ctexts = malloc((size_t)(texts.n ? texts.n : 1) * sizeof(char*));
    dv_ctexts_len = malloc((size_t)(texts.n ? texts.n : 1) * sizeof(int64_t));
    if (!dv_ctexts || !dv_ctexts_len) dv_trap("out of memory", "canvas");
    for (int64_t i = 0; i < texts.n; i++) {
        dv_ctexts[i] = malloc((size_t)texts.p[i].n + 1); if (!dv_ctexts[i]) dv_trap("out of memory", "canvas");
        memcpy(dv_ctexts[i], texts.p[i].p, (size_t)texts.p[i].n); dv_ctexts_len[i] = texts.p[i].n;
    }
    dv_ctexts_n = texts.n;
    dv_crender();
    if (dv_cmode == 1) dv_xshow();
    else if (dv_cmode == 2 && dv_cpng_path) dv_cpng(dv_cpng_path);
}

static dv_text dv_canvas_event_raw(int64_t wait_ms) {
    if (dv_cev_on && dv_cq_len == 0) {   // scripted events: one line per call, then "closed"
        while (dv_cev_at < dv_cev_n && (dv_cev[dv_cev_at] == '\n' || dv_cev[dv_cev_at] == '\r')) dv_cev_at++;
        if (dv_cev_at >= dv_cev_n) return dv_text_new("closed", 6);
        size_t e = dv_cev_at; while (e < dv_cev_n && dv_cev[e] != '\n' && dv_cev[e] != '\r') e++;
        dv_text t = dv_text_new(dv_cev + dv_cev_at, (int64_t)(e - dv_cev_at)); dv_cev_at = e;
        return t;
    }
    if (dv_cmode == 1) dv_xpump(dv_cq_len ? 0 : (int)(wait_ms > 0 ? wait_ms : 0));
    else if (dv_cq_len == 0 && wait_ms > 0) { struct timespec ts = { wait_ms / 1000, (wait_ms % 1000) * 1000000L }; nanosleep(&ts, NULL); }
    if (dv_cq_len == 0) return dv_text_new("tick", 4);
    dv_text e = dv_cq[dv_cq_head];
    dv_cq_head = (dv_cq_head + 1) % DV_CQ; dv_cq_len--;
    return e;
}

static int64_t dv_canvas_text_width(dv_text text, int64_t size, int64_t flags) {
    return dv_cl((int)ceilf(dv_cwidth(text.p, text.n, dv_cpx((int)size), (int)flags))) + 1;
}

// file dialogs: zenity or kdialog when the desktop has one; none = "cancelled"
static int dv_chas(const char* prog) {
    char c[128]; snprintf(c, sizeof c, "command -v %s >/dev/null 2>&1", prog); return system(c) == 0;
}
static void dv_cq_arg(dv_buf* b, const char* s, size_t n) {   // a shell word in single quotes
    dv_buf_put(b, "'", 1);
    for (size_t i = 0; i < n; i++) { if (s[i] == '\'') dv_buf_put(b, "'\\''", 4); else dv_buf_put(b, s + i, 1); }
    dv_buf_put(b, "'", 1);
}
static void dv_cfilters(dv_buf* b, dv_text filter, int kde) {   // "Sound|*.mp3;*.flac|All|*.*"
    dv_buf all = {0};   // kdialog: one argument, filters on lines "*.mp3 *.flac|Sound"
    int64_t i = 0;
    while (i < filter.n) {
        int64_t a = i; while (i < filter.n && filter.p[i] != '|') i++; int64_t an = i - a; i++;
        int64_t p = i; while (i < filter.n && filter.p[i] != '|') i++; int64_t pn = i - p; i++;
        if (pn <= 0) break;
        dv_buf one = {0};
        if (!kde) { dv_buf_put(&one, filter.p + a, (size_t)an); dv_buf_put(&one, " | ", 3); }
        for (int64_t j = 0; j < pn; j++) dv_buf_put(&one, filter.p[p + j] == ';' ? " " : filter.p + p + j, 1);
        if (kde) { if (all.n) dv_buf_put(&all, "\n", 1); dv_buf_put(&all, one.p, one.n); dv_buf_put(&all, "|", 1); dv_buf_put(&all, filter.p + a, (size_t)an); }
        else { dv_buf_put(b, " --file-filter=", 15); dv_cq_arg(b, one.p, one.n); }
        free(one.p);
    }
    if (kde && all.n) { dv_buf_put(b, " ", 1); dv_cq_arg(b, all.p, all.n); }
    free(all.p);
}
static L_Text dv_crun_dialog(const char* cmd) {
    L_Text out = {0};
    FILE* f = popen(cmd, "r"); if (!f) return out;
    dv_buf b = {0}; char t[4096]; size_t k;
    while ((k = fread(t, 1, sizeof t, f)) > 0) dv_buf_put(&b, t, k);
    pclose(f);
    size_t s = 0;
    for (size_t i = 0; i <= b.n; i++)
        if (i == b.n || b.p[i] == '\n') { if (i > s) L_Text_push(&out, dv_text_new(b.p + s, (int64_t)(i - s))); s = i + 1; }
    free(b.p);
    return out;
}
static L_Text dv_canvas_pick(bool many, dv_text filter) {
    dv_buf c = {0};
    if (dv_chas("zenity")) { dv_buf_puts(&c, "zenity --file-selection"); if (many) dv_buf_puts(&c, " --multiple --separator='\n'"); dv_cfilters(&c, filter, 0); }
    else if (dv_chas("kdialog")) { dv_buf_puts(&c, "kdialog --getopenfilename ."); if (many) dv_buf_puts(&c, " --multiple --separate-output"); dv_cfilters(&c, filter, 1); }
    else { L_Text none = {0}; return none; }
    dv_buf_puts(&c, " 2>/dev/null"); dv_buf_put(&c, "", 1);
    L_Text r = dv_crun_dialog(c.p); free(c.p); return r;
}
static O_Text dv_canvas_pick_folder(void) {
    O_Text r = {0};
    const char* cmd = dv_chas("zenity") ? "zenity --file-selection --directory 2>/dev/null"
                    : dv_chas("kdialog") ? "kdialog --getexistingdirectory . 2>/dev/null" : NULL;
    if (!cmd) return r;
    L_Text l = dv_crun_dialog(cmd);
    if (l.n) { r.has = true; r.v = l.p[0]; for (int64_t i = 1; i < l.n; i++) dv_text_free(l.p[i]); }
    free(l.p); return r;
}
static O_Text dv_canvas_pick_save(dv_text name, dv_text filter) {
    O_Text r = {0}; dv_buf c = {0};
    if (dv_chas("zenity")) { dv_buf_puts(&c, "zenity --file-selection --save --confirm-overwrite --filename="); dv_cq_arg(&c, name.p, (size_t)name.n); dv_cfilters(&c, filter, 0); }
    else if (dv_chas("kdialog")) { dv_buf_puts(&c, "kdialog --getsavefilename "); dv_cq_arg(&c, name.p, (size_t)name.n); dv_cfilters(&c, filter, 1); }
    else return r;
    dv_buf_puts(&c, " 2>/dev/null"); dv_buf_put(&c, "", 1);
    L_Text l = dv_crun_dialog(c.p); free(c.p);
    if (l.n) { r.has = true; r.v = l.p[0]; for (int64_t i = 1; i < l.n; i++) dv_text_free(l.p[i]); }
    free(l.p); return r;
}
static void dv_canvas_close(void) {
    if (dv_cmode == 1 && dv_xfd >= 0) { uint8_t d[8] = {4, 0, 2, 0}; dv_xput32(d + 4, dv_xwin); dv_xsend(d, 8); close(dv_xfd); dv_xfd = -1; }
    dv_cmode = 0;
}
#endif
