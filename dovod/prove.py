"""Dovod: proofs beyond examples (optional; needs the Z3 solver: `apt install python3-z3` / `pip install z3-solver`).

Examples check a function at a few points. This module tries to show, for EVERY input, that
  * each `give` holds when the function returns,
  * each callee's `need` holds at every call site,
  * no run-time trap fires: division by zero, an index / `byte` / `slice` out of range, `pop` on an
    empty list, `from_byte` outside 0..255, and a `trap(...)` that is meant to be unreachable,
  * every `while` loop of a pure function ends (a measure that shrinks on each pass).

How (so the claims stay honest):
  * Int is a mathematical integer. That is exact for Dovod because Int overflow traps: a run that
    gets past an operation computed exactly. Overflow itself is NOT proved absent (listed as outside).
  * Text / List / Map are known only by their length; their contents are unknown values.
  * A loop forgets what it changes (`havoc`): inside and after it those variables can be anything of
    their type. A call is replaced by its contract: the callee's `need` must hold, its `give` is
    then known. Both are sound because Dovod checks `need`/`give` at run time anyway — when a call
    returns, its contract held.
  * Unknown things become fresh unknowns. So the prover can fail to prove a true claim, but a
    `proved` claim is proved (modulo bugs in this file — the run-time checks stay on regardless).
  * When it cannot prove a claim and the counterexample depends only on the function's own inputs
    (no loop, call or unknown in between), it is a real input and the claim is reported as
    `refuted`, with the input. Otherwise it is `open`.
"""
import itertools
import time

try:
    import z3
except ImportError:          # the prover is optional
    z3 = None

I64 = 2 ** 63
TIMEOUT_MS = 2000


class Sym:
    """A symbolic value. kind: int, bool, coll (Text/List/Map: length only), opt, rec, enum, opaque."""
    __slots__ = ('kind', 'z', 'fields', 'tag', 'some', 'val', 'ty', 'variant')

    def __init__(self, kind, ty, z=None, fields=None, tag=None, some=None, val=None, variant=None):
        self.kind, self.ty, self.z, self.fields, self.tag = kind, ty, z, fields, tag
        self.some, self.val, self.variant = some, val, variant


class Ob:
    """One proof obligation."""

    def __init__(self, fn, kind, node, what):
        self.fn, self.kind, self.node, self.what = fn, kind, node, what
        self.status, self.model, self.exact = None, None, False
        self.other_trap = self.clause = None
        self.trivial, self.args, self.confirmed = False, None, None

    def to_dict(self):
        return {'fn': self.fn, 'kind': self.kind, 'line': self.node.line, 'col': self.node.col,
                'what': self.what, 'status': self.status, 'input': self.model}


class Path:
    """Path condition + liveness for symbolic execution."""

    def __init__(self, conds, alive=True):
        self.conds, self.alive = conds, alive

    def plus(self, c):
        return Path(self.conds + [c], self.alive)


