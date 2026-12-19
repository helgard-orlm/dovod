#!/usr/bin/env python3
"""Does the prover lie? Random programs; every claim it calls `proved` and every function it calls `total`
is then run on boundary inputs. A trap at a proved place, or any trap / endless run of a total function, is a
bug in dovod/prove.py.

    python3 tests/fuzz/fuzz_prove.py [--seed N] [--files N] [--fns N] [--trials N] [--keep DIR]

Prints one line per lie and a summary; exit 1 if there is any. A fixed seed gives the same programs."""
import argparse
import os
import random
import re
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
from dovod import challenge, cli  # noqa: E402

HEAD = '''record P { a: Int, ok: Bool }

enum E {
  Dot
  Num(n: Int)
  Two(p: Int, q: Int)
}

fn at(xs: List[Int], i: Int) -> Int
  assume "fuzz"
{
  if i >= 0 and i < len(xs) {
    return xs[i]
  }
  return 0
}

fn cut(t: Text, i: Int, j: Int) -> Text
  assume "fuzz"
{
  if 0 <= i and i <= j and j <= len(t) {
    return slice(t, i, j)
  }
  return ""
}

fn near0(x: Int) -> Int
  give out >= 0 - 1000 and out <= 1000
  assume "fuzz"
{
  return max(0 - 1000, min(x, 1000))
}

'''
INT, BOOL, LIST, TEXT, OPT, REC, EN = 'Int', 'Bool', 'List[Int]', 'Text', 'Opt[Int]', 'P', 'E'


