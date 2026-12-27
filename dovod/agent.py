"""Commands for an agent that edits Dovod code:
  dovod context FILE NAME   — everything needed before changing one function, nothing else
  dovod replace FILE NEW    — put definitions from NEW into FILE by name; check first, write only if it passes
The checker already knows every call exactly, so both answers are exact (no guessing who calls what)."""
import hashlib
import json
import os
import sys

from .syntax import parse, lex, DvError
from .check import tystr

CHARS_PER_TOKEN = 3   # rough; Cyrillic comments make it lower than English text


def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def span(lines, it):
    """(first, last) 1-based lines of an item with the comment lines right above it (no blank line between)."""
    first = it.line
    while first > 1 and lines[first - 2].lstrip().startswith('//'):
        first -= 1
    return first, it.end_line


def item_text(it):
    try:
        lines = open(it.file, encoding='utf-8').read().splitlines()
    except OSError:
        return getattr(it, 'sig', it.name)
    a, b = span(lines, it)
    return '\n'.join(lines[a - 1:b])


def words(text, file='?'):
    """Names a piece of code mentions: (types/variants, values/functions)."""
    try:
        toks = lex(text, file)
    except DvError:
        return set(), set()
    return {t.val for t in toks if t.kind == 'ty'}, {t.val for t in toks if t.kind == 'id'}


def contract(it):
    """A function as `dovod card` shows it: signature, effects, contract, two examples."""
    out = [it.sig]
    if it.uses:
        out.append("  uses " + ', '.join(u for u, _ in it.uses))
    out += ["  need " + e.src for e in it.needs] + ["  give " + e.src for e in it.gives]
    short = [e for e in it.exs if len(e.src) <= 160][:2]
    out += ["  ex " + e.src for e in short]
    if len(it.exs) > len(short):
        out.append(f"  // +{len(it.exs) - len(short)} more example(s)" + (" (long ones left out)" if len(short) < 2 else ''))
    if it.assume:
        out.append(f"  assume \"{it.assume[0]}\"")
    return out


def type_def(it):
    if it.k == 'Record':
        return f"record {it.name} {{ " + ', '.join(f"{n}: {tystr(t)}" for n, t, _ in it.fields) + " }"
    vs = [v + (f"({', '.join(f'{n}: {tystr(t)}' for n, t, _ in fs)})" if fs else '') for v, fs, _ in it.variants]
    return f"enum {it.name} {{ " + ', '.join(vs) + " }"


def status_line(r):
    s = r['status']
    if r['examples']:
        s += f", examples {r['passed']}/{r['examples']}"
    if r['blocks']:
        s += f", blocks run {r['hit']}/{r['blocks']}"
    if r['mutants']:
        s += f", strength {r['killed']}/{r['mutants']}"
    if r['unreached']:
        s += "; never ran: " + ', '.join(f"line {l} ({k})" for l, k in r['unreached'])
    if r['rests_on']:
        s += "; rests on assumed: " + ', '.join(r['rests_on'])
    if r['example_only']:
        s += "; examples only: " + ', '.join(r['example_only'])
    return s


def where(it):
    return f"{it.file}:{it.line}"


# ------------------------------------------------------------------------------------------ context --

