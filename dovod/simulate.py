"""Run main against a deterministic, in-memory scenario. No module C is linked."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import cli
from .cgen import CGen, cstr
from .check import BUILTINS


class Simulation(CGen):
    def __init__(self, ck, scenario):
        super().__init__(ck, 'run', 'simulation')
        self.scenario = scenario
        self.stubs.append(self.files())

    def files(self):
        def text(value):
            return f'dv_text_new({cstr(value)}, {len(value.encode())})'

        files = self.scenario.get('files', {})
        full = int(self.scenario.get('disk_full', False))
        code = ['''
typedef struct sim_file { dv_text path, data; struct sim_file *next; } sim_file;
static sim_file *head_file;
static O_Text sim_read_file(dv_text path) {
    for (sim_file *p=head_file; p; p=p->next)
        if (dv_text_eq(path,p->path)) return (O_Text){.has=true,.v=dv_text_copy(p->data)};
    return (O_Text){0};
}
static bool sim_write_file(dv_text path, dv_text data) {
    if (SIM_FULL) return false;
    for (sim_file *p=head_file; p; p=p->next) {
        if (dv_text_eq(path,p->path)) {
            dv_text_free(p->data);
            p->data = dv_text_copy(data);
            return true;
        }
    }
    sim_file *p = dv_alloc(sizeof *p);
    *p = (sim_file){dv_text_copy(path), dv_text_copy(data), head_file};
    head_file = p;
    return true;
}
static int64_t sim_rand(int64_t lo, int64_t hi, const char *loc) {
    if (lo > hi) dv_trap("rand_int: lo > hi", loc);
    return lo;
}
static void sim_init(void) {
'''.replace('SIM_FULL', str(full))]
        for path, data in files.items():
            code.append(f'''{{ sim_file *p = dv_alloc(sizeof *p);
                *p = (sim_file){{{text(path)}, {text(data)}, head_file}};
                head_file = p; }}''')
        code.append('}\nstatic void sim_finish(void) {')
        for path, data in self.scenario.get('expect_files', {}).items():
            code.append(f'''{{ dv_text path = {text(path)}, want = {text(data)};
                O_Text got = sim_read_file(path);
                if (!got.has || !dv_text_eq(want, got.v))
                    dv_trap("unexpected virtual file contents", {cstr(path)});
                dv_text_free(got.v); dv_text_free(path); dv_text_free(want); }}''')
        code.append('''while (head_file) {
            sim_file *p = head_file; head_file = p->next;
            dv_text_free(p->path); dv_text_free(p->data); free(p);
        } }''')
        return '\n'.join(code)

    def builtin(self, e):
        if e.name not in BUILTINS or not BUILTINS[e.name][2]:
            return super().builtin(e)
        if e.name in ('print', 'read_line', 'args'):
            return super().builtin(e)  # subprocess pipes and scenario arguments
        if e.name == 'now_ms':
            return str(self.scenario.get('now_ms', 0)) + 'LL'
        args = [self.val(a) for a in e.args]
        if e.name == 'rand_int':
            return f'sim_rand({args[0]}, {args[1]}, {self.loc(e)})'
        if e.name in ('read_file', 'write_file'):
            return f"sim_{e.name}({', '.join(args)})"
        raise ValueError(f'unsupported effect: {e.name}')


def validate(s):
    if not isinstance(s, dict):
        raise ValueError('expected a JSON object')
    fields = dict(files=dict, disk_full=bool, now_ms=int, args=list, stdin=str,
                  expect_stdout=str, expect_files=dict, mocks=dict, fixture=str)
    for k, v in s.items():
        if k not in fields or type(v) is not fields[k]:
            raise ValueError(f'unknown or invalid field: {k}')
        values = v.values() if isinstance(v, dict) else v if isinstance(v, list) else []
        if not all(isinstance(item, str) for item in values):
            raise ValueError(f'{k} needs strings')
    if not 0 <= s.get('now_ms', 0) < 2**63:
        raise ValueError('now_ms outside 0..INT64_MAX')


def main(argv):
    ap = argparse.ArgumentParser(prog='dovod simulate')
    ap.add_argument('file', type=Path)
    ap.add_argument('scenario', type=Path)
    a = ap.parse_args(argv)
    try:
        s = json.loads(a.scenario.read_text(encoding='utf-8'))
        validate(s)
        path = str(a.file.resolve())
        if 'fixture' in s:
            fixture = (a.scenario.parent / s['fixture']).resolve()
            cli.OVERRIDE[path] = 'use ' + json.dumps(str(fixture), ensure_ascii=False) + '\n' + a.file.read_text(encoding='utf-8')
        try:
            r = cli.analyse(path, simulated=True)
        finally:
            cli.OVERRIDE.pop(path, None)
        if not r.ok:
            cli.report(r, False)
            return 2
        if 'main' not in r.ck.fns:
            ap.error('a main function is required')
        for name, substitute in s.get('mocks', {}).items():
            f, g = r.ck.fns.get(name), r.ck.fns.get(substitute)
            if (not f or not g or name == 'main' or not f.uses or g.uses or g.node.extern
                    or f.ret != g.ret or [t for _, t in f.params] != [t for _, t in g.params]):
                ap.error(f'{name} needs a pure Dovod substitute with the same argument and result types')
        source = Simulation(r.ck, s).program()
        with tempfile.TemporaryDirectory(prefix='dovod_sim_') as tmp:
            exe = os.path.join(tmp, 'sim')
            cli.compile_c(source, exe, '-O0')
            run = subprocess.run([exe, *s.get('args', [])], cwd=tmp, timeout=10,
                                 input=s.get('stdin', '').encode(), stdout=subprocess.PIPE)
        sys.stdout.buffer.write(run.stdout)
        if run.returncode:
            return 1
        if 'expect_stdout' in s and run.stdout != s['expect_stdout'].encode():
            print('simulation: unexpected stdout', file=sys.stderr)
            return 1
        return 0
    except (ValueError, OSError, subprocess.TimeoutExpired) as err:
        ap.error(str(err))
