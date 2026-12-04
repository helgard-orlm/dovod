// Module `ui`: its own window, no browser. The same tree the page gets (JSON) is laid out and drawn here with
// the canvas engine, and what the user does comes back as the same events the page sends ("click:id\narg",
// "change:id\narg\nvalue"), so the program cannot tell the two apart. Dumb on purpose, like the page: it
// decides nothing. A few MB of memory instead of a browser's hundreds; looks plainer than the page.
#include "../canvas/canvas_engine.h"

enum { UW_TEXT = 1, UW_HEAD, UW_BUTTON, UW_INPUT, UW_CHECK, UW_SLIDER, UW_SELECT, UW_PROGRESS, UW_ROW, UW_COL,
       UW_BOX, UW_TABLE, UW_HTML, UW_OTHER };
typedef struct uw_node {
    int t; char* id; int64_t arg; char* text; char* value; char* hint; int on; int64_t ival, lo, hi, total;
    char** opts; int nopt; char** head; int nhead; struct uw_node* kids; int nkids;
    int x, y, w, h;          // laid out: logical pixels on the page (before scrolling)
    int* colw; int ncol;     // a table's columns
} uw_node;

// colours of the page (light theme)
#define UW_BG 0xf6f7f9
#define UW_FG 0x1c1f24
#define UW_MUT 0x667085
#define UW_CARD 0xffffff
#define UW_LINE 0xd9dde3
#define UW_ACC 0x2563eb
#define UW_FS 15            // letter size
#define UW_LH 22            // line height
#define UW_GAP 10
#define UW_CTL 34           // button / field height

// ---- JSON (only what ui_json writes: objects, arrays, strings, integers, true/false)
typedef struct { const char* p; const char* e; } uw_js;
static void uw_ws(uw_js* j) { while (j->p < j->e && (*j->p == ' ' || *j->p == '\n' || *j->p == '\r' || *j->p == '\t')) j->p++; }
static int uw_eat(uw_js* j, char c) { uw_ws(j); if (j->p < j->e && *j->p == c) { j->p++; return 1; } return 0; }
static char* uw_str(uw_js* j) {
    dv_buf b = {0};
    uw_ws(j);
    if (j->p >= j->e || *j->p != '"') { dv_buf_put(&b, "", 1); return b.p; }
    j->p++;
    while (j->p < j->e && *j->p != '"') {
        char c = *j->p++;
        if (c != '\\' || j->p >= j->e) { dv_buf_put(&b, &c, 1); continue; }
        c = *j->p++;
        switch (c) {
            case 'n': dv_buf_put(&b, "\n", 1); break; case 't': dv_buf_put(&b, "\t", 1); break;
            case 'r': dv_buf_put(&b, "\r", 1); break; case 'b': dv_buf_put(&b, "\b", 1); break; case 'f': dv_buf_put(&b, "\f", 1); break;
            case 'u': {
                uint32_t cp = 0;
                for (int i = 0; i < 4 && j->p < j->e; i++, j->p++) { char h = *j->p; cp = cp * 16 + (uint32_t)(h <= '9' ? h - '0' : (h | 32) - 'a' + 10); }
                if (cp >= 0xD800 && cp < 0xDC00 && j->e - j->p >= 6 && j->p[0] == '\\' && j->p[1] == 'u') {
                    uint32_t lo = 0; j->p += 2;
                    for (int i = 0; i < 4; i++, j->p++) { char h = *j->p; lo = lo * 16 + (uint32_t)(h <= '9' ? h - '0' : (h | 32) - 'a' + 10); }
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                }
                char u[4]; int k = dv_cput_utf8(u, cp); dv_buf_put(&b, u, (size_t)k); break;
            }
            default: dv_buf_put(&b, &c, 1);
        }
    }
    if (j->p < j->e) j->p++;
    dv_buf_put(&b, "", 1);
    return b.p;
}
static int64_t uw_int(uw_js* j) {
    uw_ws(j); int neg = 0; int64_t v = 0;
    if (j->p < j->e && *j->p == '-') { neg = 1; j->p++; }
    while (j->p < j->e && *j->p >= '0' && *j->p <= '9') v = v * 10 + (*j->p++ - '0');
    return neg ? -v : v;
}
static void uw_skip(uw_js* j) {
    uw_ws(j);
    if (j->p >= j->e) return;
    if (*j->p == '"') { free(uw_str(j)); return; }
    if (*j->p == '{' || *j->p == '[') {
        int depth = 0;
        do {
            if (*j->p == '"') { free(uw_str(j)); continue; }
            if (*j->p == '{' || *j->p == '[') depth++;
            if (*j->p == '}' || *j->p == ']') depth--;
            j->p++;
        } while (j->p < j->e && depth > 0);
        return;
    }
    while (j->p < j->e && *j->p != ',' && *j->p != '}' && *j->p != ']') j->p++;
}
static void uw_strs(uw_js* j, char*** out, int* n) {
    *out = NULL; *n = 0;
    if (!uw_eat(j, '[')) { uw_skip(j); return; }
    int cap = 0;
    while (!uw_eat(j, ']') && j->p < j->e) {
        if (*n == cap) { cap = cap ? cap * 2 : 8; *out = realloc(*out, (size_t)cap * sizeof(char*)); }
        (*out)[(*n)++] = uw_str(j);
        uw_eat(j, ',');
    }
}
static void uw_obj(uw_js* j, uw_node* n);
static void uw_list(uw_js* j, uw_node** kids, int* n) {
    *kids = NULL; *n = 0;
    if (!uw_eat(j, '[')) { uw_skip(j); return; }
    int cap = 0;
    while (!uw_eat(j, ']') && j->p < j->e) {
        if (*n == cap) { cap = cap ? cap * 2 : 8; *kids = realloc(*kids, (size_t)cap * sizeof(uw_node)); }
        memset(&(*kids)[*n], 0, sizeof(uw_node));
        uw_obj(j, &(*kids)[(*n)++]);
        uw_eat(j, ',');
    }
}
static void uw_obj(uw_js* j, uw_node* n) {
    memset(n, 0, sizeof *n); n->t = UW_OTHER;
    if (!uw_eat(j, '{')) { uw_skip(j); return; }
    while (!uw_eat(j, '}') && j->p < j->e) {
        char* k = uw_str(j); uw_eat(j, ':');
        if (!strcmp(k, "t")) {
            char* t = uw_str(j);
            static const char* names[] = {"", "text", "heading", "button", "input", "check", "slider", "select", "progress",
                                          "row", "col", "box", "table", "html"};
            for (int i = 1; i <= UW_HTML; i++) if (!strcmp(t, names[i])) n->t = i;
            free(t);
        }
        else if (!strcmp(k, "text") || !strcmp(k, "label") || !strcmp(k, "title") || !strcmp(k, "html")) { free(n->text); n->text = uw_str(j); }
        else if (!strcmp(k, "id")) { free(n->id); n->id = uw_str(j); }
        else if (!strcmp(k, "arg")) n->arg = uw_int(j);
        else if (!strcmp(k, "value")) { uw_ws(j); if (j->p < j->e && *j->p == '"') { free(n->value); n->value = uw_str(j); } else n->ival = uw_int(j); }
        else if (!strcmp(k, "hint")) { free(n->hint); n->hint = uw_str(j); }
        else if (!strcmp(k, "on")) { uw_ws(j); n->on = j->p < j->e && *j->p == 't'; uw_skip(j); }
        else if (!strcmp(k, "lo")) n->lo = uw_int(j);
        else if (!strcmp(k, "hi")) n->hi = uw_int(j);
        else if (!strcmp(k, "total")) n->total = uw_int(j);
        else if (!strcmp(k, "options")) uw_strs(j, &n->opts, &n->nopt);
        else if (!strcmp(k, "head")) uw_strs(j, &n->head, &n->nhead);
        else if (!strcmp(k, "kids") || !strcmp(k, "rows")) uw_list(j, &n->kids, &n->nkids);
        else uw_skip(j);
        free(k);
        uw_eat(j, ',');
    }
    if (!n->text) n->text = strdup("");
    if (!n->value) n->value = strdup("");
    if (!n->hint) n->hint = strdup("");
    if (!n->id) n->id = strdup("");
}
static void uw_free_kids(uw_node* n) {
    for (int i = 0; i < n->nkids; i++) uw_free_kids(&n->kids[i]);
    free(n->kids); free(n->text); free(n->value); free(n->hint); free(n->id); free(n->colw);
    for (int i = 0; i < n->nopt; i++) free(n->opts[i]);
    for (int i = 0; i < n->nhead; i++) free(n->head[i]);
    free(n->opts); free(n->head);
}