def cmd_context(path, name, budget=None, with_callers=False):
    from .cli import analyse, report

    res = analyse(path, probe=Every())
    ck = res.ck
    if ck is None or name not in ck.fns:
        if ck is None:
            report(res, False)
            return 1
        near = ck.nearest(name, list(ck.fns))
        print(f"no function `{name}` in {path}" + (f" (did you mean `{near}`?)" if near else ''), file=sys.stderr)
        return 1
    rep = {r['name']: r for r in res.fns}
    f = ck.fns[name]
    it = f.node
    src = open(path, encoding='utf-8').read()

    # reverse call graph: who calls whom
    callers = {}
    for g in ck.fns.values():
        for c in g.calls:
            callers.setdefault(c, set()).add(g.name)
    depth, frontier = {}, [name]
    d = 0
    while frontier:
        d += 1
        nxt = []
        for x in frontier:
            for c in sorted(callers.get(x, ())):
                if c not in depth and c != name:
                    depth[c] = d
                    nxt.append(c)
        frontier = nxt

    sections = []   # (title, lines, must)
    head = [f"// context of `{name}` in {path} — what you need to change it, bodies of other functions left out",
            f"// file sha256 {sha(src)[:16]}  (`dovod replace {path} NEW.dv --base {sha(src)[:16]}` refuses if the file changed)"]
    if res.diags:
        head.append(f"// NOTE: the file does not pass `dovod check` now ({len(res.diags)} error(s)); first: {res.diags[0].text().splitlines()[0]}")
    sections.append(('', head, True))
    r = rep.get(name)
    st = status_line(r) if r else "status unknown: the file does not check"
    sections.append((f"`{name}` itself — {where(it)}–{it.end_line}: {st}", item_text(it).splitlines(), True))

    # what it calls
    own_calls = sorted(c for c in f.calls if c != name)
    cl = []
    for c in own_calls:
        g = ck.fns[c].node
        mod = f"module {g.module}" if g.module and not ck.modules[g.module]['root'] else where(g)
        st = 'native code, not checked' if g.extern else rep.get(c, {}).get('status', '?')
        cl += contract(g)
        cl[-len(contract(g))] += f"   // {mod}, {st}"
    if name in f.calls:
        cl.append(f"// `{name}` also calls itself")
    if cl:
        sections.append((f"what `{name}` calls ({len(own_calls)}) — contracts only", cl, False))

    # types and constants it touches (types: also those their fields need, transitively)
    tys, ids = words(item_text(it), path)
    want = set()
    for t in tys:
        if t in ck.variants:
            want.add(ck.variants[t][0])
        elif t in ck.type_nodes:
            want.add(t)
    todo = list(want)
    while todo:
        t = todo.pop()
        node = ck.type_nodes[t]
        fields = node.fields if node.k == 'Record' else [x for _, fs, _ in node.variants for x in fs]
        for _, ft, _ in fields:
            for w in words(tystr(ft))[0]:
                if w in ck.type_nodes and w not in want:
                    want.add(w)
                    todo.append(w)
    tl = [type_def(ck.type_nodes[t]) + f"   // {where(ck.type_nodes[t])}" for t in sorted(want)]
    consts = [x for x in ck.items if x.k == 'Const' and x.name in ids]
    tl += [item_text(x).splitlines()[-1] if x.line == x.end_line else item_text(x) for x in consts]
    if tl:
        sections.append(("types and constants it uses", tl, False))

    # who calls it: the exact lines
    direct = sorted(c for c, dd in depth.items() if dd == 1)
    sl = []
    for c in direct:
        g = ck.fns[c].node
        try:
            glines = open(g.file, encoding='utf-8').read().splitlines()
        except OSError:
            continue
        for ln in range(g.line, g.end_line + 1):
            code = glines[ln - 1].split('//')[0]
            if name in {t.val for t in safe_lex(code) if t.kind == 'id'}:
                sl.append(f"{g.file}:{ln} in `{c}`: {glines[ln - 1].strip()}")
    if sl:
        sections.append((f"who calls `{name}` ({len(direct)} function(s)) — call sites", sl, False))
    elif name != 'main':
        sections.append(("who calls it", [f"nobody calls `{name}`" + (" (only its examples run it)" if it.exs else '')], False))
    if with_callers:   # a change of signature/name must rewrite them: give their whole code now, not on a second request
        for c in direct:
            g = ck.fns[c].node
            st = rep.get(c)
            sections.append((f"caller `{c}` in full — {where(g)}–{g.end_line}" + (f": {status_line(st)}" if st else ''),
                             item_text(g).splitlines(), False))

    # what a change touches
    il = []
    if depth:
        far = sorted((dd, c) for c, dd in depth.items() if dd > 1)
        if far:
            il.append("through other functions: " + ', '.join(f"{c} (depth {dd})" for dd, c in far))
        ex_own = len(it.exs)
        ex_up = [(c, len(ck.fns[c].node.exs)) for c in sorted(depth) if ck.fns[c].node.exs]
        il.append(f"examples that run `{name}` after a change: its own {ex_own}"
                  + (", plus the examples of " + ', '.join(f"{c} ({n})" for c, n in ex_up) + " (they may reach it)" if ex_up else ''))
        uncovered = [c for c in sorted(depth) if not ck.fns[c].node.exs and rep.get(c, {}).get('status') != 'shell']
        if uncovered:
            il.append("callers with no examples of their own: " + ', '.join(uncovered))
        shells = [c for c in sorted(depth) if rep.get(c, {}).get('status') == 'shell']
        if shells:
            il.append("reaches the real program through: " + ', '.join(shells) + " (no example runs these)")
    gv = [e.src for e in it.gives]
    if gv and direct:
        il.append(f"callers may rely on its `give` ({'; '.join(gv)}): keep it or `dovod check` will say who breaks")
    if it.uses:
        il.append(f"effects: {', '.join(u for u, _ in it.uses)} — every caller must list them too")
    if il:
        sections.append(("what a change to it touches", il, False))

    # print within the budget: required sections always, then the others in order while they fit
    out, used, cut = [], 0, []
    limit = budget * CHARS_PER_TOKEN if budget else None
    for title, lines, must in sections:
        block = ([f"\n// --- {title}"] if title else []) + lines
        size = sum(len(x) + 1 for x in block)
        if limit is None or must or used + size <= limit:
            out += block
            used += size
        else:
            room = (limit - used) if limit else 0
            part = []
            for x in block:
                if room - len(x) - 1 < 0:
                    break
                part.append(x)
                room -= len(x) + 1
            if len(part) > 1:
                out += part
                used += sum(len(x) + 1 for x in part)
            cut.append(f"{title} ({len(block) - max(len(part) - 1, 0) - 1} of {len(block) - 1} line(s) left out)")
    print('\n'.join(out))
    if cut:
        print(f"\n// budget {budget} tokens: left out — " + '; '.join(cut))
    return 0


