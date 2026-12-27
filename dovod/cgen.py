"""Dovod: C code generator. Value semantics: every heap value has exactly one owner.

Expression results are either *owned* (fresh; must be moved into a place or parked in a scope temp)
or *borrowed* (a view of a variable/field; copied when stored). No references exist in the language,
so a borrow can only be invalidated inside the statement that made it; loops and matches that mutate
what they look at take a snapshot (decided by the checker).
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
SC = {'Int': 'int64_t', 'Float': 'double', 'Bool': 'bool', 'Text': 'dv_text', 'Void': 'void', 'Never': 'void'}
PF = {'Int': 'dv_int', 'Float': 'dv_float', 'Bool': 'dv_bool', 'Text': 'dv_text'}
ALWAYS = [('Opt', 'Int'), ('Opt', 'Float'), ('Opt', 'Text'), ('List', 'Text')]

SIMPLE = {
    'find': 'dv_find({0}, {1})', 'contains': '(dv_find_raw({0}, {1}) >= 0)',
    'starts_with': 'dv_starts({0}, {1})', 'ends_with': 'dv_ends({0}, {1})',
    'split': 'dv_split({0}, {1}, {L})', 'join': 'dv_join({0}, {1})', 'trim': 'dv_trim({0})',
    'replace': 'dv_replace({0}, {1}, {2}, {L})', 'byte': 'dv_byte({0}, {1}, {L})',
    'from_byte': 'dv_from_byte({0}, {L})', 'parse_int': 'dv_parse_int({0})',
    'parse_float': 'dv_parse_float({0})', 'float': '((double)({0}))', 'trunc': 'dv_trunc({0}, {L})',
    'sqrt': 'sqrt({0})', 'near': '(fabs(({0}) - ({1})) <= ({2}))', 'trap': 'dv_trap_text({0}, {L})',
    'print': 'dv_print({0})', 'read_line': 'dv_read_line()', 'read_file': 'dv_read_file({0})',
    'write_file': 'dv_write_file({0}, {1})', 'args': 'dv_args()', 'now_ms': 'dv_now_ms()',
    'rand_int': 'dv_rand_int({0}, {1}, {L})',
}


def cstr(s):
    out = []
    for b in s.encode('utf-8'):
        if 32 <= b < 127 and b not in (34, 92, 63):
            out.append(chr(b))
        else:
            out.append('\\%03o' % b)
    return '"' + ''.join(out) + '"'


def mg(t):
    if isinstance(t, tuple) and t[0] == 'Map':
        return 'M_' + mg(t[1]) + '_' + mg(t[2])
    if isinstance(t, tuple):
        return ('L_' if t[0] == 'List' else 'O_') + mg(t[1])
    return t


def is_map(t):
    return isinstance(t, tuple) and t[0] == 'Map'


def cty(t):
    if isinstance(t, tuple):
        return mg(t)
    return SC.get(t) or 'T_' + t


def pf(t):
    return PF.get(t) or cty(t)


STAND_IN = {'print': 'sim_print({0})', 'read_line': 'sim_read_line()', 'read_file': 'sim_read_file({0})',
            'write_file': 'sim_write_file({0}, {1})', 'args': 'L_Text_copy(sim_args)', 'now_ms': 'sim_now',
            'rand_int': 'sim_rand_int({0}, {1}, {L})'}      # rt_sim.h


class Scope:
    def __init__(self, kind):
        self.kind, self.owned = kind, []


def native_source(path, seen=None):
    """a module's native file, with `#include "file"` of files next to it (or `../other/file.h`, another
    module's) put in place, recursively, each file once: the program is one C file, so data such as a font
    travels inside it"""
    seen = set() if seen is None else seen
    seen.add(os.path.abspath(path))
    out = []
    for ln in open(path, encoding='utf-8').read().split('\n'):
        m = re.fullmatch(r'\s*#include\s+"((?:\.\./[A-Za-z0-9_-]+/)?[A-Za-z0-9_.-]+)"\s*', ln)
        inc = m and os.path.abspath(os.path.join(os.path.dirname(path), m.group(1)))
        if inc and os.path.isfile(inc):
            out.append('' if inc in seen else native_source(inc, seen))
        else:
            out.append(ln)
    return '\n'.join(out)


class CGen:
    def __init__(self, ck, mode, target='native', exports=()):
        self.ck, self.mode, self.target = ck, mode, target
        self.exports = list(exports)   # --target wasm: pure Text -> Text functions the page may call
        self.stubs = []          # extern functions whose module has no native code for this target
        self.types = []          # composite (tuple) types in registration order
        self.heap_cache = {}
        self.n = 0
        self.cov = []            # id -> (fn, line, kind, counts)
        self.exs = []            # (fn name, expr node)
        self.buf, self.declbuf, self.scopes = [], [], []
        self.fn = None
        self.mut_on = False      # generating the body of a function whose examples can judge mutants
        self.bmuts = []          # body mutants: {'fn', 'line', 'col', 'what'}; id = index + 1
        self.scenario = None
        self.trace = False
        self.probe = None        # a set of function names: run only their examples, no strength phase
        for t in ALWAYS:
            self.reg(t)
        for fs in ck.records.values():
            for _, t in fs:
                self.reg(t)
        for vs in ck.enums.values():
            for _, fs in vs:
                for _, t in fs:
                    self.reg(t)

    # -- types
    def reg(self, t):
        if is_map(t):
            if t not in self.types:
                for c in (t[1], t[2], ('Opt', t[2]), ('List', t[1]), ('List', t[2])):
                    self.reg(c)
                self.types.append(t)
            return t
        if isinstance(t, tuple):
            self.reg(t[1])
            if t not in self.types:
                self.types.append(t)
        return t

    def heap(self, t):
        if t in self.heap_cache:
            return self.heap_cache[t]
        if t == 'Text' or (isinstance(t, tuple) and t[0] in ('List', 'Map')):
            r = True
        elif isinstance(t, tuple):
            r = self.heap(t[1])
        elif t in self.ck.records:
            self.heap_cache[t] = False
            r = any(self.heap(ft) for _, ft in self.ck.records[t])
        elif t in self.ck.enums:
            self.heap_cache[t] = False
            r = any(self.heap(ft) for _, fs in self.ck.enums[t] for _, ft in fs)
        else:
            r = False
        self.heap_cache[t] = r
        return r

    def cty(self, t):
        self.reg(t)
        return cty(t)

    def copy(self, t, x):
        return f"{pf(self.reg(t))}_copy({x})" if self.heap(t) else x

    def free(self, t, x):
        return f"{pf(self.reg(t))}_free({x});" if self.heap(t) else ''

    def eq(self, t, a, b):
        if t in ('Int', 'Float', 'Bool'):
            return f"({a} == {b})"
        return f"{pf(self.reg(t))}_eq({a}, {b})"

    def show(self, t, b, x):
        return f"{pf(self.reg(t))}_show({b}, {x});"

    def gen_types(self):
        ck = self.ck
        fw, lists, structs, protos, bodies = [], [], [], [], []
        named = list(ck.records) + list(ck.enums)
        i = 0
        while i < len(self.types):  # registration may grow while iterating
            i += 1
        for t in named + self.types:
            fw.append(f"typedef struct {cty(t)} {cty(t)};")
        for t in self.types:
            if t[0] == 'List':
                lists.append(f"struct {cty(t)} {{ {cty(t[1])}* p; int64_t n, cap; }};")
            elif t[0] == 'Map':   # dense entries in insertion order + an open-addressing index (0 empty, -1 removed, i+1)
                lists.append(f"struct {cty(t)} {{ {cty(t[1])}* k; {cty(t[2])}* v; int64_t* s; int64_t n, cap, ns, used; }};")
        done = set()

        def deps(t):
            if isinstance(t, tuple):
                if t[0] == 'Map':
                    return []
                return [t[1]] if (t[0] == 'Opt' and (isinstance(t[1], tuple) or t[1] not in SC)) else []
            fts = [ft for _, ft in ck.records[t]] if t in ck.records else \
                [ft for _, fs in ck.enums[t] for _, ft in fs]
            return [ft for ft in fts if (isinstance(ft, tuple) and ft[0] == 'Opt') or
                    (not isinstance(ft, tuple) and ft not in SC)]

        def emit_struct(t):
            if t in done or (isinstance(t, tuple) and t[0] in ('List', 'Map')):
                return
            done.add(t)
            for d in deps(t):
                emit_struct(d)
            X = cty(t)
            if isinstance(t, tuple):
                structs.append(f"struct {X} {{ bool has; {cty(t[1])} v; }};")
            elif t in ck.records:
                fs = ' '.join(f"{cty(ft)} f_{fn};" for fn, ft in ck.records[t])
                structs.append(f"struct {X} {{ {fs} }};")
            else:
                parts = []
                for v, fs in ck.enums[t]:
                    if fs:
                        parts.append("struct { " + ' '.join(f"{cty(ft)} f_{fn};" for fn, ft in fs) + f" }} V_{v};")
                u = f" union {{ {' '.join(parts)} }} u;" if parts else ''
                structs.append(f"struct {X} {{ int tag;{u} }};")

        for t in named + self.types:
            emit_struct(t)

        def fn(proto, body):
            protos.append(f"static {proto};")
            bodies.append(f"static {proto} {{ {body} }}")

        for t in named + self.types:
            X, h = cty(t), self.heap(t)
            if isinstance(t, tuple) and t[0] == 'List':
                et = t[1]
                E = cty(et)
                fe = self.free(et, 'a.p[i]')
                fn(f"{X} {X}_copy({X} a)",
                   f"{X} r; r.n = a.n; r.cap = a.n; r.p = a.n ? dv_alloc(sizeof({E}) * (size_t)a.n) : NULL; "
                   f"for (int64_t i = 0; i < a.n; i++) r.p[i] = {self.copy(et, 'a.p[i]')}; return r;")
                fn(f"void {X}_free({X} a)", (f"for (int64_t i = 0; i < a.n; i++) {{ {fe} }} " if fe else '') + "free(a.p);")
                fn(f"bool {X}_eq({X} a, {X} b)",
                   f"if (a.n != b.n) return false; for (int64_t i = 0; i < a.n; i++) "
                   f"if (!{self.eq(et, 'a.p[i]', 'b.p[i]')}) return false; return true;")
                fn(f"void {X}_push({X}* a, {E} v)",
                   f"if (a->n == a->cap) {{ a->cap = a->cap ? a->cap * 2 : 4; "
                   f"dv_mem(sizeof({E}) * (size_t)a->cap); a->p = realloc(a->p, sizeof({E}) * (size_t)a->cap); if (!a->p) dv_trap(\"out of memory\", \"runtime\"); }} "
                   f"a->p[a->n++] = v;")
                fn(f"void {X}_pop({X}* a, const char* loc)",
                   f"if (!a->n) dv_trap(\"pop from an empty list\", loc); a->n--; {self.free(et, 'a->p[a->n]')}")
                fn(f"{E}* {X}_at({X}* a, int64_t i, const char* loc)",
                   "if (i < 0 || i >= a->n) dv_trap_idx(i, a->n, loc); return &a->p[i];")
                fn(f"{E} {X}_get({X} a, int64_t i, const char* loc)",
                   "if (i < 0 || i >= a.n) dv_trap_idx(i, a.n, loc); return a.p[i];")
                fn(f"{X} {X}_concat({X} a, {X} b)",
                   f"{X} r; r.n = a.n + b.n; r.cap = r.n; r.p = r.n ? dv_alloc(sizeof({E}) * (size_t)r.n) : NULL; "
                   f"for (int64_t i = 0; i < a.n; i++) r.p[i] = {self.copy(et, 'a.p[i]')}; "
                   f"for (int64_t i = 0; i < b.n; i++) r.p[a.n + i] = {self.copy(et, 'b.p[i]')}; return r;")
                fn(f"{X} {X}_slice({X} a, int64_t i, int64_t j, const char* loc)",
                   f"if (i < 0 || j < i || j > a.n) dv_trap(\"slice bounds out of range\", loc); "
                   f"{X} r; r.n = j - i; r.cap = r.n; r.p = r.n ? dv_alloc(sizeof({E}) * (size_t)r.n) : NULL; "
                   f"for (int64_t k = 0; k < r.n; k++) r.p[k] = {self.copy(et, 'a.p[i + k]')}; return r;")
                fn(f"{X} {X}_perturb({X} a)", f"{X} r = {{0}}; for (int64_t i = 0; i < a.n; i++) {X}_push(&r, {pf(self.reg(et))}_perturb(a.p[i])); "
                                               f"{E} z = {{0}}; {X}_push(&r, z); return r;")
                if et in ('Int', 'Float', 'Text'):
                    kc = {'Int': 'dv_kcmp_i64', 'Float': 'dv_kcmp_f64', 'Text': 'dv_kcmp_text'}[et]
                    fn(f"{X} {X}_sort({X} a)",
                       f"int64_t* o = dv_key_order(a.p, a.n, {kc}); {X} r = {{0}}; "
                       f"for (int64_t i = 0; i < a.n; i++) {X}_push(&r, {self.copy(et, 'a.p[o[i]]')}); free(o); return r;")
                fn(f"void {X}_show(dv_buf* b, {X} a)",
                   f"dv_buf_puts(b, \"[\"); for (int64_t i = 0; i < a.n; i++) {{ if (i) dv_buf_puts(b, \", \"); "
                   f"{self.show(et, 'b', 'a.p[i]')} }} dv_buf_puts(b, \"]\");")
            elif is_map(t):
                self.gen_map(t, fn)
            elif isinstance(t, tuple):
                et = t[1]
                if h:
                    fn(f"{X} {X}_copy({X} a)", f"{X} r = a; if (a.has) r.v = {self.copy(et, 'a.v')}; return r;")
                    fn(f"void {X}_free({X} a)", f"if (a.has) {{ {self.free(et, 'a.v')} }}")
                fn(f"bool {X}_eq({X} a, {X} b)",
                   f"if (a.has != b.has) return false; return !a.has || {self.eq(et, 'a.v', 'b.v')};")
                fn(f"{X} {X}_perturb({X} a)", f"{X} r = {{0}}; r.has = !a.has; return r;")
                fn(f"void {X}_show(dv_buf* b, {X} a)",
                   f"if (!a.has) {{ dv_buf_puts(b, \"none\"); return; }} dv_buf_puts(b, \"some(\"); "
                   f"{self.show(et, 'b', 'a.v')} dv_buf_puts(b, \")\");")
            elif t in ck.records:
                fs = ck.records[t]
                if h:
                    fn(f"{X} {X}_copy({X} a)", f"{X} r = a; " + ' '.join(
                        f"r.f_{n} = {self.copy(ft, 'a.f_' + n)};" for n, ft in fs if self.heap(ft)) + " return r;")
                    fn(f"void {X}_free({X} a)", ' '.join(self.free(ft, 'a.f_' + n) for n, ft in fs))
                fn(f"bool {X}_eq({X} a, {X} b)",
                   "return " + ' && '.join(self.eq(ft, 'a.f_' + n, 'b.f_' + n) for n, ft in fs) + ";")
                fn(f"{X} {X}_perturb({X} a)", f"{X} r; " + ' '.join(
                    f"r.f_{n} = {pf(self.reg(ft))}_perturb(a.f_{n});" for n, ft in fs) + " return r;")
                sh = [f"dv_buf_puts(b, {cstr(t + '(')});"]
                for k, (n, ft) in enumerate(fs):
                    sh.append(f"dv_buf_puts(b, {cstr((', ' if k else '') + n + ': ')}); {self.show(ft, 'b', 'a.f_' + n)}")
                sh.append('dv_buf_puts(b, ")");')
                fn(f"void {X}_show(dv_buf* b, {X} a)", ' '.join(sh))
            else:
                vs = ck.enums[t]
                if h:
                    cp, fr = [], []
                    for k, (v, fs) in enumerate(vs):
                        hf = [(n, ft) for n, ft in fs if self.heap(ft)]
                        if hf:
                            cp.append(f"case {k}: " + ' '.join(
                                f"r.u.V_{v}.f_{n} = {self.copy(ft, f'a.u.V_{v}.f_{n}')};" for n, ft in hf) + " break;")
                            fr.append(f"case {k}: " + ' '.join(
                                self.free(ft, f'a.u.V_{v}.f_{n}') for n, ft in hf) + " break;")
                    fn(f"{X} {X}_copy({X} a)", f"{X} r = a; switch (a.tag) {{ {' '.join(cp)} default: break; }} return r;")
                    fn(f"void {X}_free({X} a)", f"switch (a.tag) {{ {' '.join(fr)} default: break; }}")
                eqs, shs = [], []
                for k, (v, fs) in enumerate(vs):
                    cond = ' && '.join(self.eq(ft, f'a.u.V_{v}.f_{n}', f'b.u.V_{v}.f_{n}') for n, ft in fs) or 'true'
                    eqs.append(f"case {k}: return {cond};")
                    sh = [f"dv_buf_puts(b, {cstr(v + ('(' if fs else ''))});"]
                    for j, (n, ft) in enumerate(fs):
                        sh.append(f"dv_buf_puts(b, {cstr((', ' if j else '') + n + ': ')}); "
                                  f"{self.show(ft, 'b', f'a.u.V_{v}.f_{n}')}")
                    if fs:
                        sh.append('dv_buf_puts(b, ")");')
                    shs.append(f"case {k}: {' '.join(sh)} break;")
                fn(f"bool {X}_eq({X} a, {X} b)",
                   f"if (a.tag != b.tag) return false; switch (a.tag) {{ {' '.join(eqs)} default: return true; }}")
                pts = []
                for k2, (v, fs) in enumerate(vs):
                    if fs:
                        pts.append(f"case {k2}: r.tag = {k2}; " + ' '.join(
                            f"r.u.V_{v}.f_{n} = {pf(self.reg(ft))}_perturb(a.u.V_{v}.f_{n});" for n, ft in fs) + " break;")
                    else:
                        pts.append(f"case {k2}: r.tag = {(k2 + 1) % len(vs)}; break;")
                fn(f"{X} {X}_perturb({X} a)", f"{X} r = {{0}}; switch (a.tag) {{ {' '.join(pts)} default: break; }} return r;")
                fn(f"void {X}_show(dv_buf* b, {X} a)", f"switch (a.tag) {{ {' '.join(shs)} default: break; }}")
        return fw + lists + structs + protos + bodies

    def gen_map(self, t, fn):
        X, kt, vt = cty(t), t[1], t[2]
        K, V = cty(kt), cty(vt)
        OV, LK, LV = cty(('Opt', vt)), cty(('List', kt)), cty(('List', vt))
        if kt == 'Int':
            H, KEQ, KCMP, KFREE, KCOPY = 'dv_hash_i64({})', '({} == {})', 'dv_kcmp_i64', '', '{}'
        else:
            H, KEQ, KCMP, KFREE, KCOPY = 'dv_hash_text({})', 'dv_text_eq({}, {})', 'dv_kcmp_text', 'dv_text_free({});', 'dv_text_copy({})'
        vfree = lambda x: self.free(vt, x)
        fn(f"int64_t {X}_slot(const {X}* m, {K} key, int64_t* idx)",
           f"*idx = -1; if (!m->ns) return -1; int64_t mask = m->ns - 1, i = (int64_t)({H.format('key')} & (uint64_t)mask), tomb = -1; "
           f"for (;;) {{ int64_t e = m->s[i]; if (e == 0) return tomb >= 0 ? tomb : i; "
           f"if (e == -1) {{ if (tomb < 0) tomb = i; }} else if ({KEQ.format('m->k[e - 1]', 'key')}) {{ *idx = e - 1; return i; }} "
           f"i = (i + 1) & mask; }}")
        fn(f"void {X}_rehash({X}* m, int64_t ns)",
           f"free(m->s); m->s = calloc((size_t)ns, sizeof(int64_t)); if (!m->s) dv_trap(\"out of memory\", \"runtime\"); "
           f"m->ns = ns; m->used = m->n; for (int64_t j = 0; j < m->n; j++) {{ int64_t i = (int64_t)({H.format('m->k[j]')} & (uint64_t)(ns - 1)); "
           f"while (m->s[i]) i = (i + 1) & (ns - 1); m->s[i] = j + 1; }}")
        fn(f"void {X}_set({X}* m, {K} key, {V} val)",   # takes ownership of key and val
           f"if ((m->used + 1) * 4 >= m->ns * 3) {{ int64_t ns = 8; while (ns * 3 <= (m->n + 1) * 8) ns *= 2; {X}_rehash(m, ns); }} "
           f"int64_t idx, sl = {X}_slot(m, key, &idx); "
           f"if (idx >= 0) {{ {vfree('m->v[idx]')} m->v[idx] = val; {KFREE.format('key')} return; }} "
           f"if (m->n == m->cap) {{ m->cap = m->cap ? m->cap * 2 : 4; dv_mem((sizeof({K}) + sizeof({V})) * (size_t)m->cap); m->k = realloc(m->k, sizeof({K}) * (size_t)m->cap); "
           f"m->v = realloc(m->v, sizeof({V}) * (size_t)m->cap); if (!m->k || !m->v) dv_trap(\"out of memory\", \"runtime\"); }} "
           f"m->k[m->n] = key; m->v[m->n] = val; if (m->s[sl] == 0) m->used++; m->s[sl] = m->n + 1; m->n++;")
        fn(f"void {X}_remove({X}* m, {K} key)",
           f"int64_t idx, sl = {X}_slot(m, key, &idx); if (idx < 0) return; int64_t last = m->n - 1, j2, sl2 = sl; "
           f"if (idx != last) sl2 = {X}_slot(m, m->k[last], &j2); "
           f"{KFREE.format('m->k[idx]')} {vfree('m->v[idx]')} m->s[sl] = -1; "
           f"if (idx != last) {{ m->k[idx] = m->k[last]; m->v[idx] = m->v[last]; m->s[sl2] = idx + 1; }} m->n--;")
        fn(f"void {X}_keytrap({K} key, const char* loc)",
           f"dv_buf b = {{0}}; dv_buf_puts(&b, \"key not in the map: \"); {self.show(kt, '&b', 'key')} "
           f"dv_text t = dv_buf_take(&b); dv_trap_text(t, loc);")
        fn(f"{V}* {X}_at({X}* m, {K} key, const char* loc)",
           f"int64_t idx; {X}_slot(m, key, &idx); if (idx < 0) {X}_keytrap(key, loc); return &m->v[idx];")
        fn(f"{V} {X}_get({X} m, {K} key, const char* loc)",
           f"int64_t idx; {X}_slot(&m, key, &idx); if (idx < 0) {X}_keytrap(key, loc); return m.v[idx];")
        fn(f"{OV} {X}_opt({X} m, {K} key)",
           f"{OV} r = {{0}}; int64_t idx; {X}_slot(&m, key, &idx); if (idx >= 0) {{ r.has = true; r.v = {self.copy(vt, 'm.v[idx]')}; }} return r;")
        fn(f"bool {X}_has({X} m, {K} key)", f"int64_t idx; {X}_slot(&m, key, &idx); return idx >= 0;")
        fn(f"{X} {X}_copy({X} a)",
           f"{X} r = a; if (!a.n && !a.ns) return r; r.cap = a.n ? a.n : 1; r.k = dv_alloc(sizeof({K}) * (size_t)r.cap); "
           f"r.v = dv_alloc(sizeof({V}) * (size_t)r.cap); for (int64_t i = 0; i < a.n; i++) {{ r.k[i] = {KCOPY.format('a.k[i]')}; "
           f"r.v[i] = {self.copy(vt, 'a.v[i]')}; }} r.s = dv_alloc(sizeof(int64_t) * (size_t)a.ns); "
           f"memcpy(r.s, a.s, sizeof(int64_t) * (size_t)a.ns); return r;")
        fn(f"void {X}_free({X} a)",
           f"for (int64_t i = 0; i < a.n; i++) {{ {KFREE.format('a.k[i]')} {vfree('a.v[i]')} }} free(a.k); free(a.v); free(a.s);")
        fn(f"bool {X}_eq({X} a, {X} b)",
           f"if (a.n != b.n) return false; for (int64_t i = 0; i < a.n; i++) {{ int64_t j; {X}_slot(&b, a.k[i], &j); "
           f"if (j < 0 || !{self.eq(vt, 'a.v[i]', 'b.v[j]')}) return false; }} return true;")
        fn(f"{LK} {X}_keys({X} a)",
           f"int64_t* o = dv_key_order(a.k, a.n, {KCMP}); {LK} r = {{0}}; "
           f"for (int64_t i = 0; i < a.n; i++) {LK}_push(&r, {KCOPY.format('a.k[o[i]]')}); free(o); return r;")
        fn(f"{LV} {X}_values({X} a)",
           f"int64_t* o = dv_key_order(a.k, a.n, {KCMP}); {LV} r = {{0}}; "
           f"for (int64_t i = 0; i < a.n; i++) {LV}_push(&r, {self.copy(vt, 'a.v[o[i]]')}); free(o); return r;")
        fn(f"{X} {X}_perturb({X} a)",
           f"{X} r = {{0}}; if (!a.n) {{ {K} zk = {{0}}; {V} zv = {{0}}; {X}_set(&r, zk, zv); return r; }} "
           f"for (int64_t i = 0; i < a.n; i++) {X}_set(&r, {KCOPY.format('a.k[i]')}, {pf(self.reg(vt))}_perturb(a.v[i])); return r;")
        fn(f"void {X}_show(dv_buf* b, {X} a)",
           f"int64_t* o = dv_key_order(a.k, a.n, {KCMP}); dv_buf_puts(b, \"{{\"); for (int64_t i = 0; i < a.n; i++) {{ "
           f"if (i) dv_buf_puts(b, \", \"); {self.show(kt, 'b', 'a.k[o[i]]')} dv_buf_puts(b, \": \"); "
           f"{self.show(vt, 'b', 'a.v[o[i]]')} }} dv_buf_puts(b, \"}}\"); free(o);")

    # -- emission plumbing
    def emit(self, s):
        if s:
            self.buf.append(s)

    def decl(self, s):
        self.declbuf.append(s)

    def name(self, p):
        self.n += 1
        return f"{p}{self.n}"

    def newtemp(self, t):
        """Zero-initialised temp owned by the current scope (freed at scope exit)."""
        x = self.name('t')
        self.decl(f"{self.cty(t)} {x} = {{0}};")
        self.scopes[-1].owned.append((x, t))
        return x

    def plain(self, t, init=None):
        """Unowned scratch variable (holds a borrow, a scalar, or a value about to be moved)."""
        x = self.name('s')
        self.decl(f"{self.cty(t)} {x} = {{0}};")
        if init is not None:
            self.emit(f"{x} = {init};")
        return x

    def detailed(self):
        return getattr(self.probe, 'locations', False)

    def loc(self, node):
        if self.detailed() and self.fn:
            return cstr(f"{self.fn.name}:{node.line}:{node.col}")
        return cstr(f"{os.path.basename(node.file)}:{node.line}")

    def newcov(self, line, kind, stmts=None):
        trap_only = bool(stmts) and stmts[0].k == 'ExprStmt' and stmts[0].e.k == 'Call' and stmts[0].e.name == 'trap'
        self.cov.append({'fn': self.fn.name if self.fn else '?', 'line': line, 'kind': kind, 'skip': trap_only})
        return len(self.cov) - 1

    def frees(self, scopes, skip=None):
        for sc in reversed(scopes):
            for x, t in reversed(sc.owned):
                if x != skip:
                    self.emit(self.free(t, x))

    def newmut(self, node, what):
        self.bmuts.append({'fn': self.fn.name, 'file': node.file, 'line': node.line, 'col': node.col, 'what': what})
        return len(self.bmuts)

    def alt(self, node, what, normal, mutant):
        """`normal`, or — when this body mutant is switched on — `mutant`."""
        if not self.mut_on:
            return normal
        return f"(dv_bm == {self.newmut(node, what)} ? {mutant} : {normal})"

    # -- expressions
    def val(self, e, sink=False):
        c, owned = self.g(e)
        t = e.ty
        if not self.heap(t):
            return c
        if sink:
            return c if owned else self.copy(t, c)
        if owned:
            tmp = self.newtemp(t)
            self.emit(f"{tmp} = {c};")
            return tmp
        return c

    def g(self, e):
        k, t = e.k, e.ty
        if k == 'Int':
            if e.v < 0:
                return f"(-INT64_C({-e.v}))", False
            c = f"INT64_C({e.v})"
            if e.v < 2 ** 62:
                c = self.alt(e, f"`{e.v}` becomes `{e.v + 1}`", c, f"INT64_C({e.v + 1})")
            return c, False
        if k == 'Float':
            if e.v + 1.0 == e.v:   # too large for +1.0 to change it: no mutant
                return repr(e.v), False
            return self.alt(e, f"`{e.v!r}` becomes `{e.v + 1.0!r}`", repr(e.v), repr(e.v + 1.0)), False
        if k == 'Bool':
            a, b = ('true', 'false') if e.v else ('false', 'true')
            return self.alt(e, f"`{a}` becomes `{b}`", a, b), False
        if k == 'Str':
            return f"DV_LIT({cstr(e.v)}, {len(e.v.encode('utf-8'))})", False
        if k == 'Name':
            return ('v_' if e.ref == 'var' else 'C_') + e.name, False
        if k == 'NoneLit':
            return f"(({self.cty(t)}){{0}})", True
        if k == 'Some':
            return f"(({self.cty(t)}){{true, {self.val(e.e, sink=True)}}})", True
        if k == 'ListLit':
            if not e.items:
                return f"(({self.cty(t)}){{0}})", True
            x = self.plain(t)
            for it in e.items:
                self.emit(f"{cty(t)}_push(&{x}, {self.val(it, sink=True)});")
            return x, True
        if k == 'MapLit':
            if not e.entries:
                return f"(({self.cty(t)}){{0}})", True
            x = self.plain(t)
            for ke, ve in e.entries:
                kv = self.plain(t[1], self.val(ke, sink=True))
                self.emit(f"{cty(t)}_set(&{x}, {kv}, {self.val(ve, sink=True)});")
            return x, True
        if k == 'Ctor':
            fs = ', '.join(f".f_{n} = {self.val(fe, sink=True)}" for n, fe in e.fields)
            if e.variant is None:
                return f"(({self.cty(t)}){{{fs}}})", True
            if not e.fields:
                return f"(({self.cty(t)}){{.tag = {e.variant}}})", True
            return f"(({self.cty(t)}){{.tag = {e.variant}, .u.V_{e.name} = {{{fs}}}}})", True
        if k == 'With':
            x = self.plain(t, self.val(e.e, sink=True))
            fts = dict(self.ck.records[t])
            vals = [(n, self.plain(fts[n], self.val(fe, sink=True))) for n, fe in e.fields]
            for n, v in vals:
                self.emit(self.free(fts[n], f"{x}.f_{n}"))
                self.emit(f"{x}.f_{n} = {v};")
            return x, True
        if k == 'Un':
            c = self.val(e.e)
            if e.op == 'not':
                return self.alt(e, "`not` is dropped", f"(!{c})", f"({c})"), False
            return (f"dv_neg({c}, {self.loc(e)})" if t == 'Int' else f"(-({c}))"), False
        if k == 'Bin':
            return self.g_bin(e)
        if k == 'Field':
            return f"{self.val(e.e)}.f_{e.name}", False
        if k == 'Index':
            return f"{self.cty(e.e.ty)}_get({self.val(e.e)}, {self.val(e.i)}, {self.loc(e)})", False
        if k == 'Call':
            return self.g_call(e)
        raise AssertionError(k)

    def g_bin(self, e):
        op, lt = e.op, e.l.ty
        if op in ('and', 'or'):
            l = self.val(e.l)
            saved = self.buf
            self.buf = []
            r = self.val(e.r)
            rb, self.buf = self.buf, saved
            if not rb:
                a, b = ('&&', '||') if op == 'and' else ('||', '&&')
                other = 'or' if op == 'and' else 'and'
                return self.alt(e, f"`{op}` becomes `{other}`", f"({l} {a} {r})", f"({l} {b} {r})"), False
            x = self.plain('Bool', l)
            cond = self.alt(e, f"`{op}` becomes `{'or' if op == 'and' else 'and'}`",
                            x if op == 'and' else '!' + x, '!' + x if op == 'and' else x)
            self.emit(f"if ({cond}) {{")
            self.buf.extend(rb)
            self.emit(f"{x} = {r};")
            self.emit("}")
            return x, False
        a, b, L = self.val(e.l), self.val(e.r), self.loc(e)
        if op in ('==', '!='):
            c = self.eq(lt, a, b)
            n = f"(!{c})"
            if op == '==':
                return self.alt(e, "`==` becomes `!=`", c, n), False
            return self.alt(e, "`!=` becomes `==`", n, c), False
        if op in ('<', '<=', '>', '>='):
            o2 = {'<': '<=', '<=': '<', '>': '>=', '>=': '>'}[op]
            if lt == 'Text':
                return self.alt(e, f"`{op}` becomes `{o2}`", f"(dv_text_cmp({a}, {b}) {op} 0)",
                                f"(dv_text_cmp({a}, {b}) {o2} 0)"), False
            return self.alt(e, f"`{op}` becomes `{o2}`", f"({a} {op} {b})", f"({a} {o2} {b})"), False
        fl = {'+': '-', '-': '+'}.get(op)
        if lt == 'Int':
            fs = {'+': 'dv_add', '-': 'dv_sub', '*': 'dv_mul', '/': 'dv_div', '%': 'dv_mod'}
            c = f"{fs[op]}({a}, {b}, {L})"
            if fl:
                c = self.alt(e, f"`{op}` becomes `{fl}`", c, f"{fs[fl]}({a}, {b}, {L})")
            return c, False
        if lt == 'Float':
            if op == '/':
                return f"dv_fdiv({a}, {b}, {L})", False
            c = f"({a} {op} {b})"
            if fl:
                c = self.alt(e, f"`{op}` becomes `{fl}`", c, f"({a} {fl} {b})")
            return c, False
        if lt == 'Text':
            return f"dv_text_concat({a}, {b})", True
        return f"{self.cty(lt)}_concat({a}, {b})", True

    def g_call(self, e):
        t = e.ty
        if e.builtin:
            c = self.builtin(e)
        else:
            args = [self.val(a) for a in e.args]
            target = self.ck.fns[e.name]
            if self.detailed() and target.node.needs:
                args.append(self.loc(e))
            if self.trace and not target.uses and target.ret != 'Void' and not target.node.extern:
                args.append(str(self.fn_id[self.fn.name] if self.fn else -1))
            c = f"F_{e.name}({', '.join(args)})"
        if e.effectful and t not in ('Void', 'Never'):
            x = self.newtemp(t) if self.heap(t) else self.plain(t)
            self.emit(f"{x} = {c};")
            return x, False
        return c, True

    def builtin(self, e):
        n, L = e.name, self.loc(e)
        if self.mode == 'test' and n in STAND_IN:      # an example never touches the real world
            return STAND_IN[n].format(*[self.val(x) for x in e.args], L=L)
        if n == 'or_else':  # lazy: the default is computed only when the Opt is none
            o = self.plain(e.args[0].ty, self.val(e.args[0]))
            x = self.plain(e.ty)
            self.emit(f"if ({o}.has) {{ {x} = {self.copy(e.ty, o + '.v')}; }} else {{")
            d = self.val(e.args[1], sink=True)
            self.emit(f"{x} = {d}; }}")
            return x
        a = [self.val(x) for x in e.args]
        if n in SIMPLE:
            return SIMPLE[n].format(*a, L=L)
        t0 = e.args[0].ty
        if n == 'len':
            return f"({a[0]}).n"
        if n == 'sort':
            return f"{self.cty(t0)}_sort({a[0]})"
        if n in ('get', 'has', 'keys', 'values'):
            return f"{self.cty(t0)}_{'opt' if n == 'get' else n}({', '.join(a)})"
        if n == 'show':
            b = self.name('b')
            self.decl(f"dv_buf {b} = {{0}};")
            self.emit(self.show(t0, '&' + b, a[0]))
            return f"dv_buf_take(&{b})"
        if n == 'slice':
            f = 'dv_text_slice' if t0 == 'Text' else self.cty(t0) + '_slice'
            return f"{f}({a[0]}, {a[1]}, {a[2]}, {L})"
        if n == 'abs':
            return f"dv_abs_i({a[0]}, {L})" if t0 == 'Int' else f"fabs({a[0]})"
        if n in ('min', 'max'):
            return f"dv_{n}_i({a[0]}, {a[1]})" if t0 == 'Int' else f"f{n}({a[0]}, {a[1]})"
        raise AssertionError(n)

    def lv(self, e):
        if e.k == 'Name':
            return 'v_' + e.name
        if e.k == 'Field':
            return f"{self.lv(e.e)}.f_{e.name}"
        return f"(*{self.cty(e.e.ty)}_at(&{self.lv(e.e)}, {self.val(e.i)}, {self.loc(e)}))"

    # -- statements
    def block(self, stmts, kind='block', head=(), cov=None, tail=None):
        self.emit('{')
        self.scopes.append(Scope(kind))
        for h in head:
            self.emit(h)
        if cov is not None:
            self.emit(f"DV_COV({cov});")
        for s in stmts:
            self.stmt(s)
        self.frees(self.scopes[-1:])
        if tail:
            self.emit(tail)
        self.scopes.pop()
        self.emit('}')

    def stmt(self, s):
        ob, od = self.buf, self.declbuf
        self.buf, self.declbuf = [], []
        self.stmt_(s)
        lines = self.declbuf + self.buf
        self.buf, self.declbuf = ob, od
        self.buf.extend(lines)

    def stmt_(self, s):
        k = s.k
        if k == 'Let':
            x = 'v_' + s.name
            self.emit(f"{self.cty(s.ty)} {x} = {self.val(s.e, sink=True)};")
            if self.heap(s.ty):
                self.scopes[-1].owned.append((x, s.ty))
        elif k == 'Assign':
            if self.mut_on:   # mutant: this assignment does not happen
                self.emit(f"if (dv_bm != {self.newmut(s, 'this assignment is removed')}) {{")
            t = s.target.ty
            nv = self.plain(t, self.val(s.e, sink=True))
            if s.target.k == 'Index' and is_map(s.target.e.ty):
                mt = s.target.e.ty
                kv = self.plain(mt[1], self.val(s.target.i, sink=True))
                self.emit(f"{cty(mt)}_set(&{self.lv(s.target.e)}, {kv}, {nv});")
                if self.mut_on:
                    self.emit("}")
                return
            lv = self.lv(s.target)
            if s.target.k == 'Name':
                self.emit(self.free(t, lv))
                self.emit(f"{lv} = {nv};")
            else:
                p = self.name('p')
                self.emit(f"{self.cty(t)}* {p} = &{lv};")
                self.emit(self.free(t, '*' + p))
                self.emit(f"*{p} = {nv};")
            if self.mut_on:
                self.emit("}")
        elif k == 'MethodStmt':
            c = s.call
            X = self.cty(c.e.ty)
            if self.mut_on:
                self.emit(f"if (dv_bm != {self.newmut(s, f'this `.{c.name}` is removed')}) {{")
            if c.name == 'push':
                v = self.plain(c.e.ty[1], self.val(c.args[0], sink=True))
                self.emit(f"{X}_push(&{self.lv(c.e)}, {v});")
            elif c.name == 'remove':
                self.emit(f"{X}_remove(&{self.lv(c.e)}, {self.val(c.args[0])});")
            else:
                self.emit(f"{X}_pop(&{self.lv(c.e)}, {self.loc(c)});")
            if self.mut_on:
                self.emit("}")
        elif k == 'If':
            self.emit(f"if ({self.val(s.cond)})")
            self.block(s.then, cov=self.newcov(s.line, 'if', s.then))
            if s.els is not None:
                self.emit("else")
                chain = len(s.els) == 1 and s.els[0].k == 'If'
                self.block(s.els, cov=None if chain else self.newcov(s.els[0].line if s.els else s.line, 'else', s.els))
        elif k == 'While':
            self.emit("while (1) {")
            self.scopes.append(Scope('loop'))
            ob, od = self.buf, self.declbuf
            self.buf, self.declbuf = [], []
            c = self.val(s.cond)
            lines = self.declbuf + self.buf
            self.buf, self.declbuf = ob, od
            self.buf.extend(lines)
            self.emit(f"if (!({c})) {{")
            self.frees(self.scopes[-1:])
            self.emit("break; }")
            self.emit(f"DV_COV({self.newcov(s.line, 'while', s.body)}); DV_STEP;")
            for st in s.body:
                self.stmt(st)
            self.frees(self.scopes[-1:])
            self.scopes.pop()
            self.emit("}")
        elif k == 'ForRange':
            a = self.plain('Int', self.val(s.a))
            b = self.plain('Int', self.val(s.b))
            v = 'v_' + s.name
            self.emit(f"for (int64_t {v} = {a}; {v} < {b}; {v}++)")
            self.block(s.body, 'loop', head=["DV_STEP;"], cov=self.newcov(s.line, 'for', s.body))
        elif k == 'ForIn':
            t = s.e.ty
            c = self.val(s.e, sink=s.snapshot)
            it = self.newtemp(t) if s.snapshot else self.plain(t)
            self.emit(f"{it} = {c};")
            i = self.name('i')
            self.emit(f"for (int64_t {i} = 0; {i} < {it}.n; {i}++)")
            self.block(s.body, 'loop', head=[f"{self.cty(s.elem)} v_{s.name} = {it}.p[{i}]; DV_STEP;"],
                       cov=self.newcov(s.line, 'for', s.body))
        elif k == 'Match':
            t = s.mty
            c = self.val(s.e, sink=s.snapshot)
            m = self.newtemp(t) if (s.snapshot and self.heap(t)) else self.plain(t)
            self.emit(f"{m} = {c};")
            first = True
            for pat, body in s.arms:
                head = []
                if pat.k == 'PSome':
                    cond = f"{m}.has"
                    head = [f"{self.cty(t[1])} v_{pat.name} = {m}.v;"]
                elif pat.k == 'PElse':
                    cond = "1"
                elif pat.k == 'PLit':
                    cond = ' || '.join(self.eq(t, m, self.g(lit)[0]) for lit in pat.lits)
                elif pat.k == 'PNone':
                    cond = f"!{m}.has"
                elif pat.k == 'PVariants':
                    cond = ' || '.join(f"{m}.tag == {i}" for i in pat.idxs) or '0'
                else:
                    cond = f"{m}.tag == {pat.idx}"
                    fts = dict(self.ck.variants[pat.name][2])
                    head = [f"{self.cty(fts[b])} v_{b} = {m}.u.V_{pat.name}.f_{b};" for b in pat.binds if b != '_']
                self.emit(f"{'if' if first else 'else if'} ({cond})")
                self.block(body, head=head, cov=self.newcov(pat.line, 'match arm', body))
                first = False
        elif k == 'Return':
            if s.e is None:
                self.frees(self.scopes)
                self.emit("return;")
                return
            t, skip = self.fn.ret, None
            e = s.e
            if e.k == 'Name' and e.ref == 'var' and any(x == 'v_' + e.name for sc in self.scopes for x, _ in sc.owned):
                r = skip = 'v_' + e.name
            else:
                r = self.plain(t, self.val(e, sink=True))
            self.frees(self.scopes, skip)
            if self.detailed() and self.fn.node.gives:
                self.emit(f"dv_return_site = {self.loc(s)};")
            self.emit(f"return {r};")
        elif k in ('Break', 'Continue'):
            i = len(self.scopes) - 1
            while self.scopes[i].kind != 'loop':
                i -= 1
            self.frees(self.scopes[i:])
            self.emit("break;" if k == 'Break' else "continue;")
        elif k == 'ExprStmt':
            c, _ = self.g(s.e)
            self.emit(c + ";")
        else:
            raise AssertionError(k)

    # -- functions
    def start(self):
        self.buf, self.declbuf, self.scopes = [], [], []

    def native_here(self, mod):
        m = self.ck.modules[mod]
        return bool(m['native']) and self.target in m['targets']

    def gen_fn(self, f, protos, bodies):
        n = f.node
        self.fn = f
        params = ', '.join(f"{self.cty(t)} v_{p}" for p, t in f.params) or 'void'
        ret = self.cty(f.ret)
        judged = self.mode == 'test' and f.name != 'main' and not n.extern
        shell = judged and bool(f.uses) and bool(n.exs)          # its examples run in the world of rt_sim.h
        mutable = shell or judged and f.ret != 'Void' and not f.uses
        contract = bool(n.needs or n.gives) or mutable or n.extern
        impl = f"F_{f.name}__impl" if contract else f"F_{f.name}"
        mock = self.scenario.get('mocks', {}).get(f.name) if self.scenario else None
        if mock:
            self.start()
            self.gen_wrapper(f, 'F_' + mock, params, ret, False, protos, bodies)
            return
        if n.extern and f.uses and self.mode == 'test' and self.scenario is None and self.native_here(n.module):
            impl = f"dv_nosim_{f.name}"
            msg = f"`{f.name}` is native code of module {n.module}: an example has no stand-in for it"
            self.stubs.append(f"static {ret} {impl}({params}) {{ dv_trap({cstr(msg)}, \"example\"); }}")
        elif n.extern:
            # the body is `dv_<name>` in the module's native file: arguments are borrowed, the result is owned
            impl = f"dv_{f.name}"
            if not self.native_here(n.module):
                m = self.ck.modules[n.module]
                where = ', '.join(m['targets']) if m['native'] else 'no target (the module has no native file)'
                msg = f"`{f.name}` (module {n.module}) has native code only for: {where}; this build is {self.target}"
                if self.scenario is not None:
                    msg = f"simulation: missing mock for {f.name}"
                self.stubs.append(f"static {ret} {impl}({params}) {{ dv_trap({cstr(msg)}, \"runtime\"); }}")
        else:
            protos.append(f"static {ret} {impl}({params});")
        self.start()
        if n.extern:
            pass
        else:
            self.gen_body(f, impl, params, ret, bodies)
        if not contract:
            return
        self.gen_wrapper(f, impl, params, ret, mutable, protos, bodies)

    def gen_body(self, f, impl, params, ret, bodies):
        n = f.node
        self.emit(f"static {ret} {impl}({params})")
        tail = None if f.ret == 'Void' else f'dv_trap("reached the end of {f.name} without return", {self.loc(n)});'
        self.mut_on = self.mode == 'test' and f.name != 'main' and bool(n.exs)
        head = [f"DV_ENTER({self.fn_id[f.name]});"] if self.mode == 'test' else []
        self.block(n.body, 'fn', head=head, cov=self.newcov(n.line, 'fn body', n.body), tail=tail)
        self.mut_on = False
        bodies.extend(self.buf)

    def gen_wrapper(self, f, impl, params, ret, mutable, protos, bodies):
        n = f.node
        extra = []
        if self.detailed() and n.needs:
            extra.append("const char *dv_call_site")
        traced = self.trace and mutable and not f.uses
        if traced:
            extra.append("int dv_caller")
        if extra:
            params = ', '.join(([params] if params != 'void' else []) + extra)
        protos.append(f"static {ret} F_{f.name}({params});")
        self.start()
        self.scopes.append(Scope('fn'))
        if traced:
            self.emit(f"if (!dv_quiet && dv_caller == dv_owner) dv_direct[{self.fn_id[f.name]}] = 1;")
        for e in n.needs:
            c = self.val(e)
            prefix = "dv_origin = dv_call_site; " if self.detailed() else ""
            self.emit(f"if (!({c})) {{{prefix}dv_trap({cstr('need failed: ' + e.src + ' — in call to ' + f.name)}, {self.loc(e)}); }}")
        call = f"{impl}({', '.join('v_' + p for p, _ in f.params)})"
        k = self.fn_id[f.name]
        if mutable and f.uses:           # third mutant: the function does nothing at all
            self.emit(f"if (dv_mut_mode == 3 && dv_mut_target == {k} && dv_depth[{k}] == 0) {{ dv_mut_fired++;")
            self.frees(self.scopes)
            self.emit("return; }" if f.ret == 'Void' else f"return ({ret}){{0}}; }}")
        if f.ret == 'Void':
            if mutable:
                self.emit(f"if (dv_depth[{k}] == 0) dv_ran[{k}]++;")
                self.emit(f"dv_depth[{k}]++; {call}; dv_depth[{k}]--;")
            else:
                self.emit(call + ";")
        else:
            if mutable:
                self.emit(f"if (dv_depth[{k}] == 0) dv_ran[{k}]++;")
                self.emit(f"dv_depth[{k}]++;")
                self.emit(f"{ret} v_out = {call};")
                self.emit(f"dv_depth[{k}]--;")
            else:
                self.emit(f"{ret} v_out = {call};")
            if self.detailed() and n.gives:
                self.emit("const char *returned = dv_return_site;")
            for e in n.gives:
                c = self.val(e)
                prefix = "dv_origin = returned; " if self.detailed() else ""
                self.emit(f"if (!({c})) {{{prefix}dv_trap({cstr('give failed: ' + e.src + ' — result of ' + f.name)}, {self.loc(e)}); }}")
            if mutable:
                t = f.ret
                self.emit(f"if (dv_mut_mode && dv_mut_target == {k} && dv_depth[{k}] == 0) {{")
                self.emit(f"  {ret} m = dv_mut_mode == 1 ? ({ret}){{0}} : {pf(self.reg(t))}_perturb(v_out);")
                self.emit(f"  if (!{self.eq(t, 'm', 'v_out')}) {{ {self.free(t, 'v_out')} v_out = m; dv_mut_fired++; }}")
                self.emit(f"  else {{ {self.free(t, 'm')} }}")
                self.emit("}")
        self.frees(self.scopes)
        if f.ret != 'Void':
            self.emit("return v_out;")
        bodies.append(f"static {ret} F_{f.name}({params}) {{")
        bodies.extend(self.declbuf + self.buf)
        bodies.append("}")

    def world_before(self, w):
        self.emit("sim_reset();")
        for word, v in w.with_ if w is not None else ():
            if word.val == 'files':
                for key, data in v.entries:
                    self.emit(f"sim_put({self.val(key)}, {self.val(data)});")
            elif word.val in ('args', 'lines'):
                self.emit(f"sim_{word.val} = {self.val(v, sink=True)};")
            elif word.val == 'disk_full':
                self.emit("sim_full = true;")
            else:
                self.emit(f"sim_{word.val} = {self.val(v)};" + (" sim_has_rand = true;" if word.val == 'rand' else ''))

    def world_after(self, i, w):
        for word, v in w.after_:
            if word.val == 'files':
                for key, data in v.entries:
                    self.emit(f"if (!sim_file_is({i}, {self.val(key)}, {self.val(data)}, ok && !dv_quiet)) ok = false;")
            else:
                t = ('List', 'Text')
                want = self.val(v)
                self.emit(f"if (!{self.eq(t, 'sim_out', want)}) {{ if (ok && !dv_quiet) {{ dv_buf g = {{0}}, w = {{0}}; "
                          f"dv_buf_puts(&g, \"printed \"); {self.show(t, '&g', 'sim_out')} {self.show(t, '&w', want)} "
                          f'printf("EX\\t{i}\\tfail\\t%s\\t%s\\n", g.p, w.p); free(g.p); free(w.p); }} ok = false; }}')

    def gen_ex(self, i, e, bodies):
        self.start()
        self.scopes.append(Scope('fn'))
        shell = bool(self.ck.fns[self.exs[i][0]].uses)
        w = getattr(e, 'world', None)
        if shell:
            self.world_before(w)
        if e.ty == 'Void':
            self.emit(self.g(e)[0] + ";")
            self.emit("bool ok = true;")
        elif e.k == 'Bin' and e.op == '==':
            t = e.l.ty
            l, r = self.val(e.l), self.val(e.r)
            if not self.heap(t):
                l, r = self.plain(t, l), self.plain(t, r)
            self.emit(f"bool ok = {self.eq(t, l, r)};")
            self.emit("if (!ok && !dv_quiet) { dv_buf g = {0}, w = {0}; " + self.show(t, '&g', l) + ' ' + self.show(t, '&w', r) +
                      f' printf("EX\\t{i}\\tfail\\t%s\\t%s\\n", g.p, w.p); free(g.p); free(w.p); }}')
        else:
            self.emit(f"bool ok = {self.val(e)};")
            self.emit(f'if (!ok && !dv_quiet) printf("EX\\t{i}\\tfail\\n");')
        if shell and w is not None:
            self.world_after(i, w)
        self.frees(self.scopes)
        self.emit("return ok;")
        bodies.append(f"static bool EX_{i}(void) {{")
        bodies.extend(self.declbuf + self.buf)
        bodies.append("}")

    def wasm_exports(self):
        # Text crosses as UTF-8 bytes in the instance's memory: the page asks dv_in(k, n) for a buffer per
        # argument, writes the bytes, calls dv_call_NAME(n0, n1, ...) and reads dv_out_ptr()/dv_out_len().
        # Arguments are borrowed by the function (freed here after the call); the result lives until the next call.
        out = ["static dv_text dv_wa_args[8]; static dv_text dv_res;",
               '__attribute__((export_name("dv_in"))) char* dv_in(int k, int n) {',
               '  if (k < 0 || k >= 8) dv_trap("dv_in: argument index out of range", "wasm");',
               '  free(dv_wa_args[k].p); dv_wa_args[k].p = dv_alloc((size_t)n); dv_wa_args[k].n = n; return dv_wa_args[k].p; }',
               '__attribute__((export_name("dv_out_ptr"))) char* dv_out_ptr(void) { return dv_res.p; }',
               '__attribute__((export_name("dv_out_len"))) int dv_out_len(void) { return (int)dv_res.n; }']
        for name in self.exports:
            f = self.ck.fns[name]
            k = len(f.params)
            out.append(f'__attribute__((export_name("dv_call_{name}"))) int dv_call_{name}('
                       + (', '.join(f'int n{i}' for i in range(k)) or 'void') + ') {')
            out.append('  free(dv_res.p); dv_res.p = NULL; dv_res.n = 0;')
            out.append(f"  dv_res = F_{name}(" + ', '.join(f'dv_wa_args[{i}]' for i in range(k)) + ');')
            out.append(f"  for (int i = 0; i < {k}; i++) {{ free(dv_wa_args[i].p); dv_wa_args[i].p = NULL; dv_wa_args[i].n = 0; }}")
            out.append('  return (int)dv_res.n; }')
        return out

    def program(self):
        ck = self.ck
        consts = []
        for c in ck.consts.values():
            if c.ty == 'Text':
                consts.append(f"static const dv_text C_{c.name} = {{(char*){cstr(c.value)}, {len(c.value.encode('utf-8'))}}};")
            elif c.ty == 'Int':
                consts.append(f"static const int64_t C_{c.name} = ({'-' if c.value < 0 else ''}INT64_C({abs(c.value)}));")
            elif c.ty == 'Float':
                consts.append(f"static const double C_{c.name} = {c.value!r};")
            else:
                consts.append(f"static const bool C_{c.name} = {'true' if c.value else 'false'};")
        protos, bodies = [], []
        self.fn_id = {name: k for k, name in enumerate(ck.fns)}
        for f in ck.fns.values():
            self.gen_fn(f, protos, bodies)
        self.fn = None
        main = []
        if self.mode == 'test':
            for f in ck.fns.values():
                if f.name != 'main' and (self.probe is None or f.name in self.probe):
                    for e in f.node.exs:
                        self.exs.append((f.name, e))
            for i, (_, e) in enumerate(self.exs):
                self.gen_ex(i, e, bodies)
            E, F, M = len(self.exs), len(ck.fns), (len(self.bmuts) if self.probe is None else 0)
            main.append(f"static bool (*dv_ex_tab[{E + 1}])(void) = {{" + ', '.join(f"EX_{i}" for i in range(E)) + (", " if E else "") + "0};")
            mut_modes = ', '.join('3' if ck.fns[fn].uses else '2' for fn, _ in self.exs)
            main.append(f"static const int dv_ex_modes[{E + 1}] = {{" + mut_modes + (", " if E else "") + "0};")
            main.append(f"static const int dv_ex_fn[{E + 1}] = {{" + ', '.join(str(self.fn_id[fn]) for fn, _ in self.exs) + (", " if E else "") + "0};")
            main.append(f"static const int dv_bm_fn[{M + 2}] = {{0, " + ', '.join(str(self.fn_id[m['fn']]) for m in self.bmuts[:M]) + (", " if M else "") + "0};")
            main.append(f"static unsigned char dv_touch[{E + 1}][{F + 1}], dv_exok[{E + 1}]; static long long dv_exsteps[{E + 1}];")
            main.append("static bool dv_try(int i) { volatile bool passed = false; if (setjmp(dv_jmp) == 0) passed = dv_ex_tab[i](); return passed; }")
            main.append("int main(void) { dv_test_mode = 1;")
            main.append(f"for (int i = 0; i < {E}; i++) {{ int k = dv_ex_fn[i];")
            main.append('  memset(dv_ran, 0, sizeof dv_ran); memset(dv_seen, 0, sizeof dv_seen); dv_steps = 0;')
            bounded = getattr(self.probe, 'bounded', False)
            if bounded:
                main.append("dv_fuel = 100000; dv_mut_on = 1; memset(dv_depth, 0, sizeof dv_depth);")
            if self.trace:
                main.append("dv_owner = k; memset(dv_direct, 0, sizeof dv_direct);")
            if self.detailed():
                main.append('dv_origin = "";')
            mutate = '' if bounded else 'dv_mutate(i, k, dv_ex_tab[i], dv_ex_modes[i]);'
            main.append('  if (setjmp(dv_jmp) == 0) { if (dv_ex_tab[i]()) { printf("EX\\t%d\\tok\\n", i); '
                        'memcpy(dv_touch[i], dv_seen, sizeof dv_seen); dv_exsteps[i] = dv_steps; dv_exok[i] = 1; '
                        'if (!dv_ran[k]) printf("NORUN\\t%d\\n", i); ' + mutate + ' } } '
                        'else printf("EX\\t%d\\ttrap\\t%s\\n", i, dv_trap_msg); fflush(stdout);')
            if self.trace:
                main.append(f'for (int j=0; j<{F}; j++) if (dv_direct[j]) printf("DIRECT\\t%d\\t%d\\n", i, j);')
            if self.detailed():
                main.append('printf("SITE\\t%d\\t%s\\n", i, dv_origin);')
            main.append("}")
            main.append(f'for (int i = 0; i < {len(self.cov)}; i++) printf("COV\\t%d\\t%lld\\n", i, dv_cov[i]);')
            # body mutants: switch on one small change at a time; an example "notices" it if it stops passing
            main.append("fflush(stdout); dv_quiet = 1; clock_t t0 = clock();")
            main.append("if (dv_big * 4 > dv_mut_cap) dv_mut_cap = dv_big * 4;")
            main.append(f"for (int m = 1; m <= {M}; m++) {{")
            main.append('  if ((double)(clock() - t0) / CLOCKS_PER_SEC > 20.0) { printf("BMSTOP\\t%d\\n", m); break; }')
            main.append("  int killed = 0, tried = 0;")
            main.append(f"  for (int i = 0; i < {E} && !killed; i++) {{")
            main.append("    if (!dv_exok[i] || !dv_touch[i][dv_bm_fn[m]]) continue;")
            main.append("    tried++; dv_bm = m; dv_fuel = dv_exsteps[i] * 10 + 100000; memset(dv_depth, 0, sizeof dv_depth);")
            main.append("    dv_mut_on = 1; if (!dv_try(i)) killed = 1;")
            main.append("    dv_bm = 0; dv_mut_on = 0;")
            main.append("  }")
            main.append('  printf("BM\\t%d\\t%d\\t%d\\n", m, killed, tried); fflush(stdout);')
            main.append("}")
            main.append("return 0; }")
            covdef = [f"static long long dv_cov[{len(self.cov) + 1}];", "#define DV_COV(i) (dv_cov[i]++)",
                      f"static unsigned char dv_seen[{len(ck.fns) + 1}];",
                      "static int dv_bm = 0; static long long dv_steps = 0, dv_fuel = 0;",
                      '#define DV_STEP do { dv_steps++; if (dv_bm && --dv_fuel < 0) dv_trap("mutant ran too long", "mutant"); } while (0)',
                      "#define DV_ENTER(k) do { dv_seen[k] = 1; DV_STEP; } while (0)"]
            if bounded:
                covdef.extend(['#undef DV_STEP', '#define DV_STEP do { if (--dv_fuel < 0) dv_trap("step limit", "budget"); } while (0)'])
            if self.detailed():
                covdef.append('static const char *dv_return_site = "", *dv_origin = "";')
            if self.trace:
                covdef.append(f"static int dv_owner; static unsigned char dv_direct[{F+1}];")
            mut = [f"static int dv_depth[{len(ck.fns) + 1}];", f"static int dv_ran[{len(ck.fns) + 1}];",
                   "static int dv_mut_mode, dv_mut_target = -1, dv_mut_fired, dv_quiet;",
                   # run example i again, with f's outermost result replaced by the zero / perturbed value
                   # (and, for a function with effects, with f doing nothing at all)
                   "static void dv_mutate(int i, int target, bool (*ex)(void), int modes) {",
                   "  int fired = 0, survived = 0;",
                   "  for (int mode = 1; mode <= modes; mode++) {",
                   "    memset(dv_depth, 0, sizeof dv_depth); dv_mut_mode = mode; dv_mut_target = target; dv_mut_fired = 0; dv_quiet = 1;",
                   "    bool passed = false, trapped = false;",
                   "    if (setjmp(dv_jmp) == 0) passed = ex(); else trapped = true;",
                   "    if (dv_mut_fired && !trapped) { fired++; if (passed) survived++; }",
                   "  }",
                   "  dv_mut_mode = 0; dv_mut_target = -1; dv_quiet = 0; memset(dv_depth, 0, sizeof dv_depth);",
                   '  printf("MUT\\t%d\\t%d\\t%d\\n", i, fired, survived);',
                   "}"]
        else:
            if self.target == 'arduino':   # the sketch's setup() calls this
                main.append("void dovod_main(void) { F_main(); }")
            elif self.scenario is not None:
                main.append("int main(int argc, char** argv) { dv_argc = argc; dv_argv = argv; sim_init(); F_main(); sim_finish(); return 0; }")
            elif self.target == 'wasm':    # the page calls exported functions; `main` is not run
                main.extend(self.wasm_exports())
            else:
                main.append("int main(int argc, char** argv) { dv_argc = argc; dv_argv = argv; F_main(); return 0; }")
            covdef = ["#define DV_COV(i)", "#define DV_STEP"]
            mut = []
        types = self.gen_types()
        pre = open(os.path.join(HERE, 'rt_pre.h')).read()
        post = open(os.path.join(HERE, 'rt_post.h')).read()
        if self.mode == 'test':
            post += open(os.path.join(HERE, 'rt_sim.h')).read()
        for mname, m in ck.modules.items():
            if self.native_here(mname):
                post += f'\n// ---- module {mname}: native code\n' + native_source(m['native'])
        return '\n'.join([pre] + covdef + mut + types + [post] + self.stubs + consts + protos + bodies + main) + '\n'