class Gen:
    def __init__(self, rnd):
        self.r, self.n, self.fns, self.mild = rnd, 0, [], False     # mild: mostly code that cannot trap

    def name(self):
        self.n += 1
        return f"_v{self.n}"

    def of(self, env, ty, var=False):
        return [n for n, t, v in env if t == ty and (v or not var)]

    def lit(self):
        return str(self.r.choice([0, 1, 2, 3, 5, 7, 10, 100, 255, 1000000, 4611686018427387904, 9223372036854775807]))

    def small(self):
        return str(self.r.choice([0, 1, 1, 2, 3, 5]))

    def int(self, env, d=0):
        r, xs = self.r, self.of(env, INT)
        k = r.random()
        if self.mild:
            ls, ts = self.of(env, LIST), self.of(env, TEXT)
            if d > 1 or k < .4:
                return r.choice(xs) if xs and r.random() < .7 else self.small()
            if k < .6:
                return f"near0({self.int(env, 2)}) {r.choice('+-*')} near0({self.int(env, 2)})" if d else \
                    f"{self.int(env, 2)} {r.choice(['+', '-', '/', '%'])} {r.choice('123')}"
            if k < .8 and ls:
                return r.choice([f"at({r.choice(ls)}, {self.int(env, 2)})", f"len({r.choice(ls)})"])
            if k < .9 and ts:
                return f"len({r.choice(ts)})"
            if k < .95 and self.of(env, REC):
                return f"{r.choice(self.of(env, REC))}.a"
            return f"{r.choice(['min', 'max'])}({self.int(env, 2)}, {self.int(env, 2)})"
        if d > 2 or k < .32:
            return r.choice(xs) if xs and r.random() < .75 else self.small() if r.random() < .8 else self.lit()
        if k < .5:
            return f"({self.int(env, d+1)} {r.choice(['+', '-', '+', '-', '*'])} {self.int(env, d+1)})"
        if k < .58:
            return f"({self.int(env, d+1)} {r.choice(['/', '%'])} {self.int(env, d+1) if r.random() < .4 else r.choice(['2', '3', '10'])})"
        if k < .66 and self.of(env, LIST):
            return f"len({r.choice(self.of(env, LIST))})"
        if k < .74 and self.of(env, LIST):
            xs = r.choice(self.of(env, LIST))
            return f"{xs}[{r.choice([self.int(env, d+1), f'len({xs}) - 1', '0'])}]"
        if k < .79 and self.of(env, TEXT):
            t = r.choice(self.of(env, TEXT))
            return r.choice([f"len({t})", f"byte({t}, {self.int(env, d+1)})", f"byte({t}, 0)"])
        if k < .85:
            return f"{r.choice(['min', 'max'])}({self.int(env, d+1)}, {self.int(env, d+1)})"
        if k < .88:
            return f"abs({self.int(env, d+1)})"
        if k < .91:
            return f"(-{self.int(env, 9)})"
        if k < .94 and self.of(env, OPT):
            return f"or_else({r.choice(self.of(env, OPT))}, {self.int(env, d+1)})"
        if k < .97 and self.of(env, REC):
            return f"{r.choice(self.of(env, REC))}.a"
        fs = [f for f in self.fns if f[2] == INT]
        if fs:
            f = r.choice(fs)
            return f"{f[0]}({', '.join(self.val(env, t, d+1) for t in f[1])})"
        return self.small()

    def bool(self, env, d=0):
        r, k = self.r, self.r.random()
        if d > 1 or k < .5:
            return f"{self.int(env, d+1)} {r.choice(['<', '<=', '>', '>=', '==', '!='])} {self.int(env, d+1)}"
        if k < .58:
            return f"({self.bool(env, d+1)}) and ({self.bool(env, d+1)})"
        if k < .64:
            return f"({self.bool(env, d+1)}) or ({self.bool(env, d+1)})"
        if k < .68:
            return f"not ({self.bool(env, d+1)})"
        if k < .74 and self.of(env, LIST):
            xs = self.of(env, LIST)
            return f"{r.choice(xs)} {r.choice(['==', '!='])} {self.list(env, 1)}"
        if k < .84 and self.of(env, TEXT):
            ts = self.of(env, TEXT)
            return r.choice([f'{r.choice(ts)} == {self.text(env, 1)}', f'starts_with({r.choice(ts)}, "a")',
                             f'ends_with({r.choice(ts)}, "b")', f'starts_with({r.choice(ts)}, {r.choice(ts)})'])
        if k < .9 and self.of(env, REC):
            return f"{r.choice(self.of(env, REC))}.ok"
        if k < .95 and self.of(env, EN):
            return f"{r.choice(self.of(env, EN))} {r.choice(['==', '!='])} {self.enum(env, 1)}"
        bs = self.of(env, BOOL)
        return r.choice(bs) if bs else 'true'

    def list(self, env, d=0):
        r, xs, k = self.r, self.of(env, LIST), self.r.random()
        if xs and (d > 1 or k < .4):
            return r.choice(xs)
        if xs and k < .55:
            return f"({r.choice(xs)} + {self.list(env, d+1)})"
        if xs and k < .7 and not self.mild:
            x = r.choice(xs)
            return f"slice({x}, {r.choice(['0', '1', self.int(env, 2)])}, {r.choice([f'len({x})', self.int(env, 2)])})"
        return '[' + ', '.join(self.int(env, 2) for _ in range(r.randint(1, 3))) + ']'

    def text(self, env, d=0):
        r, ts, k = self.r, self.of(env, TEXT), self.r.random()
        if ts and (d > 1 or k < .4):
            return r.choice(ts)
        if k < .55:
            return f"({self.text(env, d+1)} + {self.text(env, d+1)})" if d < 2 else '"a"'
        if self.mild and k >= .55:
            return f"cut({r.choice(ts)}, {self.small()}, {self.int(env, 2)})" if ts and k < .75 else r.choice(['""', '"a"', '"ab"', '"я"'])
        if ts and k < .7:
            x = r.choice(ts)
            return f"slice({x}, {r.choice(['0', '1', self.int(env, 2)])}, {r.choice([f'len({x})', self.int(env, 2)])})"
        if k < .78:
            return f"from_byte({self.int(env, 2)})"
        return r.choice(['""', '"a"', '"ab"', '"b"', '"я"'])

    def enum(self, env, d=0):
        return self.r.choice(self.of(env, EN) + ['Dot', f"Num(n: {self.int(env, 2)})",
                                                 f"Two(p: {self.int(env, 2)}, q: {self.int(env, 2)})"])

    def val(self, env, ty, d=0):
        if ty == OPT:
            return self.r.choice(self.of(env, OPT) + [f"some({self.int(env, 2)})"]
                                 + ([f'find({self.r.choice(self.of(env, TEXT))}, "a")'] if self.of(env, TEXT) else []))
        if ty == REC:
            return self.r.choice(self.of(env, REC) + [f"P(a: {self.int(env, 2)}, ok: {self.bool(env, 2)})"])
        return {INT: self.int, BOOL: self.bool, LIST: self.list, TEXT: self.text, EN: self.enum}[ty](env, d)

    def block(self, env, ind, depth, ret, n, loop=False):
        r, out, env, pad = self.r, [], list(env), '  ' * ind
        for _ in range(n):
            k = r.random()
            if k < .3:
                ty = r.choice([INT, INT, INT, LIST, TEXT, BOOL, OPT, REC, EN])
                v, var = self.name(), r.random() < .6
                e = self.val(env, ty)
                note = f": {ty}" if ty in (OPT, EN) else ''
                out.append(f"{pad}{'var' if var else 'let'} {v}{note} = {e}")
                env.append((v, ty, var))
            elif k < .42 and self.of(env, INT, True):
                v = r.choice(self.of(env, INT, True))
                out.append(f"{pad}{v} = {f'near0({self.int(env, 1)})' if self.mild else r.choice([self.int(env), f'{v} + 1', f'{v} - 1'])}")
            elif k < .55 and self.of(env, LIST, True):
                v = r.choice(self.of(env, LIST, True))
                if self.mild:
                    i = r.choice(self.of(env, INT) or ['0'])
                    out += r.choice([[f"{pad}{v}.push({self.int(env, 1)})"], [f"{pad}{v} = {self.list(env, 1)}"],
                                     [f"{pad}if {i} >= 0 and {i} < len({v}) {{", f"{pad}  {v}[{i}] = {self.int(env, 2)}", pad + '}'],
                                     [f"{pad}if len({v}) > 1 {{", f"{pad}  {v}.pop()", f"{pad}  {v}[0] = {self.int(env, 2)}", pad + '}']])
                    continue
                out.append(pad + r.choice([f"{v}.push({self.int(env, 1)})", f"{v}[{self.int(env, 1)}] = {self.int(env, 1)}",
                                           f"{v}.pop()", f"{v}[0] = {self.int(env, 1)}", f"{v}.push({self.int(env, 1)})",
                                           f"{v} = {self.list(env)}"]))
            elif k < .59 and self.of(env, TEXT, True):
                v = r.choice(self.of(env, TEXT, True))
                out.append(f"{pad}{v} = {self.text(env)}")
            elif k < .62 and self.of(env, REC, True):
                v = r.choice(self.of(env, REC, True))
                out.append(f"{pad}{v}.a = {self.int(env, 1)}")
            elif depth < 3 and k < .8:
                c, body_env = self.bool(env), env
                xs = self.of(env, LIST)
                if xs and r.random() < .4:
                    i = r.choice(self.of(env, INT) or ['0'])
                    c = f"{i} >= 0 and {i} < len({r.choice(xs)})"
                out.append(f"{pad}if {c} {{")
                out += self.block(body_env, ind + 1, depth + 1, ret, r.randint(1, 2), loop)
                if r.random() < .4:
                    out.append(f"{pad}}} else {{")
                    out += self.block(env, ind + 1, depth + 1, ret, r.randint(1, 2), loop)
                out.append(pad + '}')
            elif depth < 2 and k < .95:
                v, w = self.name(), r.random()
                if w < .4:
                    hi = r.choice(['3', '5'] + [f"len({x})" for x in self.of(env, LIST)] + [f"min({self.int(env, 2)}, 6)"])
                    out.append(f"{pad}for {v} in {r.choice(['0', '0', '1', self.small()])}..{hi} {{")
                    out += self.block(env + [(v, INT, False)], ind + 1, depth + 1, ret, r.randint(1, 3), True)
                elif w < .7 and self.of(env, LIST):
                    out.append(f"{pad}for {v} in {self.list(env, 1)} {{")
                    out += self.block(env + [(v, INT, False)], ind + 1, depth + 1, ret, r.randint(1, 3), True)
                else:
                    hi = r.choice(['4', '7'] + [f"len({x})" for x in self.of(env, LIST)])
                    out.append(f"{pad}var {v} = {r.choice(['0', '1', '0 - 2'])}")
                    out.append(f"{pad}while {v} {r.choice(['<', '<', '<='])} {hi} {{")
                    inner = self.block(env + [(v, INT, r.random() < .1)], ind + 1, depth + 1, ret, r.randint(1, 3), True)
                    out += inner + [f"{pad}  {v} = {v} + {r.choice(['1', '1', '2'])}"]
                    env.append((v, INT, False))
                out.append(pad + '}')
            elif depth < 3 and k < .98 and (self.of(env, EN) or self.of(env, OPT)):
                a, b, c = self.name(), self.name(), self.name()
                if self.of(env, EN) and r.random() < .6:
                    out.append(f"{pad}match {r.choice(self.of(env, EN))} {{")
                    out.append(f"{pad}  Num(n) => {{")
                    out += [f"{pad}    let {a} = n"] + self.block(env + [(a, INT, False)], ind + 2, 3, ret, 1, loop)
                    out += [f"{pad}  }}", f"{pad}  Dot, Two => {{"] + self.block(env, ind + 2, 3, ret, 1, loop) + [f"{pad}  }}"]
                elif self.of(env, OPT):
                    out.append(f"{pad}match {r.choice(self.of(env, OPT))} {{")
                    out += [f"{pad}  some({b}) => {{"] + self.block(env + [(b, INT, False)], ind + 2, 3, ret, 1, loop)
                    out += [f"{pad}  }}", f"{pad}  none => {{"] + self.block(env, ind + 2, 3, ret, 1, loop) + [f"{pad}  }}"]
                else:
                    continue
                out.append(pad + '}')
            elif loop and r.random() < .5:
                out += [f"{pad}if {self.bool(env, 1)} {{", f"{pad}  {r.choice(['break', 'break', 'continue']) if depth else 'break'}", pad + '}']
            elif depth:
                out += [f"{pad}if {self.bool(env, 1)} {{", f"{pad}  return {self.val(env, ret)}", pad + '}']
        return out or [f"{pad}let {self.name()} = 0"]

    def contents_fn(self):
        """Builds a list or a text step by step, then claims what is where: some claims true, some not."""
        r, f = self.r, f"f{len(self.fns)}"
        txt = r.random() < .4
        ty, pool = (TEXT, ['"a"', '"b"', '"ab"', 'ys']) if txt else (LIST, None)
        small = lambda: str(r.choice([0, 0, 1, 1, 2, 3]))
        elem = lambda: r.choice(['a', 'n', '7', '0', f"at(xs, {small()})", f"at(ys, {small()})"])
        wrote, body = [], []
        start = r.choice(['xs', 'xs', 'xs + ys', 'ys + xs'] + (['"ab"', '""'] if txt else ['[a, n]', '[a]']))
        body.append(f"  var v = {start}")
        steps = [None] * r.randint(1, 4) if r.random() < .7 else [.7]       # .7: one slice and nothing else
        for forced in steps:
            k, e = forced or r.random(), elem()
            wrote.append(e)
            if txt:
                p = r.choice(pool)
                step = [f"v = v + {p}"] if k < .4 else [f"v = {p} + v"] if k < .6 else \
                    [f"v = cut(v, {small()}, len(v))"] if k < .8 else [f"if len(v) > 1 {{", f"  v = slice(v, 1, len(v) - 1)", "}"]
            elif k < .3:
                step = [f"v.push({e})"]
            elif k < .5:
                i = r.choice([small(), 'n'])
                step = [f"if {i} < len(v) {{", f"  v[{i}] = {e}", "}"]
            elif k < .6:
                step = [r.choice([f"v = v + ys", f"v = [{e}] + v", f"v = v + [{e}, a]"])]
            elif k < .72:
                step = ["if len(v) >= 2 {", r.choice(["  v = slice(v, 1, len(v))", "  v = slice(v, 0, len(v) - 1)", "  v.pop()"]), "}"]
            elif k < .88:
                step = [f"if a < {elem()} {{", f"  v.push({e})", "} else {", r.choice([f"  v.push({elem()})", "  v = v + ys"]), "}"]
            else:
                step = [f"for _i in 0..{r.choice(['n', '2'])} {{", f"  v.push({e})", "}"]
            body += ['  ' + s for s in step]
        claims = []
        for _ in range(3):
            k = small()
            if txt:
                claims.append(r.choice([f"len(out) <= {k} or byte(out, {k}) == {r.choice(['97', '98'])}",
                                        f'starts_with(out, {r.choice(pool[:3])})', f'ends_with(out, {r.choice(pool[:3])})',
                                        f"out == {r.choice(['xs', 'xs + ys', 'ys + xs'] + ['xs + ' + q for q in pool[:3]])}",
                                        f"len(out) <= {k} or len(xs) <= {k} or byte(out, {k}) == byte(xs, {k})",
                                        f"len(out) {r.choice(['==', '>=', '<='])} len(xs) + {k}"]))
            else:
                e = r.choice(wrote)
                claims.append(r.choice([f"len(out) <= {k} or out[{k}] == {e}", f"len(out) == 0 or out[len(out) - 1] == {e}",
                                        f"len(out) <= {k} or out[{k}] == {e}", f"len(out) < 2 or out[len(out) - 2] == {e}",
                                        f"len(xs) <= {k} or len(out) <= {k} or out[{k}] == xs[{k}]",
                                        f"out == {r.choice(['xs', 'xs + ys', f'xs + [{e}]', f'[{e}] + xs', f'xs + ys + [{e}]'])}",
                                        f"len(out) {r.choice(['==', '>=', '<='])} len(xs) + {k}"]))
        src = [f"fn {f}(xs: {ty}, ys: {ty}, a: Int, n: Int) -> {ty}", "  need n >= 0 and n <= 3"]
        src += [f"  give {c}" for c in dict.fromkeys(claims)] + ['  assume "fuzz"', '{'] + body + ['  return v', '}', '']
        used = '\n'.join(body + claims)
        if txt:
            src = [s.replace('at(xs', 'len(xs').replace('at(ys', 'len(ys') for s in src]
        for q in ('ys', 'a'):                        # an unused parameter is an error: use it
            if not re.search(rf"\b{q}\b", used):
                src.insert(len(src) - 4, f"  let _{q} = {q}")
        return f, [ty, ty, INT, INT], ty, '\n'.join(src)

    def write_fn(self):
        """One write, one claim about an element next to it: the write itself, or what it must not touch."""
        r, f = self.r, f"f{len(self.fns)}"
        i, k = r.choice([('n', 'n'), ('1', '1'), ('0', '1'), ('1', '0'), ('n', '0'), ('n', 'n - 1'), ('n - 1', 'n - 1')])
        body = r.choice([[f"  v[{i}] = a"], [f"  if a > {r.choice('01')} {{", f"    v[{i}] = a", '  }'],
                         [f"  v[{i}] = a", '  v.push(7)'], [f"  v[{i}] = a", f"  v[{r.choice(['0', '1', 'n'])}] = xs[{k}]"]])
        room, right = 'len(xs)', r.choice([f'xs[{k}]', f'xs[{k}]', 'a'])
        if r.random() < .4:                          # or a slice: everything moves by one
            room, cut = 'len(xs) - 1', '  v = slice(v, 1, len(v))'
            body = r.choice([[f"  v[{i}] = a", cut], [f"  if a > {r.choice('01')} {{", '  ' + cut, '  }'], [cut, f"  v[{i}] = a"]])
            right = r.choice([f'xs[{k}]', f'xs[{k} + 1]'])
        src = [f"fn {f}(xs: List[Int], a: Int, n: Int) -> List[Int]", f"  need n >= 1 and n < {room}",
               f"  give out[{k}] == {right}", '  assume "fuzz"', '{', '  var v = xs',
               *body, '  return v', '}', '']
        return f, [LIST, INT, INT], LIST, '\n'.join(src)

    def edge_fn(self):
        """Arithmetic at the edge of 64 bits: bounds that are just enough, or just not."""
        r, f = self.r, f"f{len(self.fns)}"
        m = 2 ** 63 - 1
        op, hi = r.choice([('x + x', m // 2), ('x + y', m // 2), ('x * 3', m // 3), ('x + x + y', m // 3), ('x * y', 3037000499),
                           ('0 - x - y', m // 2), ('x * 10 + y', m // 11), ('abs(x - y)', m // 2), ('(x + y) / 2', m // 2),
                           ('-(x + y)', m // 2), ('x - 0 - y', m)])
        hi = min(m, hi + r.choice([0, 0, 0, 1, 2, hi // 2]))
        lo = r.choice(['0', '0', '1', f"0 - {hi}"])
        src = [f"fn {f}(x: Int, y: Int) -> Int", f"  need x >= {lo} and x <= {hi}", f"  need y >= {lo} and y <= {hi}",
               '  assume "fuzz"', '{', f"  let z = {op}", f"  if y {r.choice(['<', '>=', '>'])} {r.choice(['x', '1', 'z'])} {{",
               f"    return {r.choice(['z - 1', 'y - 1', 'z', 'x + 1'])}", '  }', '  return z', '}', '']
        return f, [INT, INT], INT, '\n'.join(src)

    def fn(self):
        r = self.r
        kind = r.random()
        if kind < .1:
            return self.write_fn()
        if kind < .6:
            return self.contents_fn() if kind < .42 else self.edge_fn()
        self.mild = r.random() < .7
        tys = [r.choice([INT, INT, LIST, LIST, TEXT, OPT, REC, EN, BOOL]) for _ in range(r.randint(1, 3))]
        ret = r.choice([INT, INT, INT, LIST, LIST, TEXT, BOOL])
        ps = [(self.name(), t, False) for t in tys]
        f = f"f{len(self.fns)}"
        head = [f"fn {f}({', '.join(f'{n}: {t}' for n, t, _ in ps)}) -> {ret}"]
        for n in self.of(ps, INT):
            if self.mild or r.random() < .5:
                head.append(f"  need {n} >= {r.choice(['0', '1', '0 - 100'])} and {n} <= {r.choice(['3', '100', '1000000'])}")
        for n in self.of(ps, LIST):
            if r.random() < .4:
                head.append(f"  need len({n}) > {r.choice(['0', '0', '1'])}")
        if r.random() < .15:
            head.append(f"  need {self.bool(ps, 1)}")
        gives = []
        for _ in range(r.choice([0, 0, 1]) if self.mild else r.choice([0, 1, 1, 2])):
            o = [('out', ret, False)]
            g = {INT: lambda: r.choice([f"out {r.choice(['>=', '<=', '!=', '<'])} {self.int(ps, 2)}", self.bool(ps + o, 1)]),
                 LIST: lambda: r.choice(["len(out) > 0", f"len(out) {r.choice(['==', '>=', '<='])} {self.int(ps, 1)}",
                                         f"len(out) == 0 or out[0] {r.choice(['==', '>='])} {self.int(ps, 2)}",
                                         f"out == {self.list(ps, 1)}"]),
                 TEXT: lambda: r.choice(["len(out) > 0", f"out == {self.text(ps, 1)}", 'starts_with(out, "a")']),
                 BOOL: lambda: f"out == ({self.bool(ps, 1)})"}[ret]()
            if 'out' in g:
                gives.append(f"  give {g}")
        body = self.block(ps, 1, 0, ret, r.randint(1, 5))
        # the top-level names that are still visible: the last block call copied env, so return from the parameters
        tops = [(m.group(2), ty, False) for line in body if (m := re.match(r'  (let|var) (_v\d+)(?:: (\S+))? = (.*)', line))
                for ty in [m.group(3) or guess(m.group(4))] if ty]
        res = self.val(ps + tops, ret, 1)
        if r.random() < .5 and not (set(re.findall(r'_v\d+', res)) - {n for n, _, _ in ps}):    # often true, or false
            gives.append(f"  give {r.choice([f'out == {res}'] * 4 + [f'out != {res}'])}")
        if ret == LIST and r.random() < .3:                          # what was written can be read back
            v, i, x = self.name(), self.small(), self.int(ps, 2)
            body += [f"  var {v} = {res}", f"  {v}.push({x})"]
            gives = [r.choice([f"  give out[len(out) - 1] == {x}", f"  give out[len(out) - 1] == {self.int(ps, 2)}",
                               f"  give len(out) > 0 and at(out, len(out) - 1) == {x}"])]
            if r.random() < .5:
                body += [f"  if {i} < len({v}) {{", f"    {v}[{i}] = {x}", '  }']
            res = v
        out = head + gives + ['  assume "fuzz"', '{'] + body + [f"  return {res}", '}', '']
        return f, tys, ret, '\n'.join(out)


def guess(e):
    return INT if re.fullmatch(r'-?\d+', e) else LIST if e.startswith('[') else None


def program(rnd, fns):
    """A program of random functions; those the checker refuses are left out."""
    g, src = Gen(rnd), HEAD
    path = os.path.join(tempfile.gettempdir(), f"fuzz{os.getpid()}.dv")
    for _ in range(fns * 4):
        f, tys, ret, text = g.fn()
        cli.OVERRIDE[path] = src + text + '\nfn main() uses io {\n  print("")\n}\n'
        r = cli.analyse(path, run_examples=False)
        cli.OVERRIDE.pop(path)
        if r.ok:
            src += text + '\n'
            g.fns.append((f, tys, ret))
            if len(g.fns) == fns:
                break
    # A nested operation is valid on one branch only. Its result must not
    # constrain the other branch. Vary the slice and the failing operation.
    end = rnd.randint(1, 6)
    start = rnd.randint(0, end)
    other = rnd.choice(['1 / (i + 1)', 'byte("x", i)', 'abs(i) / (i + 1)'])
    src += f'''
fn branch_cut(i: Int) -> Int
  need i <= {end - start}
  assume "fuzz"
{{
  if i >= 0 {{ return len(trim(slice(" abcde", {start}, i + {start}))) }}
  return {other}
}}
'''
    return src + '\nfn main() uses io {\n  print("")\n}\n', path


def run(src, path, per_fn, rnd):
    """Prove, then run every function on boundary inputs. Returns (lies, counters)."""
    cli.OVERRIDE[path] = src
    res = cli.analyse(path, run_examples=False)
    cli.run_proofs(res)
    p = res.proof
    total = {fn for fn, why in p.total.items() if not why}
    proved, refused = {}, set()
    for o in p.obs + p.arith + p.inner:
        key = (o.fn, o.node.line, o.node.col, o.kind) + ((o.clause.src,) if o.clause else ())   # `give`s share a place
        if o.status == 'proved':
            proved[key] = o
        else:
            refused.add(key)
    trials = {}
    for f in res.ck.fns.values():
        if f.name == 'main':
            continue
        nums = [x for x in re.findall(r'\d+', '\n'.join(src.split('\n')[f.node.line - 1:f.node.end_line])) if int(x) < 2 ** 63]
        nums = list(dict.fromkeys(nums))[:6] + ['3', '4', '1000000']
        nums = list(dict.fromkeys(x for n in nums for x in (n, f"({'0 - ' + n})")))
        pools = [challenge.samples(t, nums, res.ck) for _, t in f.params]
        for i, pl in enumerate(pools):
            if f.params[i][1] == ('List', 'Int'):
                pools[i] = pl + ['[1, 2, 3]', '[5, 4, 3, 2, 1, 0]', '[0, 9223372036854775807, -1]', '[7, 7, 7, 7, 7, 7, 7, 7]']
            if f.params[i][1] == 'Text':
                pools[i] = pl + ['"abab"', '"b"', '"xyz"']
        for j in range(per_fn):
            args = [x[0] if j == 0 else rnd.choice(x) for x in pools]
            if j == 1 and len(f.params) == 1 and f.params[0][1] == INT:
                args = ['-1']
            name = f"dvcase{len(trials)}"
            trials[name] = (f.name, f"{f.name}({', '.join(args)})")
    while True:
        cli.OVERRIDE[path] = src + '\n' + '\n'.join(challenge.case(n, c, False) for n, (_, c) in trials.items())
        out = cli.analyse(path, probe=challenge.Trials(trials))
        cli.OVERRIDE.pop(path)
        if hasattr(out, 'outcomes') and len(out.outcomes) == len(trials):
            break
        stuck = re.search(r'did not finish within .*`(dvcase\d+)\(\)`', '\n'.join(d.text() for d in out.diags))
        if not stuck:
            return [('the probe did not run', str([d.text() for d in out.diags[:2]]))], {}
        fn, call = trials[stuck.group(1)]
        if fn in total:                               # or a very long way to the end: look at it
            return [(f"TOTAL {fn}", f"{call} — did not finish")], {}
        trials = {n: c for n, c in trials.items() if c[0] != fn}      # random loops may be endless: go on without it
    lies, n = [], dict(total=len(total), fns=len(p.total), proved=len(proved), runs=0, traps=0,
                       refuted=sum(o.status == 'refuted' for o in p.obs + p.arith))
    word = {'integer overflow': 'overflow', 'division by zero': 'div', 'give failed': 'give', 'slice bounds': 'slice',
            'from_byte': 'byte', 'pop': 'pop', 'index': 'index', 'byte': 'index'}
    for i, (name, _, ok) in out.outcomes.items():
        fn, call = trials[name]
        n['runs'] += 1
        if ok:
            continue
        msg = out.traps.get(i, '')
        if msg.startswith('need failed:') and out.sites.get(name, '').startswith(name + ':'):
            continue                              # outside the function's own need
        n['traps'] += 1
        if fn in total:
            lies.append((f"TOTAL {fn}", f"{call} — {msg}"))
        m = re.search(r'\(at (\w+):(\d+):(\d+)\)$', msg)
        kind = next((k for w, k in word.items() if msg.startswith(w)), None)
        if m and kind and kind != 'give':
            key = (m.group(1), int(m.group(2)), int(m.group(3)), kind)
            if key in proved and key not in refused:
                lies.append((f"PROVED {key}", f"{call} — {msg}"))
        if msg.startswith(('give failed', 'need failed')):
            s = re.match(r'(\w+):(\d+):(\d+)$', out.sites.get(name, ''))
            c = re.search(r': (.*?) — ', msg)
            if s:
                for k, o in proved.items():
                    if k[:3] == (s.group(1), int(s.group(2)), int(s.group(3))) and k[3] == msg[:4] \
                            and k not in refused and c and o.clause and c.group(1) == k[4]:
                        lies.append((f"PROVED {k}", f"{call} — {msg}"))
    return lies, n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--files', type=int, default=3)
    ap.add_argument('--fns', type=int, default=24)
    ap.add_argument('--trials', type=int, default=40)
    ap.add_argument('--keep', help='write every program that shows a lie here')
    a = ap.parse_args()
    cli.PROOF_BUDGET = 60.0
    sums, bad = {}, 0
    for i in range(a.files):
        rnd = random.Random(a.seed * 1000 + i)
        src, path = program(rnd, a.fns)
        lies, n = run(src, path, a.trials, rnd)
        for k, v in n.items():
            sums[k] = sums.get(k, 0) + v
        for where, how in dict(lies).items():
            bad += 1
            print(f"LIE seed {a.seed} file {i}: {where}: {how}")
        if lies and a.keep:
            os.makedirs(a.keep, exist_ok=True)
            open(os.path.join(a.keep, f"lie_{a.seed}_{i}.dv"), 'w').write(src)
    print(f"seed {a.seed}: {sums} — {bad} lie(s)")
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
