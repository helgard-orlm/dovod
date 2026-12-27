"""Dovod command line: check | run | build | trust | card | spec."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from .syntax import parse, Diag, DvError
from .check import Checker, tystr
from .cgen import CGen, native_source
from . import cache, prove as provemod

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def module_dirs(root_path):
    return [os.path.join(os.path.dirname(os.path.abspath(root_path)), 'modules'), os.path.join(HERE, 'modules')]


def find_module(name, root_path):
    for d in module_dirs(root_path):
        f = os.path.join(d, name, name + '.dv')
        if os.path.isfile(f):
            return f
    return None


OVERRIDE = {}   # realpath -> text: `dovod replace` checks a file as it WOULD be, without writing it


def load(path, cases=None):
    """Parse `path` and everything it `use`s (files and modules).
    Returns (items, modules): every item carries `.module` (a module name or None);
    modules = {name: {'file', 'dir', 'effects': {name: doc}, 'native', 'targets', 'links', 'gui', 'root'}}."""
    items, seen, modules = [], set(), {}

    def one(p, shown, at=None, want_module=None):
        real = os.path.realpath(p)
        if real in seen:
            return
        seen.add(real)
        try:
            src = OVERRIDE[real] if real in OVERRIDE else open(p, encoding='utf-8').read()
        except OSError as ex:
            f, l, c = (at.file, at.line, at.col) if at else (shown, 1, 1)
            raise DvError(Diag('E-FILE', f, l, c, f"cannot read `{shown}`: {ex.strerror}"))
        parsed = parse(src, shown)
        mod = None
        if parsed and parsed[0].k == 'Module':
            mod = parsed[0].name
            if want_module is not None and mod != want_module:
                m = parsed[0]
                raise DvError(Diag('E-MODULE', m.file, m.line, m.col,
                                   f"this file says `module {mod}` but it was found as module `{want_module}`"))
            if mod in modules:
                m = parsed[0]
                raise DvError(Diag('E-MODULE', m.file, m.line, m.col, f"module `{mod}` is defined twice"))
            modules[mod] = {'file': shown, 'dir': os.path.dirname(p), 'effects': {}, 'native': None, 'targets': [],
                            'links': [], 'gui': False, 'root': at is None, 'doc': leading_comment(src)}
        elif want_module is not None:
            raise DvError(Diag('E-MODULE', shown, 1, 1, f"a module file must start with `module {want_module}`"))
        for it in parsed[1:] if mod else parsed:
            if it.k in ('Module', 'Effect', 'Native') or (it.k == 'Fn' and it.extern):
                if it.k == 'Module' or mod is None:
                    what = {'Module': '`module`', 'Effect': '`effect`', 'Native': '`native`', 'Fn': '`extern fn`'}[it.k]
                    raise DvError(Diag('E-MODULE', it.file, it.line, it.col,
                                       f"{what} is allowed only in a module file (one that starts with `module NAME`)",
                                       "programs reach native code only through a module: `use NAME`"))
            if it.k == 'Use':
                if it.module:
                    mf = find_module(it.module, path)
                    if mf is None:
                        have = sorted(set(n for d in module_dirs(path) if os.path.isdir(d) for n in os.listdir(d)
                                          if os.path.isfile(os.path.join(d, n, n + '.dv'))))
                        raise DvError(Diag('E-MODULE', it.file, it.line, it.col, f"no module `{it.module}`",
                                           "modules: " + (', '.join(have) or 'none') + " (looked in ./modules and the built-in ones)"))
                    one(mf, os.path.relpath(mf), it, want_module=it.module)
                else:
                    sub = os.path.join(os.path.dirname(p), it.path)
                    one(sub, os.path.join(os.path.dirname(shown), it.path), it)
                continue
            if at is not None and not mod and it.k == 'Fn' and it.name == 'main':
                continue   # a used file's `main` is dead code: the program's own `main` is the program
            it.module = mod
            if it.k == 'Effect':
                modules[mod]['effects'][it.name] = it.doc
            elif it.k == 'Native':
                m = modules[mod]
                if m['native']:
                    raise DvError(Diag('E-MODULE', it.file, it.line, it.col, "a module has one `native` file"))
                m['native'] = os.path.join(m['dir'], it.path)
                if not os.path.isfile(m['native']):
                    raise DvError(Diag('E-FILE', it.file, it.line, it.col, f"native file `{it.path}` not found next to the module"))
                bad = [t for t in it.targets + [t for _, only in it.links for t in (only or [])] if t not in TARGETS]
                if bad:
                    raise DvError(Diag('E-MODULE', it.file, it.line, it.col, f"unknown target `{bad[0]}`",
                                       "targets: " + ', '.join(TARGETS)))
                m['targets'], m['links'], m['gui'] = it.targets or list(DESKTOP), it.links, it.gui
            items.append(it)

    one(path, path)
    if cases is not None:
        files = sorted(glob.glob(os.path.join(glob.escape(cases), 'dvcase*.dv')))
        if not files:
            raise DvError(Diag('E-CASES', cases, 1, 1, 'no dvcase*.dv files here'))
        for case in files:
            try:
                first = parse(open(case, encoding='utf-8').read(), case)[0]
            except (OSError, IndexError) as err:
                raise DvError(Diag('E-CASES', case, 1, 1, f'invalid case file: {err}'))
            if (first.k != 'Use' or first.module or
                    os.path.realpath(os.path.join(os.path.dirname(case), first.path)) != os.path.realpath(path)):
                raise DvError(Diag('E-CASES', case, 1, 1, 'case belongs to another program'))
            one(case, case)
    # every extern must have its C function in the module's native file — say so here, not as a C error later
    natsrc = {}
    for it in items:
        if it.k == 'Fn' and getattr(it, 'extern', False) and it.module in modules:
            nat = modules[it.module]['native']
            if nat and nat not in natsrc:
                natsrc[nat] = native_source(nat)
            if nat and re.search(r'\bdv_' + re.escape(it.name) + r'\s*\(', natsrc[nat]) is None:
                raise DvError(Diag('E-MODULE', it.file, it.line, it.col,
                                   f"extern `{it.name}` has no C function `dv_{it.name}` in {os.path.basename(nat)}",
                                   f"define `static ... dv_{it.name}(...)` there (or fix the name)"))
    return items, modules


def leading_comment(src):
    out = []
    for ln in src.splitlines():
        if ln.startswith('//'):
            out.append(ln[2:].lstrip(' ') if len(ln) > 2 else '')
        elif ln.strip() == '' and not out:
            continue
        else:
            break
    return '\n'.join(out)


TARGETS = {'native': 'cc', 'win64': 'x86_64-w64-mingw32-gcc', 'win32': 'i686-w64-mingw32-gcc', 'arduino': None,
           'wasm': 'clang', 'linux': 'musl-gcc', 'linux-arm64': 'aarch64-linux-musl-gcc'}
LINUX = ['linux', 'linux-arm64']   # one static file (musl) that runs on any Linux of that CPU, no libraries needed
DESKTOP = ['native', 'win64', 'win32'] + LINUX   # where a module's native code is assumed to work unless it says `targets`

# the sketch next to dovod_prog.c: the only place that touches the Arduino API
ARDUINO_INO = r'''// Written by `dovod build --target arduino`. Do not edit: the program is dovod_prog.c next to this file.
#include <Arduino.h>
extern "C" {
  void dovod_main(void);
  void dv_hw_write(const char* p, long n);
  void dv_hw_trap(const char* msg, const char* loc);
  long dv_hw_ms(void);
  void dv_hw_sleep(long ms);
  void dv_hw_pin_mode(int pin, int mode);
  void dv_hw_pin_write(int pin, int on);
  int dv_hw_pin_read(int pin);
  int dv_hw_adc(int pin);
  void dv_hw_pwm(int pin, int duty);
  int dv_hw_getc(void);
}
void dv_hw_write(const char* p, long n) { Serial.write((const uint8_t*)p, (size_t)n); Serial.write('\n'); }
void dv_hw_trap(const char* msg, const char* loc) {
  for (;;) { Serial.print("trap: "); Serial.print(msg); Serial.print(" (at "); Serial.print(loc); Serial.println(")"); delay(2000); }
}
long dv_hw_ms(void) { return (long)millis(); }
void dv_hw_sleep(long ms) { delay((unsigned long)ms); }
void dv_hw_pin_mode(int pin, int mode) { pinMode(pin, mode == 0 ? OUTPUT : (mode == 2 ? INPUT_PULLUP : INPUT)); }
void dv_hw_pin_write(int pin, int on) { digitalWrite(pin, on ? HIGH : LOW); }
int dv_hw_pin_read(int pin) { return digitalRead(pin) == HIGH ? 1 : 0; }
int dv_hw_adc(int pin) { return (int)analogRead(pin); }
void dv_hw_pwm(int pin, int duty) { analogWrite(pin, duty); }
int dv_hw_getc(void) { return Serial.available() > 0 ? Serial.read() : -1; }
void setup() { Serial.begin(115200); dovod_main(); }
void loop() { delay(1000); }   // reached only if the program's main returns
'''


def build_arduino(res, out_dir, fqbn):
    """Write a sketch folder: OUT/OUT.ino (the shim) + OUT/dovod_prog.c (the program). With fqbn: compile it."""
    name = os.path.basename(os.path.normpath(out_dir))
    os.makedirs(out_dir, exist_ok=True)
    csrc = CGen(res.ck, 'run', 'arduino').program()
    with open(os.path.join(out_dir, 'dovod_prog.c'), 'w') as f:
        f.write(csrc)
    with open(os.path.join(out_dir, name + '.ino'), 'w') as f:
        f.write(ARDUINO_INO)
    print(f"wrote sketch {out_dir}/ ({name}.ino + dovod_prog.c)")
    if not fqbn:
        print(f"compile:  arduino-cli compile --fqbn <board> {out_dir}")
        return 0
    if shutil.which('arduino-cli') is None:
        raise SystemExit("--fqbn needs `arduino-cli` on PATH")
    r = subprocess.run(['arduino-cli', 'compile', '--fqbn', fqbn, '--build-path', os.path.join(out_dir, 'build'), out_dir],
                       capture_output=True, text=True)
    tail = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.strip()]
    print('\n'.join(tail[-12:] if r.returncode else tail[-4:]))
    return r.returncode
WIN_LIBS = ['-lshell32']


def compile_c(csrc, out, opt, target='native', gui=False, links=(), defines=()):
    cdir = os.path.dirname(out)
    cfile = os.path.join(cdir, os.path.basename(out) + '.c')
    with open(cfile, 'w') as f:
        f.write(csrc)
    extra = os.environ.get('DOVOD_CFLAGS', '').split() + list(defines)
    cc = TARGETS[target]
    if target == 'linux-arm64' and shutil.which(cc) is None:   # where tools/musl-arm64.sh puts it
        own = os.environ.get('DOVOD_ARM64_CC') or os.path.expanduser('~/.local/musl-arm64/bin/musl-gcc')
        cc = own if os.path.isfile(own) else cc
    if shutil.which(cc) is None:
        how = {'linux': 'apt install musl-tools',
               'linux-arm64': 'tools/musl-arm64.sh builds it into ~/.local (musl for ARM, about a minute)'}
        raise SystemExit(f"target {target} needs the C compiler `{cc}` (Debian/Parrot: {how.get(target, 'apt install mingw-w64')})")
    libs = ['-lm']
    if target in LINUX:
        extra = extra + ['-static', '-s']   # one file, runs on any Linux with this CPU
    elif target != 'native':
        extra = extra + ['-static', '-s']   # one .exe, no MinGW DLLs next to it
        libs = libs + WIN_LIBS + (['-mwindows'] if gui else [])
    libs = libs + list(links)
    r = subprocess.run([cc, '-std=gnu11', opt, '-w'] + extra + ['-o', out, cfile] + libs,
                       capture_output=True, text=True)
    if r.returncode != 0:
        keep = os.path.join(tempfile.gettempdir(), 'dovod_failed.c')
        shutil.copy(cfile, keep)
        raise SystemExit(f"internal error: generated C did not compile (this is a Dovod bug, kept at {keep})\n"
                         + r.stderr[:3000])


def trial_limits():
    import resource
    for kind, bound in [(resource.RLIMIT_AS, 768 << 20), (resource.RLIMIT_STACK, 64 << 20)]:
        soft, hard = resource.getrlimit(kind)
        resource.setrlimit(kind, (bound if hard == resource.RLIM_INFINITY else min(bound, hard), hard))


def big_stack():
    """Examples run under mutants may recurse far deeper than the real code; give them room."""
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
        want = 1 << 30
        if hard != resource.RLIM_INFINITY:
            want = min(want, hard)
        resource.setrlimit(resource.RLIMIT_STACK, (want, hard))
    except Exception:
        pass


class Result:
    def __init__(self):
        self.diags, self.warns, self.fns = [], [], []
        self.ck = None
        self.ok = False
        self.bm_partial = False
        self.proof = None


def analyse(path, run_examples=True, probe=None, trace=False, extra=None, cases=None, simulated=False):
    """Static check, then (if clean) compile and run every example with coverage.
    probe = a set of function names: run only their examples, skip strength (used to confirm counterexamples)."""
    res = Result()
    try:
        items, modules = load(path, cases)
    except DvError as ex:
        res.diags.extend(ex.diags)
        return res
    if extra:
        for item in items:
            if item.k == 'Fn' and item.name in extra:
                item.exs += extra[item.name]
    ck = Checker(items, modules)
    res.ck = ck
    res.diags = ck.run()
    if res.diags:
        return res
    rep = {}
    for f in ck.fns.values():
        n = f.node
        kind = 'shell' if (f.name == 'main' or f.uses and not n.exs) else ('assumed' if n.assume else 'self-checked')
        rep[f.name] = {'name': f.name, 'status': kind, 'uses': list(f.uses), 'examples': len(n.exs), 'passed': 0,
                       'blocks': 0, 'hit': 0, 'unreached': [], 'assume': n.assume[0] if n.assume else None,
                       'line': n.line, 'lines': n.end_line - n.line + 1, 'file': n.file,
                       'mutants': 0, 'killed': 0, 'weak': [],
                       'module': n.module if (n.module and not ck.modules[n.module]['root']) else None}
        if n.extern:
            rep[f.name]['status'] = 'extern'
    if run_examples:
        gen = CGen(ck, 'test', 'simulation' if simulated else 'native')
        gen.probe = probe
        gen.trace = trace
        csrc = gen.program()
        tmp = tempfile.mkdtemp(prefix='dovod_')
        try:
            exe = os.path.join(tmp, 'test')
            # DOVOD_CFLAGS (sanitizers) asks for a real run
            key = None if os.environ.get('DOVOD_CFLAGS') else \
                cache.run_id(csrc, shutil.which(TARGETS['native']), (), getattr(probe, 'bounded', False))
            known = cache.recall_run(key)
            if known is None:
                compile_c(csrc, exe, '-O0')
            try:
                out = subprocess.CompletedProcess(exe, 0, '\n'.join(known), '') if known is not None else \
                      subprocess.run([exe], capture_output=True, text=True, errors="replace", timeout=60,
                                     preexec_fn=(trial_limits if getattr(probe, 'bounded', False) else big_stack)
                                     if os.name == 'posix' else None)
                lines, crashed = out.stdout.splitlines(), out.returncode != 0
                why = f"crashed (exit code {out.returncode}; e.g. stack overflow from deep recursion)"
                if known is None and not crashed and not any(ln.startswith('BMSTOP') for ln in lines):
                    cache.remember_run(key, lines)     # a run cut short by the clock is not an outcome
            except subprocess.TimeoutExpired as ex:
                lines = (ex.stdout or b'').decode('utf-8', 'replace').splitlines()
                crashed = True
                why = "did not finish within 60 s (endless loop or very slow code)"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        done = set()
        res.traps = {}
        res.sites, res.direct, res.outcomes = {}, {}, {}
        names = list(ck.fns)
        for ln in lines:
            p = ln.split('\t')
            if p[0] == 'DIRECT':
                res.direct.setdefault(int(p[1]), set()).add(names[int(p[2])])
            elif p[0] == 'SITE':
                res.sites[gen.exs[int(p[1])][0]] = p[2]
            elif p[0] == 'EX':
                i = int(p[1])
                done.add(i)
                fn, e = gen.exs[i]
                if p[2] == 'trap':
                    res.traps[i] = p[3]
                res.outcomes[i] = (fn, e, p[2] == 'ok')
                if p[2] == 'ok':
                    rep[fn]['passed'] += 1
                elif p[2] == 'fail':
                    msg = f"example failed: `{e.src}`"
                    if len(p) >= 5:
                        msg += f" — got {p[3]}, expected {p[4]}"
                    res.diags.append(Diag('E-EXAMPLE', e.file, e.line, e.col, msg,
                                          f"fix `{fn}` (or the example, if the example is what is wrong)"))
                else:
                    res.diags.append(Diag('E-EXAMPLE', e.file, e.line, e.col,
                                          f"example trapped: `{e.src}` — {p[3] if len(p) > 3 else ''}"))
            elif p[0] == 'NORUN':
                fn, e = gen.exs[int(p[1])]
                res.diags.append(Diag('E-EVIDENCE', e.file, e.line, e.col,
                                      f"this example mentions `{fn}` but never runs it (`and`/`or` skipped the call): `{e.src}`",
                                      f"make the call to `{fn}` unconditional: `ex {fn}(...) == <value>`"))
                rep[fn]['vacuous'] = rep[fn].get('vacuous', 0) + 1
            elif p[0] == 'MUT':
                fired, survived = int(p[2]), int(p[3])
                if fired and survived == fired:
                    fn, e = gen.exs[int(p[1])]
                    res.diags.append(Diag('E-VACUOUS', e.file, e.line, e.col,
                                          f"this example also passes when `{fn}` returns a different value "
                                          f"(zero or a perturbed result), so it does not pin down `{fn}`: `{e.src}`"
                                          if not ck.fns[fn].uses else
                                          f"this example also passes when `{fn}` does nothing, so it does not pin down `{fn}`: `{e.src}`",
                                          f"compare the result with a concrete expected value: `ex {fn}(...) == <value>`"
                                          + (" — or say `after` what it must have changed" if ck.fns[fn].uses else '')))
                    rep[fn]['vacuous'] = rep[fn].get('vacuous', 0) + 1
            elif p[0] == 'COV':
                c = gen.cov[int(p[1])]
                c['count'] = int(p[2])
            elif p[0] == 'BM':
                m = gen.bmuts[int(p[1]) - 1]
                if int(p[3]):
                    r = rep[m['fn']]
                    r['mutants'] += 1
                    if int(p[2]):
                        r['killed'] += 1
                    else:
                        r['weak'].append(m)
            elif p[0] == 'BMSTOP':
                res.bm_partial = True
        if crashed and len(done) == len(gen.exs):
            res.bm_partial = True   # every example ran; the crash/timeout was in the strength phase
        if crashed:
            for i, (fn, e) in enumerate(gen.exs):
                if i not in done:
                    res.diags.append(Diag('E-EXAMPLE', e.file, e.line, e.col,
                                          f"example {why}: `{e.src}`"))
                    break
        for c in gen.cov:
            r = rep[c['fn']]
            if r['status'] == 'shell' or c['skip']:
                continue
            r['blocks'] += 1
            if c.get('count', 0) > 0:
                r['hit'] += 1
            else:
                r['unreached'].append((c['line'], c['kind']))
        for r in rep.values():
            if r['status'] == 'self-checked':
                if r['passed'] < r['examples'] or r.get('vacuous'):
                    r['status'] = 'failed'
                elif r['hit'] < r['blocks']:
                    r['status'] = 'partial'
                    for line, kind in r['unreached']:
                        res.warns.append(Diag('W-UNREACHED', r['file'], line, 1,
                                              f"no example ever runs this `{kind}` block of `{r['name']}`",
                                              "add an `ex` that reaches it"))
    # Propagate each assumption to its callers. An example anywhere along
    # the path makes it evidence-only unless a runtime path also exists.
    callers = {name: set() for name in rep}
    for f in ck.fns.values():
        for callee in f.calls:
            callers[callee].add(f.name)
        rep[f.name].update(rests_on=[], example_only=[])
    for root in sorted(name for name, row in rep.items() if row['assume']):
        seen, stack = set(), [(root, False)]
        while stack:
            x, example = stack.pop()
            if (x, example) in seen:
                continue
            seen.add((x, example))
            for caller in callers[x]:
                stack.append((caller, example or x not in ck.fns[caller].runtime_calls))
        for name, example in seen:
            if name == root or (example and (name, False) in seen):
                continue
            rep[name]['rests_on'].append(root)
            if example:
                rep[name]['example_only'].append(root)
    res.fns = [rep[f] for f in ck.fns]
    for d in ck.late:
        res.diags = [x for x in res.diags if (x.file, x.line, x.col) != (d.file, d.line, d.col)]
        res.diags.append(d)
        for f in res.fns:
            if f['file'] == d.file and f['line'] <= d.line <= f['line'] + f['lines'] and f['status'] != 'shell':
                f['status'] = 'failed'
    res.diags.sort(key=lambda d: (d.file, d.line, d.col))
    res.ok = not res.diags
    return res


def report(res, as_json, quiet_ok=False):
    if as_json:
        witness = {}
        if hasattr(res, 'witness_ok'):
            witness = dict(witness_ok=res.witness_ok, witness_errors=[d.to_dict() for d in res.witness_errors])
        print(json.dumps({**witness, 'ok': res.ok, 'errors': [d.to_dict() for d in res.diags],
                          'warnings': [d.to_dict() for d in res.warns],
                          'functions': [{k: ([{x: m[x] for x in ('line', 'col', 'what')} for m in v] if k == 'weak' else v)
                                         for k, v in f.items() if k not in ('file',)} for f in res.fns]},
                         ensure_ascii=False, indent=1))
        return
    for d in res.diags:
        print(d.text(), file=sys.stderr)
    for d in res.warns:
        print(d.text(), file=sys.stderr)
    if res.diags:
        shown = [d for d in res.diags if d.code != 'E-MORE']
        hidden = sum(int(d.msg.split()[1]) for d in res.diags if d.code == 'E-MORE')
        print(f"FAILED: {len(shown) + hidden} error(s)", file=sys.stderr)
    elif not quiet_ok:
        own = [f for f in res.fns if not f['module']]
        ex = sum(f['passed'] for f in own)
        print(f"OK: {len(own)} function(s), {ex} example(s) passed"
              + (f", {len(res.warns)} warning(s)" if res.warns else ''))
        for line in module_lines(res):
            print(line)
        mt, kl = sum(f['mutants'] for f in own), sum(f['killed'] for f in own)
        if mt:
            print(f"strength: the examples notice {kl} of {mt} small changes to the code"
                  + (f" — `dovod weak` lists the {mt - kl} they miss" if kl < mt else '')
                  + (" (time limit hit: not all changes were tried)" if res.bm_partial else ''))
        elif res.bm_partial:
            print("strength: not measured — the strength phase stopped before any result (time limit, or the test "
                  "program was killed: out of memory?)")
        pl = proof_line(res)
        if pl:
            print(pl)
        tl = total_line(res)
        if tl:
            print(tl)


def manifest(ck):
    used = []
    if 'main' in ck.fns:
        used = ck.fns['main'].uses
    else:
        for f in ck.fns.values():
            for u in f.uses:
                if u not in used:
                    used.append(u)
    return used


def apply_witness(res, wpath):
    """Run a witness file (examples by another author that `use` this code). Functions it calls
    directly become `witnessed` (all its examples pass) or `witness-failed`."""
    w = analyse(wpath, trace=True)
    res.witness_ok = False
    if w.ck is None or any(d.code != 'E-EXAMPLE' for d in w.diags):
        res.diags.extend(w.diags)
        res.ok = False
        return w
    wfile = os.path.realpath(wpath)
    own = {f['name']: f for f in res.fns}
    hits = {}
    for i, (fn, example, passed) in w.outcomes.items():
        if os.path.realpath(example.file) != wfile:
            continue
        for callee in w.direct.get(i, ()):
            if callee not in own:
                continue
            source = os.path.realpath(w.ck.fns[callee].node.file)
            if source == wfile or source != os.path.realpath(own[callee]['file']):
                continue
            h = hits.setdefault(callee, [0, 0])
            h[0] += 1
            h[1] += int(passed)
    res.witness_ok = bool(hits) and w.ok
    if not hits:
        res.warns.append(Diag('W-WITNESS', wpath, 1, 1, 'no independent example directly ran a matching definition'))
    for name, (total, ok) in hits.items():
        f = own[name]
        f['witness'] = f"{ok}/{total}"
        if f['status'] in ('assumed', 'partial'):
            continue
        if ok < total:
            f['status'] = 'witness-failed'
        elif f['status'] == 'self-checked':
            f['status'] = 'witnessed'
    return w


def cmd_trust(res, path, witness=None):
    ck = res.ck
    used = manifest(ck)
    print(f"TRUST LEDGER  {path}")
    if witness is not None and not res.witness_ok:
        print("  witness: failed or no matching direct calls")
    print("  can:    " + ('; '.join(f"{ck.effect_doc[u]} ({u})" for u in used) or "nothing but compute"))
    extra = [] if any(u in ('web', 'ui') for u in used) else ["network"]   # the only effects that open a port
    if 'proc' not in ck.effects:                                            # module proc not loaded: no way to start a program
        extra.append("run other programs")
    print("  cannot: " + '; '.join([ck.effect_doc[u] for u in ck.effects if u not in used] + extra))
    print()
    shown = [f for f in res.fns if not f['module']]
    w = max([len('function')] + [len(f['name']) for f in shown])
    print(f"  {'function'.ljust(w)}  status          examples  blocks  strength  proof   notes")
    for f in shown:
        st = f['status']
        exs = f"{f['passed']}/{f['examples']}" if st not in ('shell', 'assumed') or f['examples'] else '-'
        bl = f"{f['hit']}/{f['blocks']}" if f['blocks'] else '-'
        notes = []
        if f.get('total'):
            notes.append("total")
        if f['assume']:
            notes.append(f"ASSUMED: \"{f['assume']}\"")
        if st == 'shell':
            notes.append("effects: " + (', '.join(f['uses']) or 'none'))
        elif f['uses'] and st != 'extern':
            notes.append("effects: " + ', '.join(f['uses']) + " (its examples run in memory)")
        if st == 'extern':
            notes.append("native code" + (", effects: " + ', '.join(f['uses']) if f['uses'] else ''))
        if f['unreached']:
            notes.append("never ran: " + ', '.join(f"line {l} ({k})" for l, k in f['unreached']))
        if f.get('witness'):
            notes.append(f"independent examples passed: {f['witness']}")
        if f['rests_on']:
            notes.append("rests on assumed: " + ', '.join(f['rests_on']))
        if f['example_only']:
            notes.append("examples only: " + ', '.join(f['example_only']))
        sg = f"{f['killed']}/{f['mutants']}" if f['mutants'] else '-'
        pd = f.get('proof')
        pf = f"{pd['proved']}/{pd['claims']}" if pd else '-'
        if pd and pd['counter']:
            notes.append(f"counterexample for {pd['counter']} claim(s) (dovod prove)")
        if f.get('loops_open'):
            notes.append("loop not shown to end: line " + ', '.join(map(str, f['loops_open'])))
        print(f"  {f['name'].ljust(w)}  {st.ljust(14)}  {exs.ljust(8)}  {bl.ljust(6)}  {sg.ljust(8)}  {pf.ljust(6)}  {'; '.join(notes)}")
    cnt = {}
    for f in shown:
        cnt[f['status']] = cnt.get(f['status'], 0) + 1
    total = sum(f['lines'] for f in shown)
    shell = sum(f['lines'] for f in shown if f['status'] == 'shell')
    for line in module_lines(res):
        print("  " + line)
    print()
    if witness is not None and witness.diags:
        print("  independent examples that failed:")
        for d in witness.diags:
            print(f"    {d.file}:{d.line}: {d.msg}")
        print()
    print("  self-checked = agrees with its author's own examples: catches slips, not a misread task.")
    print("  strength     = how many small changes to the body (a number +1, `<` to `<=`, `+` to `-`, a removed")
    print("                 assignment...) make some example fail. `dovod weak FILE` lists the ones nothing notices.")
    if res.bm_partial:
        print("                 NOTE: the strength phase was cut short (time limit or a crash under a changed body):")
        print("                 not every change was tried, the strength numbers above are incomplete.")
    print("  witnessed    = also passed examples written by someone else (--witness FILE).")
    if res.proof is not None:
        print("  proof        = claims shown to hold for EVERY input (each `give`, each callee's `need`, no index/slice/")
        print("                 division trap) out of all such claims; `dovod prove FILE` lists the rest. A proof covers")
        print("                 only what the contract states.")
        print("  total        = for every input its `need` allows the function returns and keeps its `give`: no trap of")
        print("                 any kind (Int overflow included) and no endless loop. Short of memory or stack running out.")
        for line in (proof_line(res), total_line(res)):
            print("                 " + (line or ''))
    else:
        print("  proof        = - : the Z3 solver is not installed (`sudo apt install python3-z3`), no proofs were tried.")
    print("  summary: " + ', '.join(f"{v} {k}" for k, v in cnt.items())
          + f". Unchecked shell = {shell} of {total} function lines ({100 * shell // max(total, 1)}%).")
    assumed = [f for f in res.fns if f['assume']]
    if assumed:
        print("  taken on faith:")
        for f in assumed:
            deps = [g['name'] for g in res.fns if f['name'] in g['rests_on']]
            print(f"    - {f['name']}: \"{f['assume']}\"" + (f"  -> affects: {', '.join(deps)}" if deps else ''))
    else:
        print("  taken on faith: nothing.")
    print("  outside this ledger (no example reaches it):")
    for line in outside(ck):
        print("    - " + line)


def clines(name):
    """lines of C, with the files it includes; lines of bare numbers (data such as a font) do not count"""
    try:
        src = native_source(name if os.path.isabs(name) else os.path.join(HERE, name))
    except OSError:
        return 0
    return sum(1 for ln in src.splitlines() if not re.fullmatch(r'[\s0-9,-]*', ln) or not ln.strip())


def module_lines(res):
    """One line per module the program uses: what in it is native (unchecked) and what is exampled Dovod."""
    out = []
    for name, m in res.ck.modules.items():
        if m['root']:
            continue
        fs = [f for f in res.fns if f['module'] == name]
        ext = sum(1 for f in fs if f['status'] == 'extern')
        dv = [f for f in fs if f['status'] != 'extern']
        s = f"module {name}: {ext} native function(s)"
        if m['native']:
            s += f" ({clines(os.path.abspath(m['native']))} lines of C, targets: {', '.join(m['targets'])})"
        if dv:
            mt, kl = sum(f['mutants'] for f in dv), sum(f['killed'] for f in dv)
            s += f"; {len(dv)} Dovod function(s), {sum(f['passed'] for f in dv)} example(s) passed"
            if mt:
                s += f", strength {kl}/{mt}"
        out.append(s)
    return out


def outside(ck):
    """What the examples can never vouch for: code that is not Dovod."""
    out = [f"Dovod's C runtime under every program (text, lists, traps): {clines('rt_pre.h') + clines('rt_post.h')} lines of C"]
    for name, m in ck.modules.items():
        ext = [f.name for f in ck.fns.values() if f.node.extern and f.node.module == name]
        if ext:
            n = clines(os.path.abspath(m['native'])) if m['native'] else 0
            what = '; '.join(m['effects'].values()) or 'native code'
            out.append(f"module `{name}`: {len(ext)} native function(s), {n} lines of C — {what}. "
                       "What that code really does is NOT checked here")
    shells = [f.name for f in ck.fns.values() if (f.uses and not f.node.exs or f.name == 'main') and not f.node.extern
              and not (f.node.module and not ck.modules[f.node.module]['root'])]
    if shells:
        out.append("the shell functions themselves (" + ', '.join(shells) + "): they run only in the real program")
    tried = [f.name for f in ck.fns.values() if f.uses and f.node.exs and not f.node.module]
    if tried:
        out.append("how a real disk, clock or console behaves under " + ', '.join(tried) + ": their examples ran in memory")
    out.append("whether the task was understood: examples by the code's author share the author's reading of it")
    return out


def cmd_weak(res):
    n = 0
    own = [f for f in res.fns if not f['module']]
    for f in own:
        for m in f['weak']:
            n += 1
            print(f"{m['file']}:{m['line']}:{m['col']}: W-WEAK: in `{f['name']}` no example notices if {m['what']}")
    mt, kl = sum(f['mutants'] for f in own), sum(f['killed'] for f in own)
    print(f"{kl} of {mt} small changes are noticed by the examples; {n} are not."
          + (" Time limit hit: not all were tried." if res.bm_partial else ''))
    if n:
        print("Each line above is a place where the code could be wrong and every example would still pass.\n"
              "Add an example that pins it down — or leave it if the change cannot matter (e.g. `<` vs `<=` where both give the same result).")


def cmd_card(ck, path):
    print(f"// card of {path}: everything needed to call this code without reading its bodies")
    for it in ck.items:
        if it.module and not ck.modules[it.module]['root']:
            continue
        if it.k == 'Effect':
            print(f"effect {it.name}  // {it.doc}")
        elif it.k == 'Record':
            print(f"record {it.name} {{ " + ', '.join(f"{n}: {tystr(t)}" for n, t, _ in it.fields) + " }")
        elif it.k == 'Enum':
            vs = [v + (f"({', '.join(f'{n}: {tystr(t)}' for n, t, _ in fs)})" if fs else '') for v, fs, _ in it.variants]
            print(f"enum {it.name} {{ " + ', '.join(vs) + " }")
        elif it.k == 'Const':
            print(f"const {it.name}: {tystr(it.ty)}")
        elif it.k == 'Fn' and it.extern:
            try:
                src = open(it.file, encoding='utf-8').read().splitlines()
                print('\n'.join(src[it.line - 1:it.end_line]))
            except OSError:
                print(it.sig)
        elif it.k == 'Fn' and it.name != 'main':
            print(it.sig)
            if it.uses:
                print("  uses " + ', '.join(u for u, _ in it.uses))
            for e in it.needs:
                print("  need " + e.src)
            for e in it.gives:
                print("  give " + e.src)
            for e in it.exs[:2]:
                print("  ex " + e.src)
            if it.assume:
                print(f"  assume \"{it.assume[0]}\"")


def wasm_exports_ok(ck, names):
    """--export NAMES: each must be a pure function whose parameters and result are all Text."""
    for n in names:
        f = ck.fns.get(n)
        if f is None:
            raise SystemExit(f"--export: no function `{n}`")
        if f.uses or f.ret != 'Text' or any(t != 'Text' for _, t in f.params) or len(f.params) > 8:
            raise SystemExit(f"--export: `{n}` must be pure and take/return only Text (at most 8 parameters); "
                             "the page and the program exchange text (e.g. JSON)")


def build_wasm(res, out, exports, opt='-O2'):
    if not exports:
        raise SystemExit("--target wasm needs --export f,g: the pure Text -> Text functions the page will call")
    wasm_exports_ok(res.ck, exports)
    if shutil.which('clang') is None or shutil.which('wasm-ld') is None and not os.path.exists('/usr/lib/llvm-19/bin/wasm-ld'):
        raise SystemExit("target wasm needs clang + wasm-ld + wasi-libc (Debian/Parrot: apt install clang lld wasi-libc)")
    csrc = CGen(res.ck, 'run', 'wasm', exports).program()
    cfile = out + '.c'
    with open(cfile, 'w') as f:
        f.write(csrc)
    r = subprocess.run(['clang', '--target=wasm32-wasi', '-std=gnu11', opt, '-w', '-nostartfiles',
                        '/usr/lib/wasm32-wasi/crt1-reactor.o', '-Wl,--no-entry', '-Wl,--export=_initialize', '-Wl,-z,stack-size=8388608', '-Wl,--initial-memory=33554432',
                        '-Wl,--max-memory=1073741824', '-Wl,--allow-undefined-file=/dev/null',
                        '-o', out, cfile, '-lm'], capture_output=True, text=True)
    if r.returncode != 0:
        keep = os.path.join(tempfile.gettempdir(), 'dovod_failed.c')
        shutil.copy(cfile, keep)
        raise SystemExit(f"internal error: generated C did not compile for wasm (kept at {keep})\n" + r.stderr[:3000])
    os.remove(cfile)


def build(res, out, opt='-O2', target='native', ui=None):
    if 'main' not in res.ck.fns:
        raise SystemExit("no `fn main()` in this program; nothing to run (use `dovod check` for libraries)")
    gen = CGen(res.ck, 'run', target)
    csrc = gen.program()
    if gen.stubs and target != 'native':   # the program uses a module that has no code for this target
        miss = sorted({n for n, m in res.ck.modules.items() if m['native'] and target not in m['targets']})
        print(f"W-TARGET: module {', '.join(miss)} has no code for {target}: the program stops with a trap "
              f"when it calls it", file=sys.stderr)
    mods = [m for m in res.ck.modules.values() if m['native'] and target in m['targets']]
    compile_c(csrc, out, opt, target, any(m['gui'] for m in mods),
              [l for m in mods for l, only in m['links'] if only is None or target in only],
              [f"-DDV_UI_DEFAULT={ {'window': 1, 'browser': 2}[ui] }"] if ui else [])
    try:
        os.remove(out + '.c')
    except OSError:
        pass


USAGE = """dovod — a language where code carries its evidence
  dovod check FILE [--cases DIR] [--json]     type-check, run every example, report
  dovod run   FILE [ARGS...]    check, compile, run
  dovod build FILE [-o OUT] [--target native|win64|win32|linux|linux-arm64] [--ui window|browser]
                                check, compile to a binary (win64/win32: a Windows .exe via MinGW;
                                linux/linux-arm64: one static file for any Linux on x86-64 / ARM64;
                                --ui: where a `ui` program shows itself — default: by itself)
  dovod build FILE --target wasm --export f,g [-o OUT.wasm]
                                a WebAssembly module for a web page: the page calls the pure Text -> Text
                                functions f, g (`dovod spec wasm` — the page side, a ready loader)
  dovod build FILE --target arduino [-o DIR] [--fqbn BOARD]
                                write a sketch folder for a microcontroller board (see `dovod spec mcu`);
                                with --fqbn also compile it with arduino-cli
  dovod challenge FILE [FUNCTION] [--total] [--limit N] [--save DIR] [--json]
                                try boundary inputs, save failing cases for check --cases DIR
  dovod simulate FILE SCENARIO.json
                                run main with virtual files and optional Dovod mocks
  dovod trust FILE [--witness W.dv] [--strict] [--json]
                                ledger: what the program can do, what is checked, what is assumed;
                                W.dv = examples by another author (`use`s FILE)
  dovod weak  FILE              places where the code could change and no example would notice
  dovod prove FILE [--open] [--total] [--json]
                                claims shown for EVERY input (give, need at calls, no index/division trap,
                                loops end), counterexamples run to confirm them; needs the Z3 solver
  dovod card  FILE              interface only (signatures, contracts, examples) for another agent
  dovod context FILE NAME [--callers] [--budget TOKENS]
                                before changing one function: its code, contracts of what it calls, the types it
                                uses, the exact lines that call it, which examples will recheck it — nothing else;
                                --callers: also the whole code of every direct caller (to change a signature or name)
  dovod replace FILE NEW.dv [--accept-change] [--base SHA] [--dry] [--drop NAME] [--allow-errors] [--strength] [--json]
                                put every fn/record/enum/const of NEW.dv into FILE by name (replace or add; `-` =
                                stdin), check the result in memory and write only if it passes; says what changed
                                (--strength: also measure the examples' strength — slower)
  dovod spec                    print the whole language spec (fits in one context window)
  dovod modules                 list the modules (`use NAME`); `dovod spec NAME` prints a module's page,
                                `dovod spec modules` — how to write one
"""


PROOF_BUDGET = 15.0     # seconds for the solver per check; past it the rest is "not tried"
PROVE_BUDGET = 60.0     # the same for `dovod prove`, where the proofs are what was asked for
KIND_WORD = {'give': 'give', 'need': 'need at a call', 'index': 'index in range', 'slice': 'slice in range',
             'byte': 'from_byte in 0..255', 'div': 'divisor not zero', 'pop': 'pop on a non-empty list',
             'trap': 'trap unreachable', 'overflow': 'no Int overflow', 'pattern': 'pattern not empty'}


def run_proofs(res, only=None, budget=None, again=False):
    """Proofs beyond examples (dovod/prove.py). Needs Z3; without it res.proof stays None.
    only = a set of function names to prove (default: every function of the program itself)."""
    res.proof = None
    if provemod.z3 is None or res.ck is None or not res.ok or os.environ.get('DOVOD_PROOFS') == '0':
        return
    own = {f['name'] for f in res.fns if not f['module'] and (only is None or f['name'] in only)}
    p = provemod.prove(res.ck, only=own, budget=budget or PROOF_BUDGET, again=again)
    res.proof = p
    by = {f['name']: f for f in res.fns}
    for o in p.obs:
        d = by[o.fn].get('proof') or {'claims': 0, 'proved': 0, 'counter': 0, 'open': 0}
        by[o.fn]['proof'] = d
        d['claims'] += 1
        d['proved' if o.status == 'proved' else 'counter' if o.status == 'refuted' else 'open'] += 1
    for fn, why in p.total.items():
        by[fn]['total'] = not why
    for fn, s, st in p.loop_info:
        if st != 'ends':
            by[fn].setdefault('loops_open', []).append(s.line)
    for fn, g in p.empty_gives:
        res.warns.append(Diag('W-EMPTY-GIVE', g.file, g.line, g.col,
                              f"`give {g.src}` holds whatever `{fn}` returns: it says nothing about the body",
                              "state what the result must be (`give out >= lo and out <= hi`), or drop the line"))
    for o in p.obs:
        if o.status == 'refuted' and o.kind == 'give':
            res.warns.append(Diag('W-GIVE-FAILS', o.node.file, o.node.line, o.node.col,
                                  f"`{o.fn}` can break its own contract here, for {o.model}: {o.what.replace(' on this `return`', '')}",
                                  f"`dovod prove {os.path.basename(o.node.file)}` runs it to confirm; then fix the body or add a `need`"))


def proof_line(res):
    p = res.proof
    if p is None:
        return None
    real = [o for o in p.obs if not o.trivial and o.status != 'skipped']
    pr = sum(o.status == 'proved' for o in real)
    cx = sum(o.status == 'refuted' for o in real)
    loops = [st for _, _, st in p.loop_info]
    txt = f"proofs: {pr} of {len(real)} claims hold for every input"
    if cx:
        txt += f", {cx} have a counterexample"
    if loops:
        txt += f"; {sum(st == 'ends' for st in loops)} of {len(loops)} `while` loops shown to end"
    if p.partial:
        txt += " (time limit hit: not all claims were tried)"
    return txt + (" — `dovod prove` lists them" if len(real) > pr or loops.count('ends') < len(loops) else '')


def total_line(res):
    """Beyond the claims: Int operations that cannot overflow, and functions that cannot fail at all."""
    p = res.proof
    if p is None or not p.total:
        return None
    ar = [o for o in p.arith if not o.trivial]
    txt = f"total: {sum(not w for w in p.total.values())} of {len(p.total)} pure functions can never trap and always end"
    if ar:
        txt += f"; {sum(o.status == 'proved' for o in ar)} of {len(ar)} Int operations cannot overflow"
    if p.rest_partial:
        txt += " (time limit hit: not all were tried)"
    return txt + (" — `dovod prove --total` says what stops the rest" if any(p.total.values()) else '')


class ProofProbe(set):
    locations = True
    bounded = True


def confirm(res, path, p, obs):
    """Run each counterexample that can be written as literals: only the matching trap confirms it."""
    obs = [o for o in obs if (o.status == 'refuted' or o.candidate is not None) and o.args is not None
           and not res.ck.fns[o.fn].uses and o.fn != 'main']
    if not obs:
        return
    # never written: it lives in OVERRIDE, beside the program, so that its own ./modules are found
    pf = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))), '.dovod_probe.dv')
    try:
        src = [f'use "{os.path.abspath(path)}"', '']
        names = {}
        for i, o in enumerate(obs):
            g = res.ck.fns[o.fn]
            call = f"{o.fn}({', '.join(o.args)})"
            body = f"  let _r = {call}" if g.ret != 'Void' else f"  {call}"
            name = f"dvprobe{i}"
            names[name] = o
            src += [f"fn {name}() -> Bool", f"  ex {name}() == true", "{", body, "  return true", "}", ""]
        OVERRIDE[pf] = '\n'.join(src)
        r = analyse(pf, probe=ProofProbe(names))
        if r.ck is None or any(d.code not in ('E-EXAMPLE', 'E-VACUOUS') for d in r.diags):
            return                      # the probe did not build: leave them unconfirmed
        trapped = {fn: r.traps.get(i, "") for i, (fn, _, _) in r.outcomes.items()}
        changed = False
        for name, o in names.items():
            if name not in trapped:
                continue
            msg = trapped[name]
            site = f"{o.fn}:{o.node.line}:{o.node.col}"
            if o.clause:
                owner = o.fn if o.kind == 'give' else o.node.name
                loc = f"{owner}:{o.clause.line}:{o.clause.col}"
                match = (r.sites.get(name) == site and msg.endswith(f"(at {loc})")
                         and msg.startswith(o.kind + ' failed: '))
            else:
                match = msg.endswith(f"(at {site})")
                if o.kind == 'div':
                    match = match and msg.startswith("division by zero")
                if o.kind == 'overflow':
                    match = match and msg.startswith("integer overflow")
            if o.candidate is not None:
                if not match:
                    continue
                o.model, o.status = o.candidate, 'refuted'
                changed = True
            o.confirmed = msg if match else False
            if not match:
                # An earlier trap or a successful run cannot establish this failure.
                o.other_trap, o.status = msg or None, 'open'
                changed = True
        if changed:
            p.total = p.totals()         # regenerate reasons after a verdict changes
    finally:
        OVERRIDE.pop(pf, None)


def show_total(res, path):
    p = res.proof
    claims = p.obs + p.arith
    confirm(res, path, p, claims)
    sure = {(o.node.line, o.node.col, o.fn, f"fails: {o.what}") for o in claims if o.confirmed}
    good = [fn for fn, w in p.total.items() if not w]
    print(f"TOTAL — for every input its `need` allows it returns, keeps its `give` and never traps ({len(good)}): "
          + (', '.join(good) or 'none'))
    for fn, why in p.total.items():
        if not why:
            continue
        print(f"not total: {fn}")
        for node, w in sorted(why, key=lambda x: (x[0] is None, x[0].line if x[0] else 0, x[0].col if x[0] else 0)):
            at = f"{os.path.relpath(node.file)}:{node.line}:{node.col}: " if node is not None else ''
            print(f"    {at}{w}" + (" (confirmed by running)" if node is not None and (node.line, node.col, fn, w.split(' — for ')[0]) in sure else ''))
    print(total_line(res) or "total: no pure functions here")
    print("`fails` = here is an input: rule it out with a `need` or handle it. `open` = the prover could not tell: a\n"
          "`need` that bounds the inputs (`need n <= 1000000`) often settles it. Memory or stack running out is not covered.")


def cmd_prove(res, path, show_open=False, as_json=False, total=False):
    if provemod.z3 is None:
        print("proofs need the Z3 solver: `sudo apt install python3-z3` or `pip install z3-solver`", file=sys.stderr)
        return 2
    p = res.proof
    if total and not as_json:
        show_total(res, path)
        return 0
    confirm(res, path, p, p.obs + (p.arith if total else []))
    if as_json:
        print(json.dumps({'claims': [dict(o.to_dict(), trivial=o.trivial, confirmed=o.confirmed, other_trap=o.other_trap) for o in p.obs],
                          'loops': [{'fn': fn, 'line': s.line, 'status': st} for fn, s, st in p.loop_info],
                          'empty_gives': [{'fn': fn, 'line': g.line, 'give': g.src} for fn, g in p.empty_gives],
                          'overflow': [dict(o.to_dict(), trivial=o.trivial, confirmed=o.confirmed) for o in p.arith],
                          'total': {fn: [{'line': n.line if n is not None else None, 'why': w} for n, w in why]
                                    for fn, why in p.total.items()},
                          'partial': p.partial}, ensure_ascii=False, indent=1))
        return 0
    for o in p.obs:
        if o.status != 'refuted':
            continue
        f = os.path.relpath(o.node.file)
        head = f"{f}:{o.node.line}:{o.node.col}: COUNTER {KIND_WORD.get(o.kind, o.kind)}: {o.what} — fails for {o.fn}({o.model})"
        if o.confirmed:
            head += f"\n    confirmed — running it traps: {o.confirmed}"
        elif o.other_trap:
            head += f"\n    not confirmed — different trap: {o.other_trap}"
        elif o.confirmed is False:
            head += "\n    not confirmed — running it does not trap (the input may overflow first, or this prover is wrong)"
        print(head)
        if o.kind == 'give':
            print("    fix: the body breaks its own `give` for this input — fix the body, or add a `need` that rules the input out")
        else:
            print("    fix: if such an input cannot happen, say so with a `need`; otherwise handle it")
    if show_open:
        for o in p.obs:
            if o.status in ('open', 'skipped'):
                print(f"{os.path.relpath(o.node.file)}:{o.node.line}:{o.node.col}: OPEN {KIND_WORD.get(o.kind, o.kind)}: {o.what} (in `{o.fn}`)")
    for fn, s, st in p.loop_info:
        if st != 'ends':
            print(f"{os.path.relpath(s.file)}:{s.line}:{s.col}: LOOP in `{fn}`: not shown to end"
                  + (" (`while true`: ends only by `break`)" if 'while true' in st else
                     " — no measure from the condition shrinks on every pass"))
    for d in res.warns:
        if d.code == 'W-EMPTY-GIVE':
            print(d.text())
    real = [o for o in p.obs if not o.trivial]
    cnt = {k: sum(o.status == k for o in real) for k in ('proved', 'refuted', 'open', 'skipped')}
    print(f"{cnt['proved']} of {len(real)} claims hold for every input; {cnt['refuted']} have a counterexample "
          f"({sum(bool(o.confirmed) for o in real)} confirmed by running), {cnt['open']} are open"
          + (f", {cnt['skipped']} not tried (time limit)" if cnt['skipped'] else '')
          + f". Not counted: {sum(o.trivial for o in p.obs)} trivial ones (a literal divisor, constants).")
    if not show_open and cnt['open']:
        print("`dovod prove FILE --open` lists the open ones (true or not — the prover could not tell).")
    print("What `holds for every input` means: whenever the function returns, the claim is true. Not covered:\n"
          "Float, Map keys (`m[k]`), what a loop did to the contents of a Text or List (only its length),\n"
          "and whether the contract says what you meant. Int overflow is counted apart, below. Run-time checks stay on.")
    if total_line(res):
        print(total_line(res))
    return 0


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ('-h', '--help', 'help'):
        print(USAGE)
        return 0
    cmd, a = a[0], a[1:]
    cache.ON = True
    if cmd == 'simulate':
        from .simulate import main as simulate
        return simulate(a)
    if cmd == 'challenge':
        from .challenge import main as challenge
        return challenge(a)
    if cmd == 'spec':
        if not a:
            print(open(os.path.join(ROOT, 'SPEC.md'), encoding='utf-8').read())
            return 0
        if a[0] == 'modules':
            print(open(os.path.join(ROOT, 'MODULES.md'), encoding='utf-8').read())
            return 0
        if a[0] == 'wasm':
            print(open(os.path.join(ROOT, 'dovod', 'wasm', 'README.md'), encoding='utf-8').read())
            return 0
        mf = find_module(a[0], os.path.join(os.getcwd(), 'x.dv'))
        if mf is None:
            print(f"no module `{a[0]}` (see `dovod modules`)", file=sys.stderr)
            return 1
        res = analyse(mf, run_examples=False)
        if res.diags:
            report(res, False)
            return 1
        m = res.ck.modules[a[0]]
        print(f"# Dovod module `{a[0]}` — use it with `use {a[0]}`\n")
        print(m['doc'] + "\n")
        print("native code: " + (f"{os.path.basename(m['native'])}, targets {', '.join(m['targets'])}"
                                 + (" (other targets: calls trap; pure code still checks)" if len(m['targets']) < len(TARGETS) else '')
                                 if m['native'] else "none — this module is pure Dovod") + "\n")
        cmd_card(res.ck, mf)
        return 0
    if cmd == 'modules':
        seen = set()
        for d in module_dirs(os.path.join(os.getcwd(), 'x.dv')):
            for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
                f = os.path.join(d, n, n + '.dv')
                if os.path.isfile(f) and n not in seen:
                    seen.add(n)
                    doc = leading_comment(open(f, encoding='utf-8').read()).split('\n')[0]
                    print(f"{n.ljust(10)} {doc}")
        print("\n`dovod spec NAME` prints a module's page; `dovod spec modules` — how to write one.")
        return 0
    if cmd == 'context' and len(a) >= 2:
        from .agent import cmd_context
        bud = int(a[a.index('--budget') + 1]) if '--budget' in a else None
        return cmd_context(a[0], a[1], bud, with_callers='--callers' in a)
    if cmd == 'replace' and len(a) >= 2:
        from .agent import cmd_replace
        drops = [a[i + 1] for i, x in enumerate(a) if x == '--drop' and i + 1 < len(a)]
        return cmd_replace(a[0], a[1], base=a[a.index('--base') + 1] if '--base' in a else None,
                           dry='--dry' in a, allow_errors='--allow-errors' in a, drops=drops, as_json='--json' in a,
                           strength='--strength' in a, accept='--accept-change' in a)
    if cmd not in ('check', 'run', 'build', 'trust', 'card', 'weak', 'prove') or not a:
        print(USAGE, file=sys.stderr)
        return 2
    as_json = '--json' in a
    if cmd != 'run':
        a = [x for x in a if x != '--json']
    show_open = '--open' in a
    show_total_ = cmd == 'prove' and '--total' in a
    a = [x for x in a if x not in ('--open', '--total')] if cmd == 'prove' else a
    path = a[0]
    if cmd == 'card':
        res = analyse(path, run_examples=False)
        if res.diags:
            report(res, False)
            return 1
        cmd_card(res.ck, path)
        return 0
    cases = None
    if cmd == 'check' and '--cases' in a:
        if a[-1] == '--cases':
            print('--cases needs a directory', file=sys.stderr)
            return 2
        cases = a[a.index('--cases') + 1]
    res = analyse(path, cases=cases)
    if cmd in ('check', 'trust', 'prove'):
        run_proofs(res, budget=PROVE_BUDGET if cmd == "prove" else None, again=cmd == "prove")
    if cmd == 'prove':
        if not res.ok:
            report(res, False)
            return 1
        return cmd_prove(res, path, show_open, as_json, show_total_)
    if cmd == 'check':
        report(res, as_json)
        return 0 if res.ok else 1
    if cmd == 'weak':
        if not res.ok:
            report(res, False)
            return 1
        cmd_weak(res)
        return 0
    if cmd == 'trust':
        wit = None
        if a[-1] == '--witness':
            print('--witness needs a file', file=sys.stderr)
            return 2
        if res.ok and '--witness' in a:
            wit = apply_witness(res, a[a.index('--witness') + 1])
            res.witness_errors = wit.diags
        strict_fail = '--strict' in a and not getattr(res, 'witness_ok', False)
        if strict_fail:
            if wit and res.ok:
                res.diags.extend(wit.diags)
            res.ok = False
            res.diags.append(Diag('E-WITNESS', path, 1, 1, 'strict trust requires a passing independent witness'))
        if as_json or not res.ok:
            report(res, as_json)
        else:
            cmd_trust(res, path, wit)
        return 0 if res.ok else 1
    if not res.ok:
        report(res, False)
        return 1
    for d in res.warns:
        print(d.text(), file=sys.stderr)
    if cmd == 'build':
        target = a[a.index('--target') + 1] if '--target' in a else 'native'
        if target not in TARGETS:
            raise SystemExit(f"unknown target `{target}`; targets: " + ', '.join(TARGETS))
        out = a[a.index('-o') + 1] if '-o' in a else os.path.splitext(os.path.basename(path))[0]
        if target == 'arduino':
            if 'main' not in res.ck.fns:
                raise SystemExit("no `fn main()` in this program")
            return build_arduino(res, out if '-o' in a else out + '_sketch', a[a.index('--fqbn') + 1] if '--fqbn' in a else None)
        if target == 'wasm':
            ex = [x for x in (a[a.index('--export') + 1] if '--export' in a else '').split(',') if x]
            if not out.endswith('.wasm'):
                out += '.wasm'
            build_wasm(res, os.path.abspath(out), ex)
            print(f"built {out} (exports: {', '.join(ex)}; the page: see `dovod spec wasm`)")
            return 0
        if target not in ['native'] + LINUX and not out.endswith('.exe'):
            out += '.exe'
        ui = a[a.index('--ui') + 1] if '--ui' in a else None
        if ui not in (None, 'window', 'browser'):
            raise SystemExit("--ui window (own window, no browser) or --ui browser")
        build(res, os.path.abspath(out), target=target, ui=ui)
        print(f"built {out}")
        return 0
    tmp = tempfile.mkdtemp(prefix='dovod_')
    try:
        exe = os.path.join(tmp, 'prog')
        build(res, exe)
        return subprocess.run([exe] + a[1:]).returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