class Prover:
    def __init__(self, ck):
        self.ck = ck
        self.obs = []
        self.facts = []              # true facts about fresh unknowns (lengths >= 0, contracts of calls)
        self.fact_vars, self.by_var = [], {}
        self.inputs = set()          # z3 names that stand for the function's own inputs
        self.counter = itertools.count()
        self.fn = None
        self.loop_info = []          # per pure function: list of (node, status)
        self.empty_gives = []        # gives that hold whatever the body does
        self.collect = []            # while a small helper is looked into: its (path, value) at each `return`
        self.inline_stack = []
        self.force_quiet = False     # a hypothetical evaluation: add no facts
        self.inline_ok = {}
        self.inline_memo = {}

    # ---------- fresh values
    def fresh(self, ty, hint='u', inp=False):
        n = f"{hint}#{next(self.counter)}"
        if ty == 'Int':
            z = z3.Int(n)
            self.facts.append(z3.And(z >= -I64, z < I64))
            if inp:
                self.inputs.add(n)
            return Sym('int', ty, z=z)
        if ty == 'Bool':
            z = z3.Bool(n)
            if inp:
                self.inputs.add(n)
            return Sym('bool', ty, z=z)
        if ty == 'Text' or (isinstance(ty, tuple) and ty[0] in ('List', 'Map')):
            z = z3.Int(n + '.len')
            self.facts.append(z3.And(z >= 0, z < 2 ** 62))
            if inp:
                self.inputs.add(n + '.len')
            return Sym('coll', ty, z=z)
        if isinstance(ty, tuple) and ty[0] == 'Opt':
            s = z3.Bool(n + '.some')
            if inp:
                self.inputs.add(n + '.some')
            return Sym('opt', ty, some=s, val=self.fresh(ty[1], n + '.v', inp))
        if isinstance(ty, str) and ty in self.ck.records:
            return Sym('rec', ty, fields={f: self.fresh(t, n + '.' + f, inp) for f, t in self.ck.records[ty]})
        if isinstance(ty, str) and ty in self.ck.enums:
            t = z3.Int(n + '.tag')
            self.facts.append(z3.And(t >= 0, t < len(self.ck.enums[ty])))
            if inp:
                self.inputs.add(n + '.tag')
            return Sym('enum', ty, tag=t, fields={})
        return Sym('opaque', ty)

    def unknown_bool(self):
        return self.fresh('Bool', 'b').z

    # ---------- obligations
    def need_ob(self, path, goal, kind, node, what, clause=None):
        if not path.alive:
            return
        ob = Ob(self.fn, kind, node, what)
        ob.clause = clause
        ob.formula = (list(path.conds), goal, len(self.facts))   # only the facts known before it
        self.obs.append(ob)

    def relevant(self, names, nfacts):
        """The facts that share an unknown with the claim (transitively). Leaving the others out only
        drops assumptions, so it cannot make a false claim provable; and a fact with no unknowns at
        all (from a call that fails on constants) can never leak into an unrelated claim."""
        while len(self.fact_vars) < len(self.facts):
            i = len(self.fact_vars)
            vs = _free_names(self.facts[i])
            self.fact_vars.append(vs)
            for v in vs:
                self.by_var.setdefault(v, []).append(i)
        todo, seen, idx = list(names), set(names), set()
        while todo:
            for i in self.by_var.get(todo.pop(), ()):
                if i < nfacts and i not in idx:
                    idx.add(i)
                    for w in self.fact_vars[i]:
                        if w not in seen:
                            seen.add(w)
                            todo.append(w)
        return [self.facts[i] for i in sorted(idx)]

    def solve(self, conds, goal, nfacts=None):
        s = z3.Solver()
        s.set('timeout', TIMEOUT_MS)
        names = set()
        for c in list(conds) + [goal]:
            names |= _free_names(c)
        s.add(*self.relevant(names, len(self.facts) if nfacts is None else nfacts))
        s.add(*conds)
        s.add(z3.Not(goal))
        r = s.check()
        if r == z3.unsat:
            return 'proved', None, False
        if r == z3.unknown:
            return 'open', None, False
        m = s.model()
        exact = names <= self.inputs
        return ('refuted' if exact else 'open'), m, exact

    def check_all(self, deadline=None):
        for ob in self.obs:
            if deadline is not None and time.time() > deadline:
                ob.status = 'skipped'
                self.partial = True
                continue
            ob.trivial = z3.is_true(z3.simplify(ob.formula[1]))
            conds, goal, nf = ob.formula
            st, m, exact = self.solve(conds, goal, nf)
            ob.status, ob.exact = st, exact
            if st == 'refuted':
                ob.model = self.describe(m, ob.fn)
                ob.args = self.literals(m, ob.fn)

    def describe(self, m, fn):
        """Show the counterexample in terms of the function's parameters."""
        out = []
        for pn, sym in self.param_syms.get(fn, []):
            out.append(f"{pn}={self.show_sym(m, sym)}")
        return ', '.join(out)

    def literals(self, m, fn):
        """The counterexample as Dovod argument literals, or None if some value cannot be written."""
        out = []
        for pn, sym in self.param_syms.get(fn, []):
            lit = self.lit(m, sym, sym.ty)
            if lit is None:
                return None
            out.append(lit)
        return out

    def default_lit(self, ty, depth=0):
        if depth > 6:
            return None
        if ty == 'Int':
            return '0'
        if ty == 'Float':
            return '0.0'
        if ty == 'Bool':
            return 'false'
        if ty == 'Text':
            return '""'
        if isinstance(ty, tuple):
            return {'List': '[]', 'Opt': 'none', 'Map': '{}'}.get(ty[0])
        if ty in self.ck.records:
            parts = []
            for f, t in self.ck.records[ty]:
                v = self.default_lit(t, depth + 1)
                if v is None:
                    return None
                parts.append(f"{f}: {v}")
            return f"{ty}({', '.join(parts)})"
        if ty in self.ck.enums:
            vname, fields = self.ck.enums[ty][0]
            if not fields:
                return vname
            parts = []
            for f, t in fields:
                v = self.default_lit(t, depth + 1)
                if v is None:
                    return None
                parts.append(f"{f}: {v}")
            return f"{vname}({', '.join(parts)})"
        return None

    def lit(self, m, s, ty, depth=0):
        if depth > 6:
            return None
        if s.kind == 'int':
            v = m.eval(s.z, model_completion=True).as_long()
            return '(-9223372036854775807 - 1)' if v == -I64 else str(v)
        if s.kind == 'bool':
            return 'true' if z3.is_true(m.eval(s.z, model_completion=True)) else 'false'
        if s.kind == 'coll':
            n = m.eval(s.z, model_completion=True).as_long()
            if n > 4096:
                return None
            if ty == 'Text':
                return '"' + 'x' * n + '"'
            if isinstance(ty, tuple) and ty[0] == 'List':
                if n == 0:
                    return '[]'
                d = self.default_lit(ty[1], depth + 1)
                return None if d is None else '[' + ', '.join([d] * n) + ']'
            if isinstance(ty, tuple) and ty[0] == 'Map':
                return '{}' if n == 0 else None
            return None
        if s.kind == 'opt':
            if z3.is_true(m.eval(s.some, model_completion=True)):
                v = self.lit(m, s.val, ty[1], depth + 1)
                return None if v is None else f"some({v})"
            return 'none'
        if s.kind == 'rec':
            parts = []
            for f, t in self.ck.records[ty]:
                v = self.lit(m, s.fields[f], t, depth + 1)
                if v is None:
                    return None
                parts.append(f"{f}: {v}")
            return f"{ty}({', '.join(parts)})"
        if s.kind == 'enum' and s.tag is not None:
            idx = m.eval(s.tag, model_completion=True).as_long()
            vname, fields = self.ck.enums[ty][idx]
            if not fields:
                return vname
            parts = []
            for f, t in fields:
                v = self.default_lit(t, depth + 1)
                if v is None:
                    return None
                parts.append(f"{f}: {v}")
            return f"{vname}({', '.join(parts)})"
        if ty == 'Float':
            return '0.0'
        return None

    def show_sym(self, m, s):
        if s.kind in ('int', 'bool'):
            v = m.eval(s.z, model_completion=True)
            return str(v).lower() if s.kind == 'bool' else str(v)
        if s.kind == 'coll':
            return f"<{'text' if s.ty == 'Text' else 'list'} of length {m.eval(s.z, model_completion=True)}>"
        if s.kind == 'opt':
            if z3.is_true(m.eval(s.some, model_completion=True)):
                return f"some({self.show_sym(m, s.val)})"
            return 'none'
        if s.kind == 'rec':
            return s.ty + '(' + ', '.join(f"{k}: {self.show_sym(m, v)}" for k, v in s.fields.items()) + ')'
        if s.kind == 'enum' and s.tag is not None and s.ty in self.ck.enums:
            vname, fields = self.ck.enums[s.ty][m.eval(s.tag, model_completion=True).as_long()]
            return vname + ('(…)' if fields else '')
        return '…'

    # ---------- driver
    def run(self, only=None, budget=None):
        self.param_syms = {}
        self.partial = False
        deadline = time.time() + budget if budget else None
        for f in self.ck.fns.values():
            n = f.node
            if n.extern or (only is not None and f.name not in only):
                continue
            if deadline is not None and time.time() > deadline:
                self.partial = True
                break
            self.fn = f.name
            env = {}
            syms = []
            for pn, pt in f.params:
                s = self.fresh(pt, pn, inp=True)
                env[pn] = s
                syms.append((pn, s))
            self.param_syms[f.name] = syms
            path = Path([])
            for e in n.needs:
                c = self.cond(e, env, path, quiet=True)
                path = path.plus(c)
            self.cur_fn = f
            self.pure = not f.uses and f.name != 'main'
            self.empty_give_check(f, env, path)
            self.block(n.body, env, path, loop=None)
        self.check_all(deadline)
        # one obligation per place (an assignment `xs[i].x = v` reads and writes the same place)
        seen, uniq = set(), []
        for ob in self.obs:
            k = (ob.fn, ob.kind, ob.node.line, ob.node.col, ob.what)
            if k not in seen:
                seen.add(k)
                uniq.append(ob)
        self.obs = uniq
        return self.obs

    def empty_give_check(self, f, env, path):
        """A give that holds for ANY result of the right type says nothing about the body (Lean's
        lesson: what is proved is only what is stated)."""
        if not f.node.gives or f.ret == 'Void':
            return
        out = self.fresh(f.ret, 'anyout')
        for g in f.node.gives:
            e2 = dict(env)
            e2['out'] = out
            c = self.cond(g, e2, path, quiet=True)
            st, _, _ = self.solve(path.conds, c)
            if st == 'proved':
                self.empty_gives.append((f.name, g))

    # ---------- statements
    def block(self, stmts, env, path, loop):
        """Executes statements; returns (env, path) after them. path.alive False = every way out returned."""
        for s in stmts:
            if not path.alive:
                break
            env, path = self.stmt(s, env, path, loop)
        return env, path

    def stmt(self, s, env, path, loop):
        k = s.k
        if k == 'Let':
            env = dict(env)
            env[s.name] = self.expr(s.e, env, path)
            return env, path
        if k == 'Assign':
            v = self.expr(s.e, env, path)
            return self.assign(s.target, v, env, path), path
        if k == 'MethodStmt':
            c = s.call
            cur = self.expr(c.e, env, path)
            for a in c.args:
                self.expr(a, env, path)
            if cur.kind != 'coll':
                return env, path
            if c.name == 'push':
                nv = Sym('coll', cur.ty, z=cur.z + 1)
            elif c.name == 'pop':
                self.need_ob(path, cur.z > 0, 'pop', c, f"`{_src(c.e)}` is not empty here (`.pop()`)")
                nv = Sym('coll', cur.ty, z=cur.z - 1)
            elif c.name == 'remove':
                n = self.fresh(cur.ty, 'rm')
                self.facts.append(z3.And(n.z <= cur.z, n.z >= cur.z - 1))
                nv = n
            else:
                return env, path
            return self.assign(c.e, nv, env, path), path
        if k == 'If':
            c = self.cond(s.cond, env, path)
            e1, p1 = self.block(s.then, dict(env), path.plus(c), loop)
            e2, p2 = self.block(s.els or [], dict(env), path.plus(z3.Not(c)), loop)
            return self.merge([(c, e1, p1), (z3.Not(c), e2, p2)], env, path)
        if k == 'Match':
            return self.match(s, env, path, loop)
        if k in ('While', 'ForRange', 'ForIn'):
            return self.loop(s, env, path)
        if k == 'Return':
            if self.collect:                       # inside a helper being looked into: remember the value
                if s.e is not None:
                    self.collect[-1].append((list(path.conds), self.expr(s.e, env, path)))
                return env, Path(path.conds, False)
            if s.e is not None:
                v = self.expr(s.e, env, path)
                f = self.cur_fn
                for g in f.node.gives:
                    e2 = dict(env)
                    e2['out'] = v
                    goal = self.cond(g, e2, path, quiet=True)
                    self.need_ob(path, goal, 'give', s, f"`give {g.src}` on this `return`", g)
            return env, Path(path.conds, False)
        if k in ('Break', 'Continue'):
            if loop is not None:
                loop['exits' if k == 'Break' else 'conts'].append((dict(env), path))
            return env, Path(path.conds, False)
        if k == 'ExprStmt':
            e = s.e
            if e.k == 'Call' and e.name == 'trap':
                if self.pure and not self.collect:
                    msg = e.args[0].v if e.args and e.args[0].k == 'Str' else '…'
                    self.need_ob(path, z3.BoolVal(False), 'trap', e, f"`trap(\"{msg}\")` cannot be reached")
                return env, Path(path.conds, False)
            self.expr(e, env, path)
            return env, path
        return env, path

    def assign(self, target, v, env, path):
        env = dict(env)
        if target.k == 'Name':
            env[target.name] = v
            return env
        if target.k == 'Field':
            base = self.expr(target.e, env, path)
            if base.kind == 'rec':
                nb = Sym('rec', base.ty, fields=dict(base.fields))
                nb.fields[target.name] = v
                return self.assign(target.e, nb, env, path)
            return self.assign(target.e, self.fresh(base.ty, 'fld'), env, path)
        if target.k == 'Index':
            base = self.expr(target.e, env, path)
            i = self.expr(target.i, env, path)
            if base.kind == 'coll' and isinstance(base.ty, tuple) and base.ty[0] == 'List':
                if i.kind == 'int':
                    self.need_ob(path, z3.And(i.z >= 0, i.z < base.z), 'index', target,
                                 f"`{_src(target)}`: the index is inside the list")
                return self.assign(target.e, Sym('coll', base.ty, z=base.z), env, path)
            if base.kind == 'coll':           # a Map: set adds or replaces
                n = self.fresh(base.ty, 'mset')
                self.facts.append(z3.And(n.z >= base.z, n.z <= base.z + 1, n.z >= 1))
                return self.assign(target.e, n, env, path)
        return env

    def merge(self, branches, env, path):
        live = [(c, e, p) for c, e, p in branches if p.alive]
        if not live:
            return env, Path(path.conds, False)
        if len(live) == 1:
            return live[0][1], live[0][2]
        names = set(live[0][1])
        for _, e, _ in live[1:]:
            names &= set(e)
        out = {}
        for n in names:
            vals = [(c, e[n]) for c, e, _ in live]
            out[n] = self.join_vals(vals)
        # the path after the join: the disjunction of the live branch conditions
        conds = list(path.conds) + [z3.Or(*[z3.And(*p.conds[len(path.conds):]) if len(p.conds) > len(path.conds)
                                           else z3.BoolVal(True) for _, _, p in live])]
        return out, Path(conds, True)

    def join_vals(self, vals):
        first = vals[0][1]
        if all(v is first for _, v in vals):
            return first
        k = first.kind
        if k in ('int', 'bool', 'coll') and all(v.kind == k for _, v in vals):
            z = vals[-1][1].z
            for c, v in reversed(vals[:-1]):
                z = z3.If(c, v.z, z)
            return Sym(k, first.ty, z=z)
        if k == 'opt' and all(v.kind == 'opt' for _, v in vals):
            s = vals[-1][1].some
            for c, v in reversed(vals[:-1]):
                s = z3.If(c, v.some, s)
            return Sym('opt', first.ty, some=s, val=self.join_vals([(c, v.val) for c, v in vals]))
        if k == 'rec' and all(v.kind == 'rec' for _, v in vals):
            return Sym('rec', first.ty, fields={f: self.join_vals([(c, v.fields[f]) for c, v in vals])
                                                for f in first.fields})
        return self.fresh(first.ty, 'join')

    def match(self, s, env, path, loop):
        v = self.expr(s.e, env, path)
        branches = []
        lit_conds = []
        for pat, body in s.arms:
            e2 = dict(env)
            pk = pat.k
            if pk == 'PSome':
                c = v.some if v.kind == 'opt' else self.unknown_bool()
                e2[pat.name] = v.val if v.kind == 'opt' else self.fresh(s.e.ty[1], pat.name)
            elif pk == 'PNone':
                c = z3.Not(v.some) if v.kind == 'opt' else self.unknown_bool()
            elif pk in ('PVariant', 'PVariants'):
                names = [pat.name] if pk == 'PVariant' else pat.names
                cs = []
                for nm in names:
                    _, idx, fields = self.ck.variants[nm]
                    cs.append(v.tag == idx if v.kind == 'enum' else self.unknown_bool())
                c = z3.Or(*cs) if len(cs) > 1 else cs[0]
                if pk == 'PVariant':
                    _, idx, fields = self.ck.variants[pat.name]
                    ft = dict(fields)
                    known = v.fields if (v.kind == 'enum' and v.variant == pat.name) else {}
                    for b in pat.binds:
                        e2[b] = known.get(b) or self.fresh(ft[b], b)
            elif pk == 'PLit':
                cs = [self.lit_eq(v, lit) for lit in pat.lits]
                c = z3.Or(*cs) if len(cs) > 1 else cs[0]
                lit_conds.append(c)
            elif pk == 'PElse':
                c = z3.Not(z3.Or(*lit_conds)) if lit_conds else z3.BoolVal(True)
            else:
                c = self.unknown_bool()
            e3, p3 = self.block(body, e2, path.plus(c), loop)
            branches.append((c, e3, p3))
        return self.merge(branches, env, path)

    def lit_eq(self, v, lit):
        if lit.k == 'Int' and v.kind == 'int':
            return v.z == lit.v
        if lit.k == 'Bool' and v.kind == 'bool':
            return v.z == z3.BoolVal(lit.v)
        if lit.k == 'Str' and v.kind == 'coll':
            n = len(lit.v.encode('utf-8'))
            if n == 0:
                return v.z == 0
            return z3.And(v.z == n, self.unknown_bool())
        return self.unknown_bool()

    def loop(self, s, env, path):
        """A loop: guess invariants (Houdini: keep the candidates that hold on entry and survive one
        pass of the body), then run the body once on an arbitrary pass that satisfies them."""
        changed = set()
        _mutated(s.body, changed)
        changed = {n for n in changed if n in env}
        cands = self.inv_candidates(s, env, changed)
        a0 = b0 = None
        if s.k == 'ForRange':
            a0 = self.expr(s.a, env, path, quiet=True)
            b0 = self.expr(s.b, env, path, quiet=True)
        entry = dict(env)
        if a0 is not None and a0.kind == 'int':
            entry[s.name] = a0          # at the first check of a `for i in a..b`, i is a
        cands = [c for c in cands if self.holds(path, c[1](entry))]
        for _ in range(8):
            mark = (len(self.obs), len(self.loop_info))
            h, inner, info, ends = self.loop_pass(s, env, path, changed, cands)
            del self.obs[mark[0]:]
            del self.loop_info[mark[1]:]
            keep = self.surviving(cands, ends)
            if len(keep) == len(cands):
                break
            cands = keep
        else:
            cands = []
        h, inner, info, ends = self.loop_pass(s, env, path, changed, cands)
        if s.k == 'While' and self.pure:
            self.termination(s, h, inner, ends)
        # after the loop: new unknowns that satisfy the invariants (if no `break` jumped out mid-pass);
        # for `while` the condition is then false
        after = Path(path.conds, path.alive)
        out = dict(env)
        for n in changed:
            out[n] = self.fresh(out[n].ty, n + '@after')
        at_end = dict(out)
        if a0 is not None and a0.kind == 'int' and b0.kind == 'int':
            at_end[s.name] = Sym('int', 'Int', z=z3.If(a0.z >= b0.z, a0.z, b0.z))   # i after the last pass
        if not info['exits']:
            for _, f in cands:
                c = f(at_end)
                if c is not None:
                    after = after.plus(c)
            if s.k == 'While':
                after = after.plus(z3.Not(self.cond(s.cond, out, after, quiet=True)))
        else:
            post = [c for c in cands if all(self.holds(p, c[1](e)) for e, p in info['exits'] if p.alive)]
            for _, f in post:
                c = f(out)
                if c is not None:
                    after = after.plus(c)
        return out, after

    def surviving(self, cands, ends):
        """The candidates that hold at every end of the pass: one solver per end, push/pop per candidate."""
        alive = list(cands)
        for e, p in ends:
            if not alive:
                break
            goals = [(c, c[1](e)) for c in alive]
            names = set()
            for x in list(p.conds) + [g for _, g in goals if g is not None]:
                names |= _free_names(x)
            s = z3.Solver()
            s.set('timeout', TIMEOUT_MS)
            s.add(*self.relevant(names, len(self.facts)))
            s.add(*p.conds)
            nxt = []
            for c, g in goals:
                if g is None:
                    continue
                s.push()
                s.add(z3.Not(g))
                if s.check() == z3.unsat:
                    nxt.append(c)
                s.pop()
            alive = nxt
        return alive

    def holds(self, path, c):
        if c is None or not path.alive:
            return path.alive is False
        return self.solve(path.conds, c)[0] == 'proved'

    def loop_pass(self, s, env, path, changed, cands):
        h = dict(env)
        for n in changed:
            h[n] = self.fresh(h[n].ty, n + '@loop')
        inner = path
        info = {'exits': [], 'conts': []}
        if s.k == 'ForRange':            # the counter first: invariants may speak about it
            a = self.expr(s.a, env, path)
            b = self.expr(s.b, env, path)
            i = self.fresh('Int', s.name + '@i')
            h[s.name] = i
            if a.kind == 'int' and b.kind == 'int':
                inner = inner.plus(z3.And(i.z >= a.z, i.z < b.z))
        elif s.k == 'ForIn':
            col = self.expr(s.e, env, path)
            et = s.e.ty[1] if isinstance(s.e.ty, tuple) else 'Int'
            h[s.name] = self.fresh(et, s.name + '@x')
            if col.kind == 'coll':
                inner = inner.plus(col.z > 0)
        for _, f in cands:
            c = f(h)
            if c is not None:
                inner = inner.plus(c)
        if s.k == 'While':
            inner = inner.plus(self.cond(s.cond, h, inner))
        end_env, end_path = self.block(s.body, dict(h), inner, info)
        ends = [(end_env, end_path)] + [x for x in info['conts']]
        ends = [(e, p) for e, p in ends if p.alive]
        if s.k == 'ForRange':          # the next check of the loop sees i + 1
            nxt = Sym('int', 'Int', z=h[s.name].z + 1)
            ends = [(dict(e, **{s.name: nxt}), p) for e, p in ends]
        return h, inner, info, ends

    def inv_candidates(self, s, env, changed):
        """Simple shapes of loop invariants over the variables the loop changes."""
        out = []
        ints = sorted(n for n in changed if env[n].kind in ('int', 'coll'))

        def val(n):
            return lambda st: st[n].z if n in st and st[n].kind in ('int', 'coll') else None

        def mk(label, f):
            def g(st):
                try:
                    return f(st)
                except Exception:
                    return None
            out.append((label, g))
        for n in ints:
            v0 = env[n].z
            v = val(n)
            mk(f"{n} >= 0", lambda st, v=v: v(st) >= 0)
            mk(f"{n} > 0", lambda st, v=v: v(st) > 0)
            mk(f"{n} grows", lambda st, v=v, v0=v0: v(st) >= v0)
            mk(f"{n} shrinks", lambda st, v=v, v0=v0: v(st) <= v0)
        for a, b in itertools.permutations(ints, 2):
            va, vb = val(a), val(b)
            mk(f"{a} <= {b}", lambda st, va=va, vb=vb: va(st) <= vb(st))
            if a < b:
                a0, b0 = env[a].z, env[b].z
                mk(f"{a}, {b} step together", lambda st, va=va, vb=vb, a0=a0, b0=b0: va(st) - a0 == vb(st) - b0)
        # a `for i in a..b` loop: what changes by one per pass (`out.push(x)` -> len(out) - len0 == i - a)
        if s.k == 'ForRange':
            av = self.expr(s.a, env, Path([]), quiet=True)
            if av.kind == 'int':
                for n in ints:
                    v0, v = env[n].z, val(n)
                    mk(f"{n} steps with {s.name}", lambda st, v=v, v0=v0, a=av.z: v(st) - v0 == st[s.name].z - a)
                    mk(f"{n} grows at most with {s.name}", lambda st, v=v, v0=v0, a=av.z: v(st) - v0 <= st[s.name].z - a)
                    mk(f"{n} grows at least with {s.name}", lambda st, v=v, v0=v0, a=av.z: v(st) - v0 >= st[s.name].z - a)
        # bounds from the loop condition, weakened to hold at the last check too (`i < n` -> `i <= n`)
        if s.k == 'While':
            for c in _conjuncts(s.cond):
                if c.k == 'Bin' and c.op in ('<', '<=', '>', '>='):
                    def weak(st, c=c):
                        l = self.expr(c.l, st, Path([]), quiet=True)
                        r = self.expr(c.r, st, Path([]), quiet=True)
                        if l.kind != 'int' or r.kind != 'int':
                            return None
                        return {'<': l.z <= r.z, '<=': l.z <= r.z + 1, '>': l.z >= r.z, '>=': l.z + 1 >= r.z}[c.op]
                    mk(f"bound {_src(c)}", weak)
        return out[:80]

    def termination(self, s, h, inner, ends):
        """Guess a measure from the condition (`a < b` → b - a, `x > 0` → x, `len(xs) > 0` → len…) and
        prove it is >= 0 while the loop runs and shrinks on every pass that goes round again."""
        cands = []
        for c in _conjuncts(s.cond):
            if c.k == 'Bin' and c.op in ('<', '<=', '>', '>=', '!='):
                l, r = c.l, c.r
                if c.op in ('<', '<='):
                    cands.append(('-', r, l))
                elif c.op in ('>', '>='):
                    cands.append(('-', l, r))
                else:
                    cands.append(('-', r, l))
                    cands.append(('-', l, r))
        status = 'open'
        for _, big, small in cands:
            m0 = self.measure(big, small, h, inner)
            if m0 is None:
                continue
            ok = True
            for e, p in ends:
                m1 = self.measure(big, small, e, p)
                if m1 is None:
                    ok = False
                    break
                st, _, _ = self.solve(p.conds, z3.And(m1 < m0, m0 >= 0))
                if st != 'proved':
                    ok = False
                    break
            if ok:
                status = 'ends'
                break
        if s.cond.k == 'Bool' and s.cond.v is True:
            status = 'exits by break' if _has_break(s.body) else 'open'
            if status != 'open':
                status = 'open (`while true`)'
        self.loop_info.append((self.fn, s, status))

    def measure(self, big, small, env, path):
        try:
            b = self.expr(big, env, path, quiet=True)
            a = self.expr(small, env, path, quiet=True)
        except Exception:
            return None
        if b.kind == 'int' and a.kind == 'int':
            return b.z - a.z
        return None

    # ---------- expressions
    def cond(self, e, env, path, quiet=False):
        v = self.expr(e, env, path, quiet)
        return v.z if v.kind == 'bool' else self.unknown_bool()

    def expr(self, e, env, path, quiet=False):
        k = e.k
        ty = getattr(e, 'ty', None)
        if k == 'Int':
            return Sym('int', 'Int', z=z3.IntVal(e.v))
        if k == 'Bool':
            return Sym('bool', 'Bool', z=z3.BoolVal(e.v))
        if k == 'Str':
            return Sym('coll', 'Text', z=z3.IntVal(len(e.v.encode('utf-8'))))
        if k == 'Name':
            if e.name in env:
                return env[e.name]
            c = self.ck.consts.get(e.name)
            if c is not None and c.ty == 'Int':
                return Sym('int', 'Int', z=z3.IntVal(c.value))
            if c is not None and c.ty == 'Bool':
                return Sym('bool', 'Bool', z=z3.BoolVal(c.value))
            if c is not None and c.ty == 'Text':
                return Sym('coll', 'Text', z=z3.IntVal(len(c.value.encode('utf-8'))))
            return self.fresh(ty, e.name)
        if k == 'NoneLit':
            inner = ty[1] if isinstance(ty, tuple) else 'Int'
            return Sym('opt', ty, some=z3.BoolVal(False), val=self.fresh(inner, 'nonev'))
        if k == 'Some':
            return Sym('opt', ty, some=z3.BoolVal(True), val=self.expr(e.e, env, path, quiet))
        if k == 'ListLit':
            for it in e.items:
                self.expr(it, env, path, quiet)
            return Sym('coll', ty, z=z3.IntVal(len(e.items)))
        if k == 'MapLit':
            keys = []
            for ke, ve in e.entries:
                keys.append(self.expr(ke, env, path, quiet))
                self.expr(ve, env, path, quiet)
            # A repeated key replaces its value. Count distinct symbolic Int keys
            # for small literals, bound the rest without assuming distinctness.
            literals = {(k.k, k.v) for k, _ in e.entries if k.k in ('Int', 'Str')}
            if len(literals) == len(keys):
                return Sym('coll', ty, z=z3.IntVal(len(keys)))
            if len(keys) <= 24 and all(k.kind == 'int' for k in keys):
                size = z3.IntVal(1)
                for i, key in enumerate(keys[1:], 1):
                    size += z3.If(z3.And(*[key.z != old.z for old in keys[:i]]), 1, 0)
                return Sym('coll', ty, z=size)
            size = self.fresh(ty, 'map')
            self.facts.append(z3.And(size.z >= max(1, len(literals)), size.z <= len(keys)))
            return size
        if k == 'Un':
            v = self.expr(e.e, env, path, quiet)
            if e.op == 'not':
                return Sym('bool', 'Bool', z=z3.Not(v.z)) if v.kind == 'bool' else self.fresh('Bool', 'not')
            if v.kind == 'int':
                return Sym('int', 'Int', z=-v.z)
            return self.fresh(ty, 'neg')
        if k == 'Bin':
            return self.binop(e, env, path, quiet)
        if k == 'Field':
            b = self.expr(e.e, env, path, quiet)
            if b.kind == 'rec' and e.name in b.fields:
                return b.fields[e.name]
            return self.fresh(ty, 'field')
        if k == 'Index':
            b = self.expr(e.e, env, path, quiet)
            i = self.expr(e.i, env, path, quiet)
            if b.kind == 'coll' and isinstance(b.ty, tuple) and b.ty[0] == 'List' and i.kind == 'int' and not quiet:
                self.need_ob(path, z3.And(i.z >= 0, i.z < b.z), 'index', e,
                             f"`{_src(e)}`: the index is inside the list")
            return self.fresh(ty, 'elem')
        if k == 'Ctor':
            vals = {fn: self.expr(fe, env, path, quiet) for fn, fe in e.fields}
            if ty in self.ck.records:
                return Sym('rec', ty, fields=vals)
            if e.name in self.ck.variants:
                _, idx, _ = self.ck.variants[e.name]
                return Sym('enum', ty, tag=z3.IntVal(idx), fields=vals, variant=e.name)
            return self.fresh(ty, 'ctor')
        if k == 'With':
            b = self.expr(e.e, env, path, quiet)
            vals = {fn: self.expr(fe, env, path, quiet) for fn, fe in e.fields}
            if b.kind == 'rec':
                nf = dict(b.fields)
                nf.update(vals)
                return Sym('rec', b.ty, fields=nf)
            return self.fresh(ty, 'with')
        if k == 'Call':
            return self.call(e, env, path, quiet)
        return self.fresh(ty, 'x')

    def binop(self, e, env, path, quiet):
        op = e.op
        ty = getattr(e, 'ty', None)
        if op in ('and', 'or'):
            a = self.expr(e.l, env, path, quiet)
            ac = a.z if a.kind == 'bool' else self.unknown_bool()
            b = self.expr(e.r, env, path.plus(ac if op == 'and' else z3.Not(ac)), quiet)
            bc = b.z if b.kind == 'bool' else self.unknown_bool()
            return Sym('bool', 'Bool', z=z3.And(ac, bc) if op == 'and' else z3.Or(ac, bc))
        a = self.expr(e.l, env, path, quiet)
        b = self.expr(e.r, env, path, quiet)
        if op in ('==', '!='):
            eq = self.equal(a, b)
            return Sym('bool', 'Bool', z=eq if op == '==' else z3.Not(eq))
        if op in ('<', '<=', '>', '>='):
            if a.kind == 'int' and b.kind == 'int':
                z = {'<': a.z < b.z, '<=': a.z <= b.z, '>': a.z > b.z, '>=': a.z >= b.z}[op]
                return Sym('bool', 'Bool', z=z)
            return self.fresh('Bool', 'cmp')
        if a.kind == 'int' and b.kind == 'int':
            if op == '+':
                return Sym('int', 'Int', z=a.z + b.z)
            if op == '-':
                return Sym('int', 'Int', z=a.z - b.z)
            if op == '*':
                return Sym('int', 'Int', z=a.z * b.z)
            if op in ('/', '%'):
                if not quiet:
                    self.need_ob(path, b.z != 0, 'div', e, f"`{_src(e)}`: the divisor is not zero")
                return Sym('int', 'Int', z=_tdiv(a.z, b.z) if op == '/' else _tmod(a.z, b.z))
        if op == '+' and a.kind == 'coll' and b.kind == 'coll':
            return Sym('coll', ty, z=a.z + b.z)
        if op in ('/', '%') and not quiet and e.r.ty == 'Float':
            pass                                  # Float division by zero also traps; Floats are not modelled
        return self.fresh(ty, 'op')

    def equal(self, a, b):
        if a.kind != b.kind:
            return self.unknown_bool()
        if a.kind in ('int', 'bool'):
            return a.z == b.z
        if a is b:
            return z3.BoolVal(True)
        if a.kind == 'coll':
            # equal values have equal lengths; `t == ""` / `xs == []` is exactly "length 0"
            if z3.is_int_value(b.z) and b.z.as_long() == 0:
                return a.z == 0
            if z3.is_int_value(a.z) and a.z.as_long() == 0:
                return b.z == 0
            return z3.And(a.z == b.z, self.unknown_bool())
        if a.kind == 'opt':
            inner = self.equal(a.val, b.val)
            return z3.And(a.some == b.some, z3.Implies(a.some, inner))
        if a.kind == 'rec':
            return z3.And(*[self.equal(a.fields[f], b.fields[f]) for f in a.fields]) if a.fields else z3.BoolVal(True)
        if a.kind == 'enum':
            if a.variant and b.variant and not a.fields and not b.fields:
                return z3.BoolVal(a.variant == b.variant)
            # a variant without fields has exactly one value: equal to it <=> the same variant
            for x in (a, b):
                if x.variant and not self.ck.variants[x.variant][2]:
                    return a.tag == b.tag
            return z3.And(a.tag == b.tag, self.unknown_bool())
        return self.unknown_bool()

    def inlinable(self, g):
        if g.name not in self.inline_ok:
            n = g.node
            size = None if (g.uses or n.extern or g.name == 'main') else _loop_free(n.body)
            self.inline_ok[g.name] = size is not None and size <= INLINE_MAX
        return self.inline_ok[g.name]

    def inline(self, g, args, path, quiet):
        """Look into a small pure helper without loops: its result is the value its body computes
        (an if-then-else over its returns), not just "some value that satisfies its give".
        The helper's own claims are proved when the helper itself is proved; here they are dropped."""
        if g.name in self.inline_stack or len(self.inline_stack) >= 3:
            return None
        key = (g.name, tuple(id(a) for a in args))
        hit = self.inline_memo.get(key)
        if hit is not None:            # the same helper on the very same values: the same result
            return hit[0]
        env = {pn: a for (pn, _), a in zip(g.params, args)}
        p = path
        for nd in g.node.needs:                     # checked at run time on entry: holds inside
            p = p.plus(self.cond(nd, env, p, quiet=True))
        mark = (len(self.obs), len(self.loop_info))
        saved = (self.cur_fn, self.pure, self.force_quiet)
        self.inline_stack.append(g.name)
        self.collect.append([])
        self.cur_fn, self.pure, self.force_quiet = g, True, quiet or self.force_quiet
        try:
            self.block(g.node.body, env, p, loop=None)
        finally:
            rets = self.collect.pop()
            self.inline_stack.pop()
            self.cur_fn, self.pure, self.force_quiet = saved
            del self.obs[mark[0]:]
            del self.loop_info[mark[1]:]
        if not rets:
            return None
        base = len(path.conds)
        vals = [(z3.And(*c[base:]) if len(c) > base else z3.BoolVal(True), v) for c, v in rets]
        out = self.join_vals(vals)
        self.inline_memo[key] = (out, args)       # args kept alive: their ids stay unique
        return out

    def call(self, e, env, path, quiet):
        name = e.name
        ty = getattr(e, 'ty', None)
        if name == 'or_else' and getattr(e, 'builtin', False):
            o = self.expr(e.args[0], env, path, quiet)
            if o.kind != 'opt':
                return self.fresh(ty, name)
            if z3.is_true(o.some):
                return o.val
            fallback = self.expr(e.args[1], env, path.plus(z3.Not(o.some)), quiet)
            return self.join_vals([(o.some, o.val), (z3.BoolVal(True), fallback)])
        args = [self.expr(a, env, path, quiet) for a in e.args]
        ints = all(a.kind == 'int' for a in args)
        if name == 'len' and args and args[0].kind == 'coll':
            return Sym('int', 'Int', z=args[0].z)
        if name == 'abs' and ints and args:
            x = args[0].z
            return Sym('int', 'Int', z=z3.If(x >= 0, x, -x))
        if name in ('min', 'max') and ints and len(args) == 2:
            x, y = args[0].z, args[1].z
            return Sym('int', 'Int', z=z3.If(x <= y, x, y) if name == 'min' else z3.If(x >= y, x, y))
        if name == 'byte' and len(args) == 2:
            t, i = args
            if t.kind == 'coll' and i.kind == 'int' and not quiet:
                self.need_ob(path, z3.And(i.z >= 0, i.z < t.z), 'index', e, f"`{_src(e)}`: the position is inside the text")
            r = self.fresh('Int', 'byte')
            self.facts.append(z3.And(r.z >= 0, r.z <= 255))
            return r
        if name == 'slice' and len(args) == 3:
            t, i, j = args
            if t.kind == 'coll' and i.kind == 'int' and j.kind == 'int':
                if not quiet:
                    self.need_ob(path, z3.And(i.z >= 0, i.z <= j.z, j.z <= t.z), 'slice', e,
                                 f"`{_src(e)}`: 0 <= from <= to <= length")
                return Sym('coll', ty, z=j.z - i.z)
            return self.fresh(ty, 'slice')
        if name == 'from_byte' and args:
            if args[0].kind == 'int' and not quiet:
                self.need_ob(path, z3.And(args[0].z >= 0, args[0].z <= 255), 'byte', e,
                             f"`{_src(e)}`: the value is in 0..255")
            return Sym('coll', 'Text', z=z3.IntVal(1))
        if name == 'trim' and args and args[0].kind == 'coll':
            r = self.fresh('Text', 'trim')
            self.facts.append(r.z <= args[0].z)
            return r
        if name == 'split' and args:
            r = self.fresh(ty, 'split')
            self.facts.append(r.z >= 1)              # split always gives at least one piece
            return r
        if name == 'sort' and args and args[0].kind == 'coll':
            return Sym('coll', ty, z=args[0].z)
        if name in ('keys', 'values') and args and args[0].kind == 'coll':
            return Sym('coll', ty, z=args[0].z)
        if name == 'find' and len(args) == 2 and all(a.kind == 'coll' for a in args):
            r = self.fresh(ty, 'find')
            self.facts.append(z3.Implies(r.some, z3.And(r.val.z >= 0, r.val.z + args[1].z <= args[0].z)))
            return r
        if name == 'show':
            r = self.fresh('Text', 'show')
            self.facts.append(r.z >= 1)
            return r
        if name == 'parse_int' or name == 'parse_float':
            return self.fresh(ty, name)
        g = self.ck.fns.get(name)
        if g is not None and not getattr(e, 'builtin', False):
            # a user function: its `need` must hold here; then its `give` is known about the result
            quiet = quiet or self.force_quiet
            cenv = {pn: a for (pn, _), a in zip(g.params, args)}
            here = z3.And(*path.conds) if path.conds else z3.BoolVal(True)
            for nd in g.node.needs:
                c = self.cond(nd, cenv, path, quiet=True)
                if not quiet:
                    self.need_ob(path, c, 'need', e, f"`{name}`'s `need {nd.src}` at this call", nd)
                    self.facts.append(z3.Implies(here, c))   # past the call, the need held (checked at run time)
            if g.ret == 'Void':
                return Sym('opaque', 'Void')
            if self.inlinable(g):
                v = self.inline(g, args, path, quiet)
                if v is not None:
                    return v
            r = self.fresh(g.ret, name + '()')
            if not quiet:
                cenv['out'] = r
                for gv in g.node.gives:
                    c = self.cond(gv, cenv, path, quiet=True)
                    self.facts.append(z3.Implies(here, c))   # the give held when the call returned
            return r
        return self.fresh(ty, name)