// ---- state of the window
static int uw_on = 0, uw_W = 760, uw_H = 560, uw_scroll = 0, uw_content = 0;
static uw_node* uw_root = NULL;
static char* uw_focus = NULL;                  // "id\narg" of the focused field / select
static char* uw_ed = NULL; static int uw_cur = 0;   // the focused text field: its text and the cursor (bytes)
static char* uw_sent[64]; static int uw_nsent = 0;  // values this window sent for the focused field
static char* uw_press = NULL, *uw_drag = NULL, *uw_open = NULL;   // pressed button, dragged slider, open select
static int64_t uw_drag_val = 0;
static char** uw_seen = NULL; static int uw_nseen = 0;   // text fields of the previous screen

static char* uw_key(const uw_node* n) { char b[32]; snprintf(b, sizeof b, "\n%lld", (long long)n->arg); char* k = malloc(strlen(n->id) + strlen(b) + 1); strcpy(k, n->id); strcat(k, b); return k; }
static int uw_is(const uw_node* n, const char* key) {
    if (!key) return 0;
    size_t l = strlen(n->id);
    return !strncmp(key, n->id, l) && key[l] == '\n' && atoll(key + l + 1) == n->arg;
}
static void uw_set(char** slot, const char* v) { free(*slot); *slot = v ? strdup(v) : NULL; }
static uw_node* uw_find(uw_node* n, const char* key, int type) {
    if (!n || !key) return NULL;
    if ((type == 0 || n->t == type) && n->t != UW_ROW && n->t != UW_COL && n->t != UW_BOX && n->t != UW_TABLE && uw_is(n, key)) return n;
    for (int i = 0; i < n->nkids; i++) { uw_node* r = uw_find(&n->kids[i], key, type); if (r) return r; }
    return NULL;
}
static void uw_send(const char* kind, const char* key, const char* value) {
    dv_buf b = {0}; dv_buf_puts(&b, kind); dv_buf_puts(&b, key);
    if (value) { dv_buf_put(&b, "\n", 1); dv_buf_puts(&b, value); }
    dv_ui_qpush(b.p, (int64_t)b.n); free(b.p);
}
static void uw_send_edit(void) {
    if (uw_nsent == 64) { free(uw_sent[0]); memmove(uw_sent, uw_sent + 1, 63 * sizeof(char*)); uw_nsent--; }
    uw_sent[uw_nsent++] = strdup(uw_ed);
    uw_send("change:", uw_focus, uw_ed);
}
static void uw_forget_sent(void) { for (int i = 0; i < uw_nsent; i++) free(uw_sent[i]); uw_nsent = 0; }