def safe_lex(code):
    try:
        return lex(code, '?')
    except DvError:
        return []


# ------------------------------------------------------------------------------------------ replace --

def splice(old_src, path, new_src, drops=()):
    """Put every item of new_src into old_src by name. Returns (text, plan lines) or raises SystemExit."""
    try:
        old_items = parse(old_src, path)
    except DvError as ex:
        raise SystemExit(f"{path} does not parse, so its items cannot be found by name:\n"
                         + ex.diags[0].text() + "\nfix that line with a plain edit first")
    try:
        new_items = parse(new_src, 'NEW')
    except DvError as ex:
        raise SystemExit("the new code does not parse:\n" + '\n'.join(d.text() for d in ex.diags))
    if not new_items and not drops:
        raise SystemExit("the new code has no definitions (fn, record, enum, const, use)")
    old_lines, new_lines = old_src.splitlines(), new_src.splitlines()
    space = lambda it: 'type' if it.k in ('Record', 'Enum') else 'value'
    named = {}
    for it in old_items:
        if it.k in ('Fn', 'Record', 'Enum', 'Const'):
            named[(space(it), it.name)] = it
    seen, edits, plan, adds, uses = set(), [], [], [], []
    for it in new_items:
        if it.k == 'Use':
            if not any(o.k == 'Use' and o.module == it.module and o.path == it.path for o in old_items):
                uses.append(new_lines[it.line - 1].strip())
                plan.append(f"use {it.module or repr(it.path)}: added")
            continue
        if it.k not in ('Fn', 'Record', 'Enum', 'Const'):
            raise SystemExit(f"NEW:{it.line}: only fn, record, enum, const and use can be put into a file")
        key = (space(it), it.name)
        if key in seen:
            raise SystemExit(f"NEW:{it.line}: `{it.name}` is defined twice in the new code")
        seen.add(key)
        na, nb = span(new_lines, it)
        text = new_lines[na - 1:nb]
        old = named.get(key)
        kind = {'Fn': 'fn', 'Record': 'record', 'Enum': 'enum', 'Const': 'const'}[it.k]
        if old is not None:
            oa, ob = span(old_lines, old)
            if na == it.line:      # no comment of its own: keep the old comment above it
                oa = old.line
            edits.append((oa, ob, text))
            plan.append(f"{kind} {it.name}: replaced (was lines {oa}–{ob})")
        else:
            adds.append(text)
            plan.append(f"{kind} {it.name}: added")
    for d in drops:
        old = named.get(('value', d)) or named.get(('type', d))
        if old is None:
            raise SystemExit(f"--drop {d}: no `{d}` in {path}")
        if (space(old), d) in seen:
            raise SystemExit(f"--drop {d}: the new code also defines `{d}`")
        oa, ob = span(old_lines, old)
        if ob < len(old_lines) and not old_lines[ob].strip() and (oa < 2 or not old_lines[oa - 2].strip()):
            ob += 1   # take one blank line with it
        edits.append((oa, ob, None))
        plan.append(f"{d}: removed (was lines {oa}–{ob})")
    edits.sort(key=lambda e: e[0])
    for (a1, b1, _), (a2, _, _) in zip(edits, edits[1:]):
        if a2 <= b1:
            raise SystemExit("two of the changes overlap in the file (lines {}–{} and {})".format(a1, b1, a2))
    # added items go right after the last replaced one (or at the end); `use` lines after the last `use`
    after = max((e[1] for e in edits if e[2] is not None), default=len(old_lines))
    lines = list(old_lines)
    for a, b, text in sorted(edits, key=lambda e: -e[0]):
        if a <= after <= b:
            after = a - 1 + (len(text) if text else 0)
        elif a < after:
            after += (len(text) if text else 0) - (b - a + 1)
        lines[a - 1:b] = text or []
    if adds:
        block = []
        for t in adds:
            block += [''] + t
        lines[after:after] = block
    if uses:
        olds = [o for o in old_items if o.k == 'Use']
        if olds:
            at = max(o.line for o in olds)
            lines[at:at] = uses
        else:   # no `use` yet: put them above the first item (and its comment), after the file's head comment
            first = min((o for o in old_items), key=lambda o: o.line, default=None)
            at = span(old_lines, first)[0] - 1 if first else len(lines)
            lines[at:at] = uses + ['']
    out = '\n'.join(lines)
    return out + ('\n' if old_src.endswith('\n') or not old_src else ''), plan


