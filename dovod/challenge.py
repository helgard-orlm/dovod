"""Small deterministic boundary searches over pure Dovod functions."""
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path

from . import cli
from .syntax import lex, text_literal


class Trials(cli.ProofProbe):
    bounded = True


def samples(t, numbers, ck, depth=0):
    if depth > 4:
        return []
    if t == 'Int':
        return list(dict.fromkeys(['0', '1', '-1', '2', '-2', '9223372036854775807',
                                   '(-9223372036854775807 - 1)'] + numbers))
    if t == 'Bool':
        return ['false', 'true']
    if t == 'Float':
        return ['0.0', '1.0', '-1.0', '0.5', '1e308']
    if t == 'Text':
        return ['""', '"a"', '"aa"', '" "', '"я"', '"\\0"', '"ab"']

    def sub(field):
        return samples(field, numbers, ck, depth + 1)

    if isinstance(t, tuple):
        xs = sub(t[-1])[:3]
        if t[0] == 'List':
            return ['[]'] + [f'[{x}]' for x in xs] + [f'[{x}, {x}]' for x in xs]
        if t[0] == 'Map':
            return ['{}'] + ['{' + k + ': ' + x + '}' for k, x in zip(sub(t[1]), xs)]
        return ['none'] + [f'some({x})' for x in xs]
    variants = [(t, ck.records[t])] if t in ck.records else ck.enums.get(t, [])
    result = []
    for name, fields in variants:
        # An empty collection inside a record may violate every entry need.
        # Vary its fields too, with a tighter cap below the top level.
        values = [sub(ft)[:3] for _, ft in fields]
        if all(values):
            for row in itertools.islice(candidates(values), 5 if depth == 0 else 2):
                args = ', '.join(f'{key}: {v}' for (key, _), v in zip(fields, row))
                literal = f'{name}({args})' if fields or t in ck.records else name
                if literal not in result:
                    result.append(literal)
    return result


def candidates(pools):
    # Equal arguments and one changed argument precede Cartesian combinations.
    base = [p[0] for p in pools]
    yield tuple(base)
    for i in range(1, max(map(len, pools), default=0)):
        yield tuple(p[i % len(p)] for p in pools)
        for j, p in enumerate(pools):
            if i < len(p):
                yield tuple(base[:j] + [p[i]] + base[j+1:])
    yield from itertools.product(*pools)


def boundaries(f, ck):
    """Prefer simultaneous entry bounds. These are sample hints, never proof facts."""
    hints = {name: [] for name, _ in f.params}
    todo = list(reversed(f.node.needs))
    while todo:
        e = todo.pop()
        if e.k != 'Bin':
            continue
        if e.op in ('and', 'or'):
            todo.extend((e.r, e.l))
            continue
        if e.op not in ('==', '!=', '<', '>', '<=', '>='):
            continue
        for lhs, rhs, sign in ((e.l, e.r, 1), (e.r, e.l, -1)):
            length = lhs.k == 'Call' and lhs.name == 'len'
            arg = lhs.args[0] if length else lhs
            if arg.k != 'Name' or arg.name not in hints:
                continue
            out = hints[arg.name]
            if rhs.k == 'Str' and arg.ty == 'Text' and not length and len(rhs.v) <= 256:
                out.append(text_literal(rhs.v))
                continue
            if rhs.k == 'Int':
                n = rhs.v
            elif rhs.k == 'Un' and rhs.op == '-' and rhs.e.k == 'Int':
                n = -rhs.e.v
            else:
                continue
            step = sign * (-1 if e.op.startswith('<') else 1)
            for v in ((n + step, n, n - step) if e.op in ('<', '>', '!=') else (n, n + step, n - step)):
                if not length and arg.ty == 'Int' and -2**63 <= v < 2**63:
                    out.append(str(v) if v != -2**63 else '(-9223372036854775807 - 1)')
                elif length and 0 <= v <= 32:
                    if arg.ty == 'Text':
                        out.append('"' + 'a' * v + '"')
                    elif isinstance(arg.ty, tuple) and arg.ty[0] == 'List':
                        el = samples(arg.ty[1], [], ck)
                        if el and len(el[0]) * v <= 512:
                            out.append('[' + ', '.join([el[0]] * v) + ']')
    return hints


def distinct_cases(pools, limit):
    seen = set()
    for args in candidates(pools):
        if args not in seen:
            seen.add(args)
            yield args
            if len(seen) == limit:
                return


def distribute(groups, budget):
    """One case per function per round. Report any work cut off by the global cap."""
    pending = list(groups)
    while pending:
        more = []
        for f, stream in pending:
            args = next(stream, None)
            if args is None:
                continue
            if budget:
                yield f, args
                budget -= 1
                more.append((f, stream))
            else:
                yield f, None
        pending = more


def case(name, call, void):
    stmt = call if void else 'let _result = ' + call
    return f'fn {name}() -> Bool\n  ex {name}()\n{{\n  {stmt}\n  return true\n}}\n'