// ---- measuring
static int uw_tw(const char* s, int size, int flags) { dv_text t = { (char*)s, (int64_t)strlen(s) }; return (int)dv_canvas_text_width(t, size, flags); }
// lines of s that fit width w (words; a word longer than the line is cut by letters); returns how many
static int uw_wrap(const char* s, int size, int flags, int w, char*** out) {
    int n = 0, cap = 0; *out = NULL;
    const char* p = s;
    for (;;) {
        const char* nl = strchr(p, '\n'); size_t para = nl ? (size_t)(nl - p) : strlen(p);
        size_t at = 0;
        do {
            size_t best = 0, i = at;
            char tmp[4096];
            while (i < para) {   // grow word by word
                size_t j = i; while (j < para && p[j] == ' ') j++; while (j < para && p[j] != ' ') j++;
                size_t len = j - at; if (len >= sizeof tmp) len = sizeof tmp - 1;
                memcpy(tmp, p + at, len); tmp[len] = 0;
                if (uw_tw(tmp, size, flags) > w && best) break;
                if (uw_tw(tmp, size, flags) > w) {   // one word too long: as many letters as fit
                    size_t k = at + 1;
                    while (k < j) { size_t k2 = k + 1; while (k2 < j && ((unsigned char)p[k2] & 0xC0) == 0x80) k2++; memcpy(tmp, p + at, k2 - at); tmp[k2 - at] = 0; if (uw_tw(tmp, size, flags) > w) break; k = k2; }
                    best = k - at; i = k; break;
                }
                best = j - at; i = j;
            }
            if (!best) best = para - at;
            if (n == cap) { cap = cap ? cap * 2 : 8; *out = realloc(*out, (size_t)cap * sizeof(char*)); }
            (*out)[n] = malloc(best + 1); memcpy((*out)[n], p + at, best); (*out)[n][best] = 0; n++;
            at += best; while (at < para && p[at] == ' ') at++;
        } while (at < para);
        if (!nl) break;
        p = nl + 1;
    }
    return n;
}
static void uw_free_lines(char** l, int n) { for (int i = 0; i < n; i++) free(l[i]); free(l); }
static int uw_flex(const uw_node* n) { return n->t == UW_INPUT || n->t == UW_SLIDER || n->t == UW_ROW || n->t == UW_PROGRESS || n->t == UW_TABLE; }
static int uw_natw(uw_node* n) {
    int w = 0;
    switch (n->t) {
        case UW_TEXT: { char* l = n->text; for (;;) { char* nl = strchr(l, '\n'); size_t k = nl ? (size_t)(nl - l) : strlen(l); char* s = malloc(k + 1); memcpy(s, l, k); s[k] = 0; int t = uw_tw(s, UW_FS, 0); free(s); if (t > w) w = t; if (!nl) break; l = nl + 1; } return w; }
        case UW_HEAD: return uw_tw(n->text, 20, 1);
        case UW_BUTTON: return uw_tw(n->text, UW_FS, 0) + 30;
        case UW_INPUT: return 120;
        case UW_CHECK: return 22 + uw_tw(n->text, UW_FS, 0);
        case UW_SLIDER: return 140 + UW_GAP + 34;
        case UW_SELECT: { w = 0; for (int i = 0; i < n->nopt; i++) { int t = uw_tw(n->opts[i], UW_FS, 0); if (t > w) w = t; } w += 44; return w < 120 ? 120 : w; }
        case UW_PROGRESS: return 100;
        case UW_ROW: for (int i = 0; i < n->nkids; i++) w += uw_natw(&n->kids[i]) + (i ? UW_GAP : 0); return w;
        case UW_COL: for (int i = 0; i < n->nkids; i++) { int t = uw_natw(&n->kids[i]); if (t > w) w = t; } return w;
        case UW_BOX: for (int i = 0; i < n->nkids; i++) { int t = uw_natw(&n->kids[i]); if (t > w) w = t; } { int t = uw_tw(n->text, 13, 0) + 12; if (t > w) w = t; } return w + 26;
        case UW_TABLE: w = 0; for (int c = 0; c < n->ncol; c++) w += n->colw[c]; return w;
        case UW_HTML: return uw_tw("[HTML]", UW_FS, 0);
    }
    return uw_tw(n->text, UW_FS, 0);
}
static void uw_layout(uw_node* n, int x, int y, int w);
static void uw_table_cols(uw_node* n) {   // natural width of every column: the widest of its head and cells
    int nc = n->nhead;
    for (int r = 0; r < n->nkids; r++) { int k = n->kids[r].t == UW_ROW ? n->kids[r].nkids : 1; if (k > nc) nc = k; }
    free(n->colw); n->colw = calloc((size_t)(nc ? nc : 1), sizeof(int)); n->ncol = nc;
    for (int c = 0; c < n->nhead; c++) { int t = uw_tw(n->head[c], 13, 1) + 20; if (t > n->colw[c]) n->colw[c] = t; }
    for (int r = 0; r < n->nkids; r++) {
        uw_node* row = &n->kids[r];
        if (row->t != UW_ROW) { int t = uw_natw(row) + 20; if (t > n->colw[0]) n->colw[0] = t; continue; }
        for (int c = 0; c < row->nkids; c++) {
            uw_node* cell = &row->kids[c];
            if (cell->t == UW_TABLE) uw_table_cols(cell);
            int t = uw_natw(cell) + 20; if (t > n->colw[c]) n->colw[c] = t;
        }
    }
}
static void uw_prepare(uw_node* n) {   // tables need their columns before anything measures them
    for (int i = 0; i < n->nkids; i++) uw_prepare(&n->kids[i]);
    if (n->t == UW_TABLE) uw_table_cols(n);
}
static void uw_layout(uw_node* n, int x, int y, int w) {
    n->x = x; n->y = y; n->w = w;
    switch (n->t) {
        case UW_TEXT: { char** l; int k = uw_wrap(n->text, UW_FS, 0, w, &l); uw_free_lines(l, k); n->h = (k ? k : 1) * UW_LH; break; }
        case UW_HEAD: n->h = 37; break;
        case UW_BUTTON: case UW_INPUT: case UW_SELECT: n->h = UW_CTL; break;
        case UW_CHECK: case UW_SLIDER: case UW_HTML: case UW_OTHER: n->h = UW_LH; break;
        case UW_PROGRESS: n->h = 14; break;
        case UW_COL: {
            int at = y;
            for (int i = 0; i < n->nkids; i++) { uw_layout(&n->kids[i], x, at, w); at += n->kids[i].h + (i + 1 < n->nkids ? UW_GAP : 0); }
            n->h = at - y; break;
        }
        case UW_ROW: {
            int nat = 0, flex = 0, *ws = calloc((size_t)(n->nkids ? n->nkids : 1), sizeof(int));
            for (int i = 0; i < n->nkids; i++) { ws[i] = uw_natw(&n->kids[i]); nat += ws[i] + (i ? UW_GAP : 0); flex += uw_flex(&n->kids[i]); }
            int left = w - nat;
            if (left > 0 && flex) for (int i = 0, f = 0; i < n->nkids; i++) if (uw_flex(&n->kids[i])) { int add = left / flex + (f < left % flex ? 1 : 0); ws[i] += add; f++; }
            if (left < 0) {   // too wide: shrink the stretchy ones down to their minimum, then cut the last ones
                for (int i = 0; i < n->nkids && left < 0; i++) if (n->kids[i].t == UW_TEXT && ws[i] > 60) { int cut = ws[i] - 60 < -left ? ws[i] - 60 : -left; ws[i] -= cut; left += cut; }
            }
            int at = x, hmax = 0;
            for (int i = 0; i < n->nkids; i++) { uw_layout(&n->kids[i], at, y, ws[i]); at += ws[i] + UW_GAP; if (n->kids[i].h > hmax) hmax = n->kids[i].h; }
            for (int i = 0; i < n->nkids; i++) { int dy = (hmax - n->kids[i].h) / 2; if (dy) { uw_node* k = &n->kids[i]; int ox = k->x; uw_layout(k, ox, y + dy, ws[i]); } }
            free(ws); n->h = hmax; break;
        }
        case UW_BOX: {
            int top = n->text[0] ? 8 : 0, at = y + top + 12;
            for (int i = 0; i < n->nkids; i++) { uw_layout(&n->kids[i], x + 13, at, w - 26); at += n->kids[i].h + (i + 1 < n->nkids ? UW_GAP : 0); }
            n->h = at - y + 12; break;
        }
        case UW_TABLE: {
            int sum = 0; for (int c = 0; c < n->ncol; c++) sum += n->colw[c];
            int* cw = calloc((size_t)(n->ncol ? n->ncol : 1), sizeof(int));
            for (int c = 0; c < n->ncol; c++) cw[c] = sum ? (int)((int64_t)n->colw[c] * w / sum) : w;
            int at = y + (n->nhead ? 31 : 0);
            for (int r = 0; r < n->nkids; r++) {
                uw_node* row = &n->kids[r]; int cx = x, hmax = UW_LH;
                row->x = x; row->y = at; row->w = w;
                if (row->t == UW_ROW) {
                    for (int c = 0; c < row->nkids; c++) { uw_layout(&row->kids[c], cx + 10, at + 6, cw[c] - 20); if (row->kids[c].h > hmax) hmax = row->kids[c].h; cx += cw[c]; }
                    for (int c = 0, cx2 = x; c < row->nkids; c++) { uw_node* k = &row->kids[c]; int dy = (hmax - k->h) / 2; if (dy) uw_layout(k, cx2 + 10, at + 6 + dy, cw[c] - 20); cx2 += cw[c]; }
                } else { uw_layout(row, x + 10, at + 6, w - 20); hmax = row->h; row->x = x; row->y = at; row->w = w; }
                row->h = hmax + 12; at += row->h;
            }
            for (int c = 0; c < n->ncol; c++) n->colw[c] = n->colw[c];   // natural widths stay for measuring
            n->h = at - y;
            free(n->colw); n->colw = cw;   // drawing needs the real ones; uw_prepare measures again next time
            break;
        }
    }
}

