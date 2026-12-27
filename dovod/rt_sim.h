// ---- examples of functions with effects: a small world in memory. Test builds only; nothing here touches the real one.
typedef struct sim_file { dv_text path, data; struct sim_file* next; } sim_file;
static sim_file* sim_files;
static bool sim_full, sim_has_rand;
static int64_t sim_now, sim_rand, sim_line;
static L_Text sim_args, sim_lines, sim_out;
static void sim_reset(void) {      // the world of an example that says nothing: no files, no input, time 0
    while (sim_files) { sim_file* p = sim_files; sim_files = p->next; dv_text_free(p->path); dv_text_free(p->data); free(p); }
    L_Text_free(sim_args); L_Text_free(sim_lines); L_Text_free(sim_out);
    sim_args = sim_lines = sim_out = (L_Text){0};
    sim_full = sim_has_rand = false; sim_now = sim_rand = sim_line = 0;
}
static sim_file* sim_find(dv_text path) {
    for (sim_file* p = sim_files; p; p = p->next) if (dv_text_eq(path, p->path)) return p;
    return NULL;
}
static void sim_put(dv_text path, dv_text data) {
    dv_text d = dv_text_copy(data);
    sim_file* p = sim_find(path);
    if (p) { dv_text_free(p->data); p->data = d; return; }
    p = dv_alloc(sizeof *p);
    *p = (sim_file){dv_text_copy(path), d, sim_files};
    sim_files = p;
}
static O_Text sim_read_file(dv_text path) {
    sim_file* p = sim_find(path); O_Text r = {0};
    if (p) { r.v = dv_text_copy(p->data); r.has = true; }
    return r;
}
static bool sim_write_file(dv_text path, dv_text data) { if (sim_full) return false; sim_put(path, data); return true; }
static void sim_print(dv_text t) { L_Text_push(&sim_out, dv_text_copy(t)); }
static O_Text sim_read_line(void) {
    O_Text r = {0};
    if (sim_line < sim_lines.n) { r.v = dv_text_copy(sim_lines.p[sim_line++]); r.has = true; }
    return r;
}
static int64_t sim_rand_int(int64_t lo, int64_t hi, const char* loc) {
    if (lo > hi) dv_trap("rand_int: lo > hi", loc);
    if (!sim_has_rand) return lo;
    if (sim_rand < lo || sim_rand > hi) dv_trap("the example's `rand` is outside lo..hi of this rand_int", loc);
    return sim_rand;
}
static bool sim_file_is(int ex, dv_text path, dv_text want, bool report) {
    sim_file* p = sim_find(path);
    if (p && dv_text_eq(p->data, want)) return true;
    if (report) {
        dv_buf g = {0}, w = {0};
        dv_buf_puts(&g, p ? "file " : "no file "); dv_text_show(&g, path);
        if (p) { dv_buf_puts(&g, " = "); dv_text_show(&g, p->data); }
        dv_text_show(&w, want);
        printf("EX\t%d\tfail\t%s\t%s\n", ex, g.p, w.p); free(g.p); free(w.p);
    }
    return false;
}