def summary(res):
    if res.ck is None or (res.diags and not res.fns):
        return f"FAILED: {len(res.diags)} error(s) (does not type-check; examples not run)"
    own = [f for f in res.fns if not f['module']]
    if res.diags:
        return f"FAILED: {len(res.diags)} error(s)"
    mt, kl = sum(f['mutants'] for f in own), sum(f['killed'] for f in own)
    return (f"OK: {len(own)} function(s), {sum(f['passed'] for f in own)} example(s) passed"
            + (f", strength {kl}/{mt}" if mt else ''))


def callers_of(ck):
    """name -> set of the program's own functions that call it (itself not counted); None if nothing was checked"""
    if ck is None:
        return None
    own = {n for n, f in ck.fns.items() if not (f.node.module and not ck.modules[f.node.module]['root'])}
    out = {n: set() for n in own}
    for n in own:
        for c in ck.fns[n].calls:
            if c in out and c != n:
                out[c].add(n)
    return out


def unused_hints(before, after, plan):
    """Leftovers of a rename and helpers nobody uses: called before, called by nothing now; or added and not called."""
    b, a = callers_of(before.ck), callers_of(after.ck)
    if a is None:
        return []
    added = {p.split(':')[0].split()[-1] for p in plan if p.endswith(': added') and p.startswith('fn ')}
    out = []
    for n in sorted(a):
        if n == 'main' or a[n]:
            continue
        if b is not None and b.get(n):
            out.append(f"`{n}` was called by {', '.join(sorted(b[n]))}; now nothing calls it (only its own examples run it)"
                       f" — if it was renamed or replaced, remove it: `--drop {n}`")
        elif n in added:
            out.append(f"`{n}` is new and nothing calls it — is a call missing?")
    return out


def owner_of(items, d):
    for it in items:
        if it.k == 'Fn' and it.file == d.file and it.line <= d.line <= it.end_line:
            return it.name
    return None