// ---- drawing: the picture as canvas commands (8 numbers each) + texts
static int64_t* uw_ops = NULL; static int64_t uw_nops = 0, uw_capops = 0;
static dv_text* uw_txt = NULL; static int64_t uw_ntxt = 0, uw_captxt = 0;
static int uw_sy = 0;   // scroll offset while drawing
static void uw_op(int64_t a, int64_t b, int64_t c, int64_t d, int64_t e, int64_t f, int64_t g, int64_t h) {
    if (uw_nops + 8 > uw_capops) { uw_capops = uw_capops ? uw_capops * 2 : 512; uw_ops = realloc(uw_ops, (size_t)uw_capops * sizeof(int64_t)); }
    int64_t* o = uw_ops + uw_nops; o[0] = a; o[1] = b; o[2] = c; o[3] = d; o[4] = e; o[5] = f; o[6] = g; o[7] = h; uw_nops += 8;
}
static void uw_rect(int x, int y, int w, int h, int c) { uw_op(1, x, y - uw_sy, w, h, c, 0, 0); }
static void uw_frame(int x, int y, int w, int h, int c) { uw_op(2, x, y - uw_sy, w, h, c, 0, 0); }
static void uw_line(int x1, int y1, int x2, int y2, int c) { uw_op(3, x1, y1 - uw_sy, x2, y2 - uw_sy, c, 0, 0); }
static void uw_text(int x, int y, int w, int h, const char* s, int c, int size, int flags) {
    if (uw_ntxt == uw_captxt) { uw_captxt = uw_captxt ? uw_captxt * 2 : 64; uw_txt = realloc(uw_txt, (size_t)uw_captxt * sizeof(dv_text)); }
    uw_txt[uw_ntxt] = dv_text_new(s, (int64_t)strlen(s));
    uw_op(4, x, y - uw_sy, w, h, c, size | (flags << 8), uw_ntxt); uw_ntxt++;
}
static int64_t uw_slider_val(const uw_node* n) { return uw_drag && uw_is(n, uw_drag) ? uw_drag_val : n->ival; }
static void uw_draw(uw_node* n) {
    if (n->y + n->h < uw_sy || n->y > uw_sy + uw_H) { if (n->t != UW_COL && n->t != UW_ROW && n->t != UW_BOX && n->t != UW_TABLE) return; }
    switch (n->t) {
        case UW_TEXT: { char** l; int k = uw_wrap(n->text, UW_FS, 0, n->w, &l); for (int i = 0; i < k; i++) uw_text(n->x, n->y + i * UW_LH, n->w, UW_LH, l[i], UW_FG, UW_FS, 16); uw_free_lines(l, k); break; }
        case UW_HEAD: uw_text(n->x, n->y + 6, n->w, 29, n->text, UW_FG, 20, 1); break;
        case UW_BUTTON: {
            int down = uw_press && uw_is(n, uw_press);
            uw_rect(n->x, n->y, n->w, n->h, down ? UW_ACC : UW_CARD); uw_frame(n->x, n->y, n->w, n->h, down ? UW_ACC : UW_LINE);
            uw_text(n->x + 4, n->y, n->w - 8, n->h, n->text, down ? 0xffffff : UW_FG, UW_FS, 2); break;
        }
        case UW_INPUT: {
            int f = uw_focus && uw_is(n, uw_focus);
            const char* v = f && uw_ed ? uw_ed : n->value;
            uw_rect(n->x, n->y, n->w, n->h, UW_CARD);
            uw_frame(n->x, n->y, n->w, n->h, f ? UW_ACC : UW_LINE);
            if (f) uw_frame(n->x - 1, n->y - 1, n->w + 2, n->h + 2, UW_ACC);
            int iw = n->w - 18;
            if (!v[0] && !f) { uw_text(n->x + 9, n->y, iw, n->h, n->hint, UW_MUT, UW_FS, 16); break; }
            char* before = malloc((size_t)(f ? uw_cur : 0) + 1); memcpy(before, v, (size_t)(f ? uw_cur : 0)); before[f ? uw_cur : 0] = 0;
            int cx = uw_tw(before, UW_FS, 0);
            if (f && cx > iw - 2) {   // the cursor would leave the field: show the text up to it, right-aligned
                uw_text(n->x + 9, n->y, iw, n->h, before, UW_FG, UW_FS, 4 | 16); cx = iw - 2;
            } else uw_text(n->x + 9, n->y, iw, n->h, v, UW_FG, UW_FS, 16);
            if (f) uw_line(n->x + 9 + cx, n->y + 8, n->x + 9 + cx, n->y + n->h - 8, UW_FG);
            free(before); break;
        }
        case UW_CHECK: {
            int bx = n->x, by = n->y + (n->h - 16) / 2;
            uw_rect(bx, by, 16, 16, n->on ? UW_ACC : UW_CARD); uw_frame(bx, by, 16, 16, n->on ? UW_ACC : UW_MUT);
            if (n->on) { uw_line(bx + 3, by + 8, bx + 6, by + 12, 0xffffff); uw_line(bx + 6, by + 12, bx + 13, by + 4, 0xffffff); }
            uw_text(n->x + 22, n->y, n->w - 22, n->h, n->text, UW_FG, UW_FS, 0); break;
        }
        case UW_SLIDER: {
            int tw = n->w - 34 - UW_GAP, ty = n->y + n->h / 2;
            int64_t v = uw_slider_val(n), span = n->hi > n->lo ? n->hi - n->lo : 1;
            int kx = n->x + 7 + (int)((v - n->lo) * (tw - 14) / span);
            uw_rect(n->x, ty - 2, tw, 4, UW_LINE); uw_rect(n->x, ty - 2, kx - n->x, 4, UW_ACC);
            uw_rect(kx - 7, ty - 7, 14, 14, UW_ACC);
            char num[32]; snprintf(num, sizeof num, "%lld", (long long)v);
            uw_text(n->x + tw + UW_GAP, n->y, 34, n->h, num, UW_MUT, UW_FS, 4); break;
        }
        case UW_SELECT: {
            int f = uw_focus && uw_is(n, uw_focus);
            uw_rect(n->x, n->y, n->w, n->h, UW_CARD); uw_frame(n->x, n->y, n->w, n->h, f ? UW_ACC : UW_LINE);
            uw_text(n->x + 9, n->y, n->w - 34, n->h, n->value, UW_FG, UW_FS, 0);
            { int ax = n->x + n->w - 18, ay = n->y + n->h / 2 - 2;   // the arrow as lines: no font has to carry it
              uw_line(ax - 4, ay, ax, ay + 4, UW_MUT); uw_line(ax, ay + 4, ax + 5, ay - 1, UW_MUT); }
            break;
        }
        case UW_PROGRESS: {
            uw_rect(n->x, n->y, n->w, n->h, UW_LINE);
            int64_t tot = n->total > 0 ? n->total : 1, v = n->ival < 0 ? 0 : n->ival > tot ? tot : n->ival;
            uw_rect(n->x, n->y, (int)(v * n->w / tot), n->h, UW_ACC); break;
        }
        case UW_ROW: case UW_COL: for (int i = 0; i < n->nkids; i++) uw_draw(&n->kids[i]); break;
        case UW_BOX: {
            int top = n->text[0] ? 8 : 0;
            uw_rect(n->x, n->y + top, n->w, n->h - top, UW_CARD); uw_frame(n->x, n->y + top, n->w, n->h - top, UW_LINE);
            if (top) { int tw = uw_tw(n->text, 13, 0); uw_rect(n->x + 8, n->y, tw + 12, 16, UW_CARD); uw_text(n->x + 14, n->y, tw + 2, 16, n->text, UW_MUT, 13, 0); }
            for (int i = 0; i < n->nkids; i++) uw_draw(&n->kids[i]);
            break;
        }
        case UW_TABLE: {
            int cx = n->x;
            if (n->nhead) {
                for (int c = 0; c < n->nhead && c < n->ncol; c++) { uw_text(cx + 10, n->y, n->colw[c] - 20, 31, n->head[c], UW_MUT, 13, 1); cx += n->colw[c]; }
                uw_line(n->x, n->y + 30, n->x + n->w, n->y + 30, UW_LINE);
            }
            for (int r = 0; r < n->nkids; r++) {
                uw_node* row = &n->kids[r];
                if (row->y + row->h >= uw_sy && row->y <= uw_sy + uw_H) {
                    if (row->t == UW_ROW) for (int c = 0; c < row->nkids; c++) uw_draw(&row->kids[c]); else uw_draw(row);
                }
                uw_line(n->x, row->y + row->h - 1, n->x + n->w, row->y + row->h - 1, UW_LINE);
            }
            break;
        }
        case UW_HTML: uw_text(n->x, n->y, n->w, n->h, "[HTML: only in the browser]", UW_MUT, UW_FS, 0); break;
        default: uw_text(n->x, n->y, n->w, n->h, "[?]", UW_MUT, UW_FS, 0);
    }
}
static uw_node* uw_find_open(void) { return uw_open ? uw_find(uw_root, uw_open, UW_SELECT) : NULL; }
static void uw_paint(void) {
    if (!uw_on) return;
    uw_nops = 0;
    for (int64_t i = 0; i < uw_ntxt; i++) dv_text_free(uw_txt[i]);
    uw_ntxt = 0;
    int lw = uw_W - 32 > 1100 ? 1100 : uw_W - 32, lx = (uw_W - lw) / 2;
    if (lw < 40) lw = 40;
    if (uw_root) { uw_prepare(uw_root); uw_layout(uw_root, lx, 16, lw); uw_content = uw_root->h + 32; }
    else uw_content = 0;
    int maxs = uw_content - uw_H; if (maxs < 0) maxs = 0;
    if (uw_scroll > maxs) uw_scroll = maxs; if (uw_scroll < 0) uw_scroll = 0;
    uw_sy = 0; uw_rect(0, 0, uw_W, uw_H, UW_BG);
    uw_sy = uw_scroll;
    if (uw_root) uw_draw(uw_root);
    uw_node* s = uw_find_open();
    if (s) {   // the open list of a select, over everything
        int ih = 30, top = s->y + s->h + 2;
        if (top + ih * s->nopt - uw_sy > uw_H && s->y - 2 - ih * s->nopt - uw_sy >= 0) top = s->y - 2 - ih * s->nopt;
        uw_rect(s->x, top, s->w, ih * s->nopt, UW_CARD); uw_frame(s->x, top, s->w, ih * s->nopt, UW_ACC);
        for (int i = 0; i < s->nopt; i++) {
            int cur = !strcmp(s->opts[i], s->value);
            if (cur) uw_rect(s->x + 1, top + i * ih + 1, s->w - 2, ih - 2, UW_ACC);
            uw_text(s->x + 9, top + i * ih, s->w - 18, ih, s->opts[i], cur ? 0xffffff : UW_FG, UW_FS, 0);
        }
    }
    uw_sy = 0;
    if (uw_content > uw_H) {   // where we are on a long page
        int bh = uw_H * uw_H / uw_content; if (bh < 24) bh = 24;
        int by = (int)((int64_t)uw_scroll * (uw_H - bh) / (uw_content - uw_H));
        uw_rect(uw_W - 6, by, 4, bh, UW_LINE);
    }
    dv_cdraw(uw_ops, uw_nops, uw_txt, uw_ntxt);
}