# ---------- helpers
INLINE_MAX = 40     # statements: a helper this small, with no loop, is looked into instead of being a black box


def _loop_free(stmts):
    n = 0
    for s in stmts:
        n += 1
        if s.k in ('While', 'ForRange', 'ForIn'):
            return None
        subs = []
        if s.k == 'If':
            subs = [s.then, s.els or []]
        elif s.k == 'Match':
            subs = [b for _, b in s.arms]
        for b in subs:
            m = _loop_free(b)
            if m is None:
                return None
            n += m
    return n


def _tdiv(a, b):
    """Truncating division (C), from Z3's Euclidean one."""
    q = a / b
    return z3.If(z3.And(a < 0, a % b != 0), z3.If(b > 0, q + 1, q - 1), q)


def _tmod(a, b):
    return a - b * _tdiv(a, b)


_FV = {}          # z3 term id -> the names of the unknowns in it (terms are shared a lot)
_FV_KEEP = []     # keep the terms alive so their ids are not reused


def _free_names(e):
    """The names of the unknowns in a term, remembered per sub-term: formulas built by looking into
    helpers share their parts, and walking them again and again was the slow part."""
    i = e.get_id()
    r = _FV.get(i)
    if r is not None:
        return r
    order, stack = [], [e]
    while stack:                                   # iterative post-order, no deep recursion
        x = stack.pop()
        xi = x.get_id()
        if xi in _FV:
            continue
        if z3.is_const(x) and x.decl().kind() == z3.Z3_OP_UNINTERPRETED:
            _FV[xi] = frozenset([str(x)])
            _FV_KEEP.append(x)
            continue
        kids = x.children()
        todo = [k for k in kids if k.get_id() not in _FV]
        if todo:
            stack.append(x)
            stack.extend(todo)
            continue
        acc = frozenset()
        for k in kids:
            acc = acc | _FV[k.get_id()]
        _FV[xi] = acc
        _FV_KEEP.append(x)
    return _FV[i]


