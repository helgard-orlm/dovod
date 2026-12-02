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
#endif