// ---- what the user does
static uw_node* uw_hit(uw_node* n, int x, int y) {
    if (x < n->x || x >= n->x + n->w || y < n->y || y >= n->y + n->h) return NULL;
    for (int i = 0; i < n->nkids; i++) {
        uw_node* k = &n->kids[i];
        if (n->t == UW_TABLE && k->t == UW_ROW) { for (int c = 0; c < k->nkids; c++) { uw_node* r = uw_hit(&k->kids[c], x, y); if (r) return r; } continue; }
        uw_node* r = uw_hit(k, x, y); if (r) return r;
    }
    return n;
}
static int uw_cursor_at(const char* v, int px) {   // the byte where a click at px (from the text start) lands
    int best = 0, n = (int)strlen(v);
    for (int i = 1; i <= n; i++) {
        if (i < n && ((unsigned char)v[i] & 0xC0) == 0x80) continue;
        char* s = malloc((size_t)i + 1); memcpy(s, v, (size_t)i); s[i] = 0;
        int w = uw_tw(s, UW_FS, 0); free(s);
        int wp = 0; { char* s2 = malloc((size_t)best + 1); memcpy(s2, v, (size_t)best); s2[best] = 0; wp = uw_tw(s2, UW_FS, 0); free(s2); }
        if (px >= (wp + w) / 2) best = i; else break;
    }
    return best;
}
static void uw_focus_on(uw_node* n) {
    char* k = n ? uw_key(n) : NULL;
    if (!(k && uw_focus && !strcmp(k, uw_focus))) { uw_forget_sent(); free(uw_ed); uw_ed = NULL; }
    free(uw_focus); uw_focus = k;
    if (n && n->t == UW_INPUT && !uw_ed) { uw_ed = strdup(n->value); uw_cur = (int)strlen(uw_ed); }
}
static void uw_controls(uw_node* n, uw_node** out, int* k, int cap) {   // fields and selects, in order (Tab)
    if ((n->t == UW_INPUT || n->t == UW_SELECT) && *k < cap) out[(*k)++] = n;
    for (int i = 0; i < n->nkids; i++) uw_controls(&n->kids[i], out, k, cap);
}
static int64_t uw_slider_from_x(const uw_node* n, int x) {
    int tw = n->w - 34 - UW_GAP; int64_t span = n->hi - n->lo;
    int64_t d = tw - 14 > 1 ? tw - 14 : 1, px = x - n->x - 7;
    int64_t v = n->lo + (px * span + (px >= 0 ? d / 2 : -d / 2)) / d;   // nearest value: a click on the knob keeps it
    return v < n->lo ? n->lo : v > n->hi ? n->hi : v;
}
static void uw_slide(uw_node* n, int x) {
    int64_t v = uw_slider_from_x(n, x);
    if (v == uw_drag_val) return;
    uw_drag_val = v; char num[32]; snprintf(num, sizeof num, "%lld", (long long)v);
    char* k = uw_key(n); uw_send("change:", k, num); free(k);
}
static void uw_edit(const char* key) {
    if (!uw_ed) return;
    int n = (int)strlen(uw_ed);
    if (!strcmp(key, "BACKSPACE") && uw_cur > 0) { int a = uw_cur - 1; while (a > 0 && ((unsigned char)uw_ed[a] & 0xC0) == 0x80) a--; memmove(uw_ed + a, uw_ed + uw_cur, (size_t)(n - uw_cur + 1)); uw_cur = a; uw_send_edit(); }
    else if (!strcmp(key, "DEL") && uw_cur < n) { int b = uw_cur + 1; while (b < n && ((unsigned char)uw_ed[b] & 0xC0) == 0x80) b++; memmove(uw_ed + uw_cur, uw_ed + b, (size_t)(n - b + 1)); uw_send_edit(); }
    else if (!strcmp(key, "LEFT") && uw_cur > 0) { uw_cur--; while (uw_cur > 0 && ((unsigned char)uw_ed[uw_cur] & 0xC0) == 0x80) uw_cur--; }
    else if (!strcmp(key, "RIGHT") && uw_cur < n) { uw_cur++; while (uw_cur < n && ((unsigned char)uw_ed[uw_cur] & 0xC0) == 0x80) uw_cur++; }
    else if (!strcmp(key, "HOME")) uw_cur = 0;
    else if (!strcmp(key, "END")) uw_cur = n;
    else if (!strcmp(key, "ctrl+U")) { uw_ed[0] = 0; uw_cur = 0; uw_send_edit(); }
}
static void uw_type(const char* s) {
    if (!uw_ed) return;
    size_t n = strlen(uw_ed), k = strlen(s);
    uw_ed = realloc(uw_ed, n + k + 1);
    memmove(uw_ed + uw_cur + k, uw_ed + uw_cur, n - (size_t)uw_cur + 1); memcpy(uw_ed + uw_cur, s, k); uw_cur += (int)k;
    uw_send_edit();
}
static void uw_event(const char* ev) {
    int x = 0, y = 0, r = 0;
    if (!strncmp(ev, "closed", 6)) { dv_ui_qpush("closed", 6); return; }
    if (!strncmp(ev, "size ", 5)) { sscanf(ev + 5, "%d %d", &uw_W, &uw_H); uw_paint(); return; }
    if (!strncmp(ev, "wheel ", 6)) { sscanf(ev + 6, "%d %d %d", &x, &y, &r); uw_scroll += r ? -60 : 60; uw_set(&uw_open, NULL); uw_paint(); return; }
    if (!strncmp(ev, "char ", 5)) { if (uw_ed) { uw_type(ev + 5); uw_paint(); } return; }
    if (!strncmp(ev, "key ", 4)) {
        const char* k = ev + 4;
        if (!strcmp(k, "ESC")) { uw_set(&uw_open, NULL); uw_paint(); return; }
        if (!strcmp(k, "TAB") || !strcmp(k, "shift+TAB")) {
            uw_node* all[256]; int n = 0; if (uw_root) uw_controls(uw_root, all, &n, 256);
            if (!n) return;
            int at = -1; for (int i = 0; i < n; i++) if (uw_focus && uw_is(all[i], uw_focus)) at = i;
            int to = k[0] == 's' ? (at <= 0 ? n - 1 : at - 1) : (at + 1) % n;
            uw_set(&uw_open, NULL); uw_focus_on(all[to]); uw_paint(); return;
        }
        uw_node* s = uw_find_open();
        if (s && (!strcmp(k, "UP") || !strcmp(k, "DOWN") || !strcmp(k, "ENTER"))) {
            int i = 0; for (; i < s->nopt; i++) if (!strcmp(s->opts[i], s->value)) break;
            if (!strcmp(k, "ENTER")) { uw_set(&uw_open, NULL); uw_paint(); return; }
            i += !strcmp(k, "UP") ? -1 : 1; if (i < 0) i = 0; if (i >= s->nopt) i = s->nopt - 1;
            if (i >= 0 && i < s->nopt && strcmp(s->opts[i], s->value)) { uw_set(&s->value, s->opts[i]); char* key = uw_key(s); uw_send("change:", key, s->opts[i]); free(key); }
            uw_paint(); return;
        }
        if (uw_ed) { uw_edit(k); uw_paint(); return; }
        if (!strcmp(k, "PGDN") || !strcmp(k, "DOWN")) { uw_scroll += !strcmp(k, "DOWN") ? 60 : uw_H - 60; uw_paint(); }
        if (!strcmp(k, "PGUP") || !strcmp(k, "UP")) { uw_scroll -= !strcmp(k, "UP") ? 60 : uw_H - 60; uw_paint(); }
        if (!strcmp(k, "HOME")) { uw_scroll = 0; uw_paint(); }
        if (!strcmp(k, "END")) { uw_scroll = uw_content; uw_paint(); }
        return;
    }
    if (!strncmp(ev, "move ", 5)) {
        if (!uw_drag) return;
        sscanf(ev + 5, "%d %d", &x, &y);
        uw_node* n = uw_find(uw_root, uw_drag, UW_SLIDER);
        if (n) { uw_slide(n, x); uw_paint(); }
        return;
    }
    if (!strncmp(ev, "up ", 3)) {
        sscanf(ev + 3, "%d %d", &x, &y);
        if (uw_press) {
            uw_node* n = uw_root ? uw_hit(uw_root, x, y + uw_scroll) : NULL;
            if (n && n->t == UW_BUTTON && uw_is(n, uw_press)) uw_send("click:", uw_press, NULL);
            uw_set(&uw_press, NULL);
        }
        uw_set(&uw_drag, NULL);
        uw_paint(); return;
    }
    if (!strncmp(ev, "down ", 5)) {
        sscanf(ev + 5, "%d %d %d", &x, &y, &r);
        if (r) return;
        int py = y + uw_scroll;
        uw_node* s = uw_find_open();
        if (s) {
            int ih = 30, top = s->y + s->h + 2;
            if (top + ih * s->nopt - uw_scroll > uw_H && s->y - 2 - ih * s->nopt - uw_scroll >= 0) top = s->y - 2 - ih * s->nopt;
            uw_set(&uw_open, NULL);
            if (x >= s->x && x < s->x + s->w && py >= top && py < top + ih * s->nopt) {
                int i = (py - top) / ih;
                if (strcmp(s->opts[i], s->value)) { uw_set(&s->value, s->opts[i]); char* key = uw_key(s); uw_send("change:", key, s->opts[i]); free(key); }
            }
            uw_paint(); return;
        }
        uw_node* n = uw_root ? uw_hit(uw_root, x, py) : NULL;
        if (!n) { uw_focus_on(NULL); uw_paint(); return; }
        switch (n->t) {
            case UW_BUTTON: free(uw_press); uw_press = uw_key(n); break;
            case UW_INPUT: uw_focus_on(n); uw_cur = uw_cursor_at(uw_ed, x - n->x - 9); break;
            case UW_CHECK: { n->on = !n->on; char* k = uw_key(n); uw_send("change:", k, n->on ? "true" : "false"); free(k); break; }
            case UW_SLIDER: free(uw_drag); uw_drag = uw_key(n); uw_drag_val = n->ival; uw_slide(n, x); break;
            case UW_SELECT: uw_focus_on(n); free(uw_open); uw_open = uw_key(n); break;
            default: uw_focus_on(NULL);
        }
        uw_paint(); return;
    }
}