def _free_consts(e):
    return list(_free_names(e))


def _mutated(stmts, acc):
    for s in stmts:
        if s.k == 'Assign':
            r = s.target
            while r.k in ('Field', 'Index'):
                r = r.e
            if r.k == 'Name':
                acc.add(r.name)
        elif s.k == 'MethodStmt':
            r = s.call.e
            while r.k in ('Field', 'Index'):
                r = r.e
            if r.k == 'Name':
                acc.add(r.name)
        elif s.k == 'If':
            _mutated(s.then, acc)
            _mutated(s.els or [], acc)
        elif s.k in ('While', 'ForIn', 'ForRange'):
            _mutated(s.body, acc)
        elif s.k == 'Match':
            for _, b in s.arms:
                _mutated(b, acc)
    return acc


def _has_break(stmts):
    for s in stmts:
        if s.k == 'Break':
            return True
        if s.k == 'If' and (_has_break(s.then) or _has_break(s.els or [])):
            return True
        if s.k == 'Match' and any(_has_break(b) for _, b in s.arms):
            return True
    return False


def _conjuncts(e):
    if e.k == 'Bin' and e.op == 'and':
        return _conjuncts(e.l) + _conjuncts(e.r)
    return [e]


def _src(e):
    """Short source text of an expression, for messages."""
    k = e.k
    if k == 'Name':
        return e.name
    if k == 'Int':
        return str(e.v)
    if k == 'Str':
        return '"' + e.v[:12] + ('…' if len(e.v) > 12 else '') + '"'
    if k == 'Bool':
        return 'true' if e.v else 'false'
    if k == 'Field':
        return _src(e.e) + '.' + e.name
    if k == 'Index':
        return f"{_src(e.e)}[{_src(e.i)}]"
    if k == 'Call':
        return f"{e.name}(" + ', '.join(_src(a) for a in e.args) + ")"
    if k == 'Bin':
        par = lambda x: f"({_src(x)})" if x.k == 'Bin' else _src(x)
        return f"{par(e.l)} {e.op} {par(e.r)}"
    if k == 'Un':
        return ('not ' if e.op == 'not' else '-') + _src(e.e)
    if k == 'Method':
        return f"{_src(e.e)}.{e.name}(…)"
    return '…'


def prove(ck, only=None, budget=None):
    """Returns a Prover with .obs (obligations with status), .loop_info, .empty_gives — or None if Z3 is missing."""
    if z3 is None:
        return None
    p = Prover(ck)
    p.run(only, budget)
    return p