class Every:
    """probe that runs every example and skips the slow strength phase (mutants)"""
    def __contains__(self, x):
        return True


def evidence_clauses(f):
    n = f.node
    return {'ex': [e.src for e in n.exs], 'give': [e.src for e in n.gives],
            'need': [e.src for e in n.needs], 'uses': sorted(f.uses),
            'assume': [n.assume[0]] if n.assume else []}


def compare_evidence(path, old_src, before, after, touched):
    """The candidate is still installed in cli.OVERRIDE. Replay displaced tests
    against that candidate, using fresh syntax trees, never old type annotations."""
    from . import cli
    changes, risks, replay, skipped = [], [], {}, []
    if not before.fns or not after.fns:
        return {'changes': [], 'risks': [], 'replayed': 0, 'skipped': ['missing syntax tree']}
    for name in sorted(touched & before.ck.fns.keys() & after.ck.fns.keys()):
        old, new = before.ck.fns[name], after.ck.fns[name]
        was, now = evidence_clauses(old), evidence_clauses(new)
        for key in was:
            removed = sorted(set(was[key]) - set(now[key]))
            added = sorted(set(now[key]) - set(was[key]))
            for sign, values in [('-', removed), ('+', added)]:
                changes.extend(f'{name}: {sign}{key} {v}' for v in values)
            if (key in ('ex', 'give') and removed) or (key in ('need', 'uses', 'assume') and added):
                risks.append(f'{name}: changed {key}')
        if was['ex'] and (old.ret != new.ret or [t for _, t in old.params] != [t for _, t in new.params] or sorted(new.uses) != sorted(old.uses)):
            skipped.append(name + ': incompatible signature')
        elif set(was['ex']) - set(now['ex']):
            replay[name] = set(was['ex']) - set(now['ex'])
    count = 0
    if replay and not (before.ok and after.ok):
        skipped.append('baseline or candidate failed check')
    elif replay:
        extra = {n.name: [e for e in n.exs if e.src in replay[n.name]]
                 for n in parse(old_src, path) if n.k == 'Fn' and n.name in replay}
        trial = cli.analyse(path, probe=set(extra), extra=extra)
        count = sum(1 for fn, ex, _ in getattr(trial, 'outcomes', {}).values()
                    if fn in replay and ex.src in replay[fn])
        risks.extend('old example: ' + d.msg for d in trial.diags)
    return dict(changes=changes, risks=risks, replayed=count, skipped=skipped)