// ---- a new tree from the program
static void uw_seen_add(uw_node* n, char*** l, int* k, int* cap) {
    if (n->t == UW_INPUT) { if (*k == *cap) { *cap = *cap ? *cap * 2 : 16; *l = realloc(*l, (size_t)*cap * sizeof(char*)); } (*l)[(*k)++] = uw_key(n); }
    for (int i = 0; i < n->nkids; i++) uw_seen_add(&n->kids[i], l, k, cap);
}
static uw_node* uw_first_new_input(uw_node* n) {
    if (n->t == UW_INPUT) {
        char* k = uw_key(n); int old = 0;
        for (int i = 0; i < uw_nseen; i++) if (!strcmp(uw_seen[i], k)) old = 1;
        free(k); if (!old) return n;
    }
    for (int i = 0; i < n->nkids; i++) { uw_node* r = uw_first_new_input(&n->kids[i]); if (r) return r; }
    return NULL;
}
static uw_node* uw_input_named(uw_node* n, const char* name) {
    if (n->t == UW_INPUT && (!name || !strcmp(n->id, name))) return n;
    for (int i = 0; i < n->nkids; i++) { uw_node* r = uw_input_named(&n->kids[i], name); if (r) return r; }
    return NULL;
}
static void uw_tree(const char* json, size_t n) {
    uw_js j = { json, json + n };
    uw_node* t = calloc(1, sizeof(uw_node)); uw_obj(&j, t);
    if (uw_root) { uw_free_kids(uw_root); free(uw_root); }
    uw_root = t;
    // focus, as the page does it: a text field that was not on the previous screen; else the same control;
    // else a field with the same id (another row); else the first field
    uw_node* to = uw_first_new_input(t); int same = 0;
    if (!to && uw_focus) {
        to = uw_find(t, uw_focus, 0);
        if (to && to->t != UW_INPUT && to->t != UW_SELECT) to = NULL;
        same = to != NULL;
        if (!to) { char* name = strdup(uw_focus); char* nl = strchr(name, '\n'); if (nl) *nl = 0; to = uw_input_named(t, name); free(name); }
        if (!to) to = uw_input_named(t, NULL);
    }
    if (to && same && to->t == UW_INPUT && uw_ed) {
        int ours = !strcmp(to->value, uw_ed);   // the program echoed what we typed (or an older value of it): keep typing
        for (int i = 0; i < uw_nsent && !ours; i++) if (!strcmp(uw_sent[i], to->value)) ours = 1;
        if (!ours) { free(uw_ed); uw_ed = strdup(to->value); uw_cur = (int)strlen(uw_ed); uw_forget_sent(); }
    } else if (to) { free(uw_focus); uw_focus = NULL; uw_focus_on(to); }
    else { free(uw_focus); uw_focus = NULL; free(uw_ed); uw_ed = NULL; uw_forget_sent(); }
    if (uw_open && !uw_find(t, uw_open, UW_SELECT)) uw_set(&uw_open, NULL);
    for (int i = 0; i < uw_nseen; i++) free(uw_seen[i]);
    free(uw_seen); uw_seen = NULL; uw_nseen = 0; { int cap = 0; uw_seen_add(t, &uw_seen, &uw_nseen, &cap); }
    uw_paint();
}

static int uw_open_window(const char* title) {
    dv_cui = 1; dv_cchars = 1;
    dv_text t = { (char*)title, (int64_t)strlen(title) };
    if (!dv_canvas_open(t, uw_W, uw_H)) { dv_cui = 0; dv_cchars = 0; return 0; }
    uw_W = dv_clw; uw_H = dv_clh;
    uw_on = 1;
    uw_paint();
    return 1;
}
static void uw_pump(int wait_ms) {   // window events -> ui events; waits at most wait_ms for the first
    int first = 1;
    for (;;) {
        dv_text e = dv_canvas_event_raw(first ? wait_ms : 0);
        first = 0;
        if (e.n == 4 && !memcmp(e.p, "tick", 4)) { dv_text_free(e); return; }
        char* s = malloc((size_t)e.n + 1); memcpy(s, e.p, (size_t)e.n); s[e.n] = 0; dv_text_free(e);
        int closed = !strcmp(s, "closed");
        uw_event(s); free(s);
        if (closed) { uw_on = 0; return; }
    }
}
