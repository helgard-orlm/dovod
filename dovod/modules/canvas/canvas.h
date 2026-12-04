// Module `canvas`, native side: the engine (canvas_engine.h) plus what needs Dovod's own types —
// the picture as List[Int] + List[Text], and the file dialogs.
#include "canvas_engine.h"

static void dv_canvas_draw_raw(L_Int ops, L_Text texts) { dv_cdraw(ops.p, ops.n, texts.p, texts.n); }

#ifdef _WIN32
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

#else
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
#endif