def main(argv):
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            if '--json' in argv:
                print(json.dumps({'ok': False, 'error': message}, ensure_ascii=False))
                self.exit(2)
            super().error(message)

    ap = Parser(prog='dovod challenge')
    ap.add_argument('file', type=Path)
    ap.add_argument('function', nargs='?')
    ap.add_argument('--total', action='store_true', help='run boundary cases only for functions marked total')
    ap.add_argument('--limit', type=int, default=64)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--save', type=Path)
    a = ap.parse_args(argv)
    if not 1 <= a.limit <= 512:
        ap.error('--limit must be 1..512')
    path = str(a.file.resolve())
    r = cli.analyse(path, run_examples=False)
    if not r.ok:
        cli.report(r, a.json)
        return 2
    selected = None
    if a.total:
        cli.run_proofs(r, budget=cli.PROVE_BUDGET)
        if r.proof is None:
            ap.error('--total requires Z3 and enabled proofs (check DOVOD_PROOFS)')
        if r.proof.partial or r.proof.rest_partial:
            ap.error('proof search incomplete, cannot select all total functions')
        selected = {name for name, why in r.proof.total.items() if not why}
    src = a.file.read_text(encoding='utf-8')
    lines = src.splitlines()
    trials, skipped, groups, truncated = {}, [], [], []
    for f in r.ck.fns.values():
        n = f.node
        if n.file != path or f.uses or n.extern or f.name == 'main' or (a.function and f.name != a.function):
            continue
        if selected is not None and f.name not in selected:
            continue
        if n.module:
            skipped.append(f.name)
            continue
        numbers = []
        for tok in lex('\n'.join(lines[n.line-1:n.end_line]), path):
            if tok.kind == 'int':
                numbers.extend(str(i) for v in (tok.val, -tok.val)
                               for i in (v, v-1, v+1) if abs(i) < 2**63)
        hints = boundaries(f, r.ck)
        pools = [list(dict.fromkeys(hints[key] + samples(t, numbers, r.ck))) for key, t in f.params]
        if not all(pools):
            skipped.append(f.name)
            continue
        groups.append((f, distinct_cases(pools, a.limit)))
    for f, args in distribute(groups, 1024):
        if args is None:
            truncated.append(f.name)
            continue
        call = f"{f.name}({', '.join(args)})"
        name = 'dvcase' + hashlib.sha256(call.encode()).hexdigest()[:16]
        trials[name] = (f.name, call, case(name, call, f.ret == 'Void'))
    if not trials:
        if a.total:
            ap.error('no eligible function marked total for this selection')
        ap.error('no eligible pure function in this program')
    cli.OVERRIDE[path] = src + '\n' + '\n'.join(row[2] for row in trials.values())
    try:
        run = cli.analyse(path, probe=Trials(trials))
    finally:
        cli.OVERRIDE.pop(path, None)
    if not hasattr(run, 'outcomes') or len(run.outcomes) != len(trials):
        cli.report(run, a.json)
        return 2
    failures, rejected, limited, passed = {}, 0, 0, 0
    coverage = {f.name: 0 for f, _ in groups}
    for i, (name, _, ok) in run.outcomes.items():
        fn, call, body = trials[name]
        if ok:
            coverage[fn] += 1
            passed += 1
            continue
        msg = run.traps.get(i, '')
        if msg.startswith('need failed:') and run.sites.get(name, '').startswith(name + ':'):
            rejected += 1
            continue
        if msg.endswith('(at budget)') or msg.endswith('(at mutant)'):
            limited += 1
            continue
        coverage[fn] += 1
        # Keep the first small reproducer for each failing site.
        key = (fn, msg.rpartition(' (at ')[2])
        if key in failures:
            continue
        item = failures[key] = dict(function=fn, call=call, trap=msg, example=body)
        if a.save:
            a.save.mkdir(parents=True, exist_ok=True)
            relative = os.path.relpath(path, a.save)
            data = 'use ' + json.dumps(relative, ensure_ascii=False) + '\n\n' + body
            dest = a.save / (name + '.dv')
            try:
                with dest.open('x', encoding='utf-8') as fp:
                    fp.write(data)
            except FileExistsError:
                if dest.is_symlink() or dest.read_text(encoding='utf-8') != data:
                    ap.error(f'refusing to overwrite {dest}')
            item['saved'] = str(dest)
    skipped.extend(sorted(fn for fn, count in coverage.items() if not count))
    tested = len(trials) - rejected - limited
    result = dict(tested=tested, passed=passed, rejected=rejected, limited=limited,
                  skipped=skipped, failures=list(failures.values()), tested_by_function=coverage,
                  truncated=truncated)
    if a.total:
        result['total_functions'] = sorted({fn for fn, _, _ in trials.values()})
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        if a.total:
            print('checking total functions:', ', '.join(result['total_functions']))
        print(f'{tested} tested, {passed} passed, {rejected} outside need, {limited} over budget')
        if skipped:
            print('skipped:', ', '.join(skipped))
        if truncated:
            print('global limit reached:', ', '.join(truncated))
        for item in failures.values():
            print(item['call'], '—', item['trap'])
            print(item.get('saved', item['example']))
    return 1 if failures else (2 if limited or not tested or skipped or truncated else 0)
