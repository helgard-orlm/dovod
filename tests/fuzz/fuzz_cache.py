#!/usr/bin/env python3
"""Does a remembered verdict ever differ from a fresh one? Edits programs at random, one small change after
another, and after each edit proves twice: with the store filled by the earlier versions, and with none.

    python3 tests/fuzz/fuzz_cache.py [--seed N] [--edits N] [--break fns|body|consts|records|enums,variants] [FILE.dv ...]

--break: the store does not notice changes of that kind. This check must then find a difference."""
import argparse
import os
import random
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from dovod import cache, cli  # noqa: E402

FILES = ['tests/fuzz/deps.dv', 'tests/prove/total.dv', 'tests/prove/proofs.dv']
SWAPS = [('<=', '<'), ('>=', '>'), ('<', '<='), ('>', '>='), ('==', '!='), ('+', '-'), ('-', '+')]


def edit(src, rnd):
    """One change of one line outside comments: a number, an operator, a contract gone, an empty line more."""
    lines = src.split('\n')
    head = next((i for i, x in enumerate(lines) if x.startswith('fn ')), len(lines))     # constants and types
    where = head if head and rnd.random() < 0.4 else len(lines)
    for _ in range(200):
        i = rnd.randrange(where)
        ln, kind = lines[i], rnd.randrange(7)
        if ln.strip().startswith('//') or ln.strip().startswith('ex '):
            continue
        if kind == 0:
            nums = list(re.finditer(r'(?<![\w.])\d+(?![\w.])', ln))
            if nums:
                m = rnd.choice(nums)
                lines[i] = ln[:m.start()] + str(max(0, int(m[0]) + rnd.choice((-1, 1, 7)))) + ln[m.end():]
                break
        elif kind == 1:
            a, b = rnd.choice(SWAPS)
            at = [m.start() for m in re.finditer(r' ' + re.escape(a) + r' ', ln)]
            if at:
                j = rnd.choice(at) + 1
                lines[i] = ln[:j] + b + ln[j + len(a):]
                break
        elif kind == 2 and re.match(r'\s+(need|give) ', ln):
            lines[i] = '  // ' + ln.strip()
            break
        elif kind == 3 and ln.startswith('fn '):
            lines.insert(i, '// moved')
            break
        elif kind == 4 and i + 1 < len(lines) and re.match(r'  [A-Z]\w*(\(|$)', ln) and re.match(r'  [A-Z]\w*(\(|$)', lines[i + 1]):
            lines[i], lines[i + 1] = lines[i + 1], ln       # two variants of an enum change places
            break
        elif kind == 5 and re.match(r'  [a-z]\w*: Int$', ln):
            lines.insert(i, f'  extra{rnd.randrange(10 ** 6)}: Text')     # a record gets a field
            break
        elif kind == 6 and re.match(r'  [A-Z]\w*\(.*\)$', ln):
            lines[i] = ln[:-1] + f', extra{rnd.randrange(10 ** 6)}: Int)'  # a variant gets a field
            break
    return '\n'.join(lines)


def readable(ck, o):
    """Which numbers a counterexample has is the solver's whim. That it is a value of today's types is not."""
    for name, fields in re.findall(r'\b([A-Z]\w*)\(([^()]*)\)', ' '.join(o.args or ())):
        want = ck.records.get(name) or (ck.variants[name][2] if name in ck.variants else ())
        if re.findall(r'(\w+): ', fields) != [n for n, _ in want]:
            return f"{name}({fields}) has other fields now"
    return True


def verdicts(res, path, cached):
    cache.ON = cached
    cli.run_proofs(res, budget=60)
    p = res.proof
    out = {(o.fn, o.kind, o.node.line, o.node.col, o.what, o.contract): (o.status, o.clause and o.clause.line, readable(res.ck, o))
           for o in p.obs + p.arith + p.inner}
    out.update({(fn, 'loop', n.line, n.col): st for fn, n, st in p.loop_info})
    out.update({(fn, 'empty give', g.line, g.col): True for fn, g in p.empty_gives})
    out.update({(fn, 'total'): [(n and n.line, w.split(' — for ')[0]) for n, w in why] for fn, why in p.total.items()})
    return out, getattr(p, 'cached', 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--edits', type=int, default=25)
    ap.add_argument('--break', dest='broken')
    ap.add_argument('files', nargs='*')
    a = ap.parse_args()
    if a.broken:
        real = cache.content
        cache.content = lambda ck, kind, name, inl, memo: 'same' if kind in a.broken.split(',') else real(ck, kind, name, inl, memo)
    rnd = random.Random(a.seed)
    lies = tried = used = 0
    with tempfile.TemporaryDirectory(prefix='dovod_fuzz_cache_') as tmp:
        os.environ['DOVOD_CACHE'] = tmp
        for f in a.files or FILES:
            f = os.path.join(ROOT, f)
            first = src = open(f, encoding='utf-8').read()
            path = os.path.join(os.path.dirname(os.path.realpath(f)), '.dovod_fuzz_cache.dv')      # never written
            for n in range(a.edits):
                cli.OVERRIDE[path] = src
                res = cli.analyse(path, run_examples=False)
                if res.ok:
                    tried += 1
                    kept, hits = verdicts(res, path, True)
                    used += hits
                    fresh, _ = verdicts(res, path, False)
                    if kept != fresh:            # the solver works against a clock: a difference must repeat
                        again, _ = verdicts(res, path, False)
                        diff = [k for k in kept.keys() | fresh.keys()
                                if kept.get(k) != fresh.get(k) and kept.get(k) != again.get(k)]
                        if diff:
                            lies += 1
                            print(f"DIFFERS {os.path.basename(f)} seed {a.seed} edit {n}: {diff[0]}: "
                                  f"remembered {kept.get(diff[0])}, fresh {fresh.get(diff[0])}")
                    good = src
                else:
                    src = good                   # this edit does not compile: back to the last one that did
                src = edit(first if rnd.random() < 0.1 else src, rnd)
            cli.OVERRIDE.pop(path, None)
    print(f"{tried} versions, {used} verdicts taken from the store, {lies} difference(s)")
    return 1 if lies or not used else 0


if __name__ == '__main__':
    sys.exit(main())