def cmd_replace(path, new_path, base=None, dry=False, allow_errors=False, drops=(), as_json=False, strength=False, accept=False):
    from . import cli
    old_src = open(path, encoding='utf-8').read()
    cur = sha(old_src)
    if base and not cur.startswith(base.lower()):
        msg = f"{path} changed since you read it (sha256 now {cur[:16]}, you gave {base}); nothing written — read it again"
        if as_json:
            print(json.dumps({'written': False, 'error': msg, 'sha': cur[:16]}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 3
    new_src = sys.stdin.read() if new_path == '-' else open(new_path, encoding='utf-8').read()
    try:
        text, plan = splice(old_src, path, new_src, drops)
    except SystemExit as ex:
        if as_json:
            print(json.dumps({'written': False, 'error': str(ex)}, ensure_ascii=False))
            return 2
        raise
    before = cli.analyse(path, probe=Every())
    real = os.path.realpath(path)
    cli.OVERRIDE[real] = text
    touched = {p.split(':')[0].split()[-1] for p in plan}
    try:
        after = cli.analyse(path, probe=None if strength else Every())
        if after.ck is not None:
            near = set(touched)                     # the changed functions and their direct callers (`need` at calls)
            for g in after.ck.fns.values():
                if g.calls & touched:
                    near.add(g.name)
            cli.run_proofs(after, only=near)
        evidence = compare_evidence(path, old_src, before, after, touched)
        new_items = after.ck.items if after.ck else []
    finally:
        cli.OVERRIDE.pop(real, None)

    # what changed, function by function
    b = {f['name']: f for f in before.fns if not f['module']}
    a = {f['name']: f for f in after.fns if not f['module']}
    changes = []
    for n in a:
        fa, fb = a[n], b.get(n)
        if fb is None:
            changes.append(f"{n}: new — {status_line(fa)}")
            continue
        keys = ('status', 'passed', 'examples', 'hit', 'blocks', 'rests_on', 'example_only')
        if n in touched or any(fa[k] != fb[k] for k in keys):
            if all(fa[k] == fb[k] for k in keys):
                changes.append(f"{n}: same check counts — {status_line(fa)}")
            else:
                changes.append(f"{n}: {status_line(fb)}\n    -> {status_line(fa)}")
        pd = fa.get('proof')
        if pd and n in touched:
            changes.append(f"{n}: proof {pd['proved']}/{pd['claims']} claims hold for every input"
                           + (f", {pd['counter']} with a counterexample" if pd['counter'] else '')
                           + (f", {pd['open']} open" if pd['open'] else ''))
    for n in b:
        if n not in a and after.fns:
            changes.append(f"{n}: gone")
    if before.ck and after.ck:
        mb, ma = cli.manifest(before.ck), cli.manifest(after.ck)
        if mb != ma:
            add, rem = [u for u in ma if u not in mb], [u for u in mb if u not in ma]
            changes.append("effects of the program: " + ', '.join(
                [f"+{u} ({after.ck.effect_doc.get(u, '')})" for u in add] + [f"-{u}" for u in rem]))
    changes.extend(evidence['changes'])
    changes.extend('replay skipped: ' + item for item in evidence['skipped'])
    if evidence['replayed']:
        changes.append(f"replayed {evidence['replayed']} displaced example(s)")
    changes.extend(evidence['risks'])
    blocked = bool(evidence['risks']) and not accept
    if blocked:
        changes.append('review the difference and use --accept-change for an intentional change')
    ok = after.ok and not blocked
    write = not dry and not blocked and (ok or allow_errors)
    new_sha = sha(text)
    if write:
        tmp = path + '.dovod-tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(text)
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        except OSError:
            pass
        os.replace(tmp, path)
    old_w = {(x.code, x.msg) for x in before.warns}
    new_warns = [d for d in after.warns if (d.code, d.msg) not in old_w]
    groups = {}
    for d in after.diags:
        groups.setdefault(owner_of(new_items, d), []).append(d)
    hints = unused_hints(before, after, plan)

    if as_json:
        print(json.dumps({'written': write, 'dry': dry, 'ok': ok, 'sha': (new_sha if write else cur)[:16],
                          'evidence': evidence, 'plan': plan, 'before': summary(before), 'after': summary(after),
                          'errors': [dict(d.to_dict(), function=owner_of(new_items, d)) for d in after.diags],
                          'new_warnings': [d.to_dict() for d in new_warns], 'changes': changes, 'hints': hints},
                         ensure_ascii=False, indent=1))
        return 0 if ok else 1
    print(f"replace {path}:")
    for p in plan:
        print("  " + p)
    print(f"check before: {summary(before)}")
    print(f"check after:  {summary(after)}")
    if after.diags:
        print("errors (line numbers are in the file as it would be after the change):")
        for fn, ds in sorted(groups.items(), key=lambda kv: (kv[0] is None, kv[0] or '')):
            print((f"  in `{fn}`:" if fn in touched else f"  in `{fn}` (you did not change it — it uses what you changed):")
                  if fn else "  outside functions:")
            for d in ds:
                print("    " + d.text().replace('\n', '\n    '))
    if new_warns:
        print("new warnings:")
        for d in new_warns:
            print("  " + d.text().replace('\n', '\n  '))
    if changes:
        print("changes:")
        for c in changes:
            print("  " + c)
    if hints:
        print("hints:")
        for h in hints:
            print("  " + h)
    if dry:
        print("dry run: nothing written")
    elif blocked:
        print("NOT written: previous evidence changed")
    elif write:
        print(f"written; file sha256 now {new_sha[:16]}" + ("" if ok else "  (WITH ERRORS: --allow-errors)"))
    else:
        print("NOT written: the file would not pass `dovod check` (fix the errors above, or pass --allow-errors)")
    return 0 if ok else 1
