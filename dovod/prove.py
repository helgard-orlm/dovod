"""Dovod: proofs beyond examples (optional; needs the Z3 solver: `apt install python3-z3` / `pip install z3-solver`).

Examples check a function at a few points. This module tries to show, for EVERY input, that
  * each `give` holds when the function returns,
  * each callee's `need` holds at every call site,
  * no run-time trap fires: division by zero, an index / `byte` / `slice` out of range, `pop` on an
    empty list, `from_byte` outside 0..255, and a `trap(...)` that is meant to be unreachable,
  * every `while` loop of a pure function ends (a measure that shrinks on each pass).

How (so the claims stay honest):
  * Int is a mathematical integer. That is exact for Dovod because Int overflow traps: a run that
    gets past an operation computed exactly. That an operation cannot overflow is a claim of its own
    (kind `overflow`), counted apart: most code adds numbers nobody bounded.
  * A Text / List is a length plus contents (class Cont): what was written, pushed, joined or sliced is
    read back exactly; anything else is an unknown element. A Map is known only by its size.
  * A check that passed is known afterwards: past `xs[i]`, i was in range; past `a + b`, the sum fits.
  * `total` = nothing can trap and every loop ends, for every input the `need` allows (see totals()).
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
import hashlib
import itertools
import os
import time

from . import cache as store, syntax
from .syntax import text_literal

try:
    import z3
except ImportError:          # the prover is optional
    z3 = None

I64 = 2 ** 63
TIMEOUT_MS = 2000
REST_BUDGET = 5.0        # seconds past the deadline for the claims that only `overflow` / `total` count
QUICK_MS, FULL_MS = 100, 600     # per claim, in the two rounds of check_all
INVARIANT_MS = 400       # per guessed loop invariant: there are dozens, and the true ones are easy
PROBES = 16              # uncertain divisions worth running, per function and per program
CONT_MAX = 120           # parts of a Text/List remembered; past it the contents are forgotten


class Sym:
    """A symbolic value. kind: int, bool, coll (Text/List/Map: length only), opt, rec, enum, opaque."""
    __slots__ = ('kind', 'z', 'fields', 'tag', 'some', 'val', 'ty', 'variant', 'cont', 'payload', 'inp')

    def __init__(self, kind, ty, z=None, fields=None, tag=None, some=None, val=None, variant=None, cont=None,
                 inp=False):
        self.kind, self.ty, self.z, self.fields, self.tag = kind, ty, z, fields, tag
        self.some, self.val, self.variant, self.cont = some, val, variant, cont
        self.payload, self.inp = None, inp


class Cont:
    """The contents of a Text or List, as the steps that made them; Prover.read answers "what is at j".
      base  (name, elem, args)  unknown contents: element j is the unknown name(args…, j)
      lit   [Sym]               a literal
      store (cont, i, Sym)      the same with element i replaced (a push stores at the old length)
      cat   (a, len a, b)       a + b
      shift (cont, from)        a slice
      ite   [(cond, cont)]      one of several, the last is the default
    Only positions inside the length mean anything; what is read outside is an arbitrary value."""
    __slots__ = ('op', 'a', 'size', 'memo', 'spare')

    def __init__(self, op, *a, size=1):
        self.op, self.a, self.size, self.memo, self.spare = op, a, size, {}, None


class Ob:
    """One proof obligation."""

    def __init__(self, fn, kind, node, what):
        self.fn, self.kind, self.node, self.what = fn, kind, node, what
        self.status, self.model, self.exact = None, None, False
        self.other_trap = self.clause = None
        self.trivial, self.args, self.confirmed = False, None, None
        self.candidate = None
        self.hidden = []
        self.contract = False        # inside a `need` / `give`: counted only for `total`

    def to_dict(self):
        return {'fn': self.fn, 'kind': self.kind, 'line': self.node.line, 'col': self.node.col,
                'what': self.what, 'status': self.status, 'input': self.model}


class Path:
    """Path condition + liveness for symbolic execution."""

    def __init__(self, conds, alive=True):
        self.conds, self.alive, self._here = conds, alive, None

    def here(self):
        if self._here is None:
            self._here = z3.And(*self.conds) if self.conds else z3.BoolVal(True)
        return self._here

    def plus(self, c):
        return Path(self.conds + [c], self.alive)


class Prover:
    """The proof of ONE function. It shares nothing with the proofs of the others, so its result depends only on
    what it read of the program (self.ck is a store.Reads, which keeps the list)."""

    def __init__(self, ck):
        self.ck = ck
        self.late = False            # the time limit cut something short: the result is not final
        self.gave_up = False         # the solver answered "unknown" somewhere: more time may settle it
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
        self.expanding_needs = set()
        self.force_quiet = False     # a hypothetical evaluation: add no facts
        self.inline_ok = {}
        self.inline_memo = {}
        self.passed = set()          # indexes of facts "this run-time check passed" (tried second)
        self.ordered = set()         # indexes of facts that hold only once some earlier check has passed
        self.hidden = []             # ranges of them that the part being evaluated must not lean on (see parts)
        self.strong = set()          # those of them that are not about overflow (see solve)
        self.in_contract = False
        self.gaps = []               # (fn, node, why): a place that may trap and is not modelled
        self.calls = {}              # fn -> user functions it calls
        self.input_terms = []        # (z3 term, 'byte' | 'len') of the inputs: to find readable counterexamples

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
                self.input_terms.append((z, 'len'))
            return Sym('coll', ty, z=z, cont=self.base(ty, n + '.at', inp=inp))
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
            return Sym('enum', ty, tag=t, fields={}, inp=inp)
        return Sym('opaque', ty)

    # ---------- contents of Text / List
    def base(self, ty, name, args=(), inp=False):
        el = elem_type(ty)
        return None if el is None else Cont('base', name, el, tuple(args), inp)

    def leaf(self, ty, name, args, inp):
        """The unknown value of type ty that depends on args (the positions it was read at)."""
        def f(suffix, sort):
            if inp:
                self.inputs.add(name + suffix)
            return z3.Function(name + suffix, *[z3.IntSort()] * len(args), sort)(*args)
        if ty in ('Int', BYTE):
            z = f('', z3.IntSort())
            self.facts.append(z3.And(z >= 0, z <= 255) if ty == BYTE else z3.And(z >= -I64, z < I64))
            if inp and ty == BYTE:
                self.input_terms.append((z, 'byte'))
            return Sym('int', 'Int', z=z)
        if ty == 'Bool':
            return Sym('bool', ty, z=f('', z3.BoolSort()))
        if ty == 'Text' or (isinstance(ty, tuple) and ty[0] in ('List', 'Map')):
            z = f('.len', z3.IntSort())
            self.facts.append(z3.And(z >= 0, z < 2 ** 62))
            if inp:
                self.input_terms.append((z, 'len'))
            return Sym('coll', ty, z=z, cont=self.base(ty, name + '.at', args, inp))
        if isinstance(ty, tuple) and ty[0] == 'Opt':
            return Sym('opt', ty, some=f('.some', z3.BoolSort()), val=self.leaf(ty[1], name + '.v', args, inp))
        if isinstance(ty, str) and ty in self.ck.records:
            return Sym('rec', ty, fields={g: self.leaf(t, name + '.' + g, args, inp) for g, t in self.ck.records[ty]})
        if isinstance(ty, str) and ty in self.ck.enums:
            t = f('.tag', z3.IntSort())
            self.facts.append(z3.And(t >= 0, t < len(self.ck.enums[ty])))
            return Sym('enum', ty, tag=t, fields={})
        return Sym('opaque', ty)

    def contents(self, s):
        if s.cont is None:
            s.cont = self.base(s.ty, f"c#{next(self.counter)}")
        return s.cont

    def coll(self, ty, z, cont):
        """A Text / List of length z; contents made of too many parts are forgotten."""
        if cont is not None and cont.size > CONT_MAX:
            cont = None
        return Sym('coll', ty, z=z, cont=cont)

    def read(self, c, j):
        """Element j of contents c."""
        k = j.get_id()
        hit = c.memo.get(k)
        if hit is not None:
            return hit[0]
        op, a = c.op, c.a
        if op == 'base':
            r = self.leaf(a[1], a[0], a[2] + (j,), a[3])
        elif op == 'lit':
            items = a[0]
            if z3.is_int_value(j) and 0 <= j.as_long() < len(items):
                r = items[j.as_long()]
            elif 0 < len(items) <= 32 and not z3.is_int_value(j):
                r = self.join_vals([(j == i, x) for i, x in enumerate(items)])
            else:
                if c.spare is None:
                    c.spare = Cont('base', f"c#{next(self.counter)}", a[1], (), False)
                r = self.read(c.spare, j)
        elif op == 'store':
            same = z3.simplify(j == a[1])
            if z3.is_true(same):
                r = a[2]
            elif z3.is_false(same):
                r = self.read(a[0], j)
            else:
                r = self.join_vals([(same, a[2]), (z3.BoolVal(True), self.read(a[0], j))])
        elif op == 'cat':
            first = z3.simplify(j < a[1])
            if z3.is_true(first):
                r = self.read(a[0], j)
            elif z3.is_false(first):
                r = self.read(a[2], z3.simplify(j - a[1]))
            else:
                r = self.join_vals([(first, self.read(a[0], j)),
                                    (z3.BoolVal(True), self.read(a[2], z3.simplify(j - a[1])))])
        elif op == 'shift':
            r = self.read(a[0], z3.simplify(j + a[1]))
        else:
            r = self.join_vals([(cd, self.read(x, j)) for cd, x in a[0]])
        c.memo[k] = (r, j)            # j is kept alive: its id stays unique
        return r

    def same_contents(self, a, b):
        """Equality of two Texts / Lists. Of two different values of one length, some position differs:
        call it k. So "equal" is exactly "same length, and the same at k" — with k an unknown. The
        first and the last position are named too, so that an equality that is KNOWN says something."""
        ca, cb = self.contents(a), self.contents(b)
        if ca is None or cb is None:
            return z3.And(a.z == b.z, self.unknown_bool())
        n = a.z if z3.is_int_value(a.z) else b.z
        small = ca.size + cb.size <= 40
        if z3.is_int_value(n) and n.as_long() <= 24 and small:
            at = [z3.IntVal(i) for i in range(n.as_long())]
            return z3.And(a.z == b.z, *[self.equal(self.read(ca, j), self.read(cb, j)) for j in at])
        if ca is cb and not self.has_float(a.ty):
            return a.z == b.z
        if not small:
            return z3.And(a.z == b.z, self.unknown_bool())
        k = self.fresh('Int', 'differs').z
        parts = [z3.Implies(z3.And(j >= 0, j < a.z), self.equal(self.read(ca, j), self.read(cb, j)))
                 for j in (k, z3.IntVal(0), z3.simplify(a.z - 1))]
        return z3.And(a.z == b.z, *parts)

    def has_float(self, ty, seen=()):
        """NaN != NaN: a value with a Float inside need not equal itself."""
        if ty == 'Float':
            return True
        if isinstance(ty, tuple):
            return any(self.has_float(x, seen) for x in ty[1:])
        if ty in seen:
            return False
        if ty in self.ck.records:
            return any(self.has_float(t, seen + (ty,)) for _, t in self.ck.records[ty])
        if ty in self.ck.enums:
            return any(self.has_float(t, seen + (ty,)) for _, fs in self.ck.enums[ty] for _, t in fs)
        return False

    def payload(self, v, vname, fname, fty):
        """Field fname of enum value v, when v is the variant vname: the same unknown every time."""
        if v.kind != 'enum':
            return self.fresh(fty, fname)
        if v.variant == vname and fname in v.fields:
            return v.fields[fname]
        if v.payload is None:
            v.payload = {}
        if (vname, fname) not in v.payload:
            v.payload[vname, fname] = self.fresh(fty, fname, inp=v.inp)
        return v.payload[vname, fname]

    def unknown_bool(self):
        return self.fresh('Bool', 'b').z

    # ---------- obligations
    def need_ob(self, path, goal, kind, node, what, clause=None):
        if not path.alive:
            return
        ob = Ob(self.fn, kind, node, what)
        ob.clause = clause
        ob.contract = self.in_contract
        ob.hidden = [r for r in self.hidden if r[0] < r[1]]
        ob.formula = (list(path.conds), goal, len(self.facts))   # only the facts known before it
        self.obs.append(ob)

    def check(self, path, goal, kind, node, what, quiet=False):
        """A run-time check: claim that it passes, then know that it did (past it, it held)."""
        if quiet or self.force_quiet or not path.alive:
            return
        self.need_ob(path, goal, kind, node, what)
        if not self.in_contract:
            if kind != 'overflow':
                self.strong.add(len(self.facts))
            self.know(path, goal)

    def local_fact(self, path, goal):
        """A relation to operands holds only where those operands were evaluated."""
        self.ordered.add(len(self.facts))  # sibling operands may run first
        self.facts.append(z3.Implies(path.here(), goal))

    def know(self, path, goal):
        self.passed.add(len(self.facts))
        self.ordered.add(len(self.facts))
        self.facts.append(z3.Implies(path.here(), goal))

    def fits(self, z, e, path, quiet):
        """Int arithmetic: the result fits 64 bits, or the program traps here."""
        if not (quiet or self.force_quiet):
            goal = z3.And(z >= -I64, z < I64)
            if not z3.is_true(z3.simplify(goal)):
                self.check(path, goal, 'overflow', e, f"`{_src(e)}` fits in Int")
        return Sym('int', 'Int', z=z)

    def gap(self, node, why, quiet=False):
        """This place may trap and the prover does not model it: the function is not `total`."""
        self.gaps.append((self.fn, node, why))

    def contract(self, e, env, path):
        """A `need` / `give` runs too: what can trap inside it counts for `total` only."""
        saved, self.in_contract = self.in_contract, True
        try:
            return self.cond(e, env, path)
        finally:
            self.in_contract = saved

    def parts(self, es, env, path, quiet):
        """The operands of one operation. Which of two pure operands runs first is not fixed (C), so a
        check inside one of them may not lean on the checks of another."""
        start, out = len(self.facts), []
        for e in es:
            self.hidden.append((start, len(self.facts)))
            out.append(self.expr(e, env, path, quiet))
            self.hidden.pop()
        return out

    def relevant(self, names, nfacts, passed=True, hidden=()):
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
                if i < nfacts and i not in idx and (passed or i not in self.passed) \
                        and not (hidden and i in self.ordered and any(a <= i < b for a, b in hidden)):
                    idx.add(i)
                    for w in self.fact_vars[i]:
                        if w not in seen:
                            seen.add(w)
                            todo.append(w)
        return [self.facts[i] for i in sorted(idx)]

    def solve(self, conds, goal, nfacts=None, full=False, ms=TIMEOUT_MS, hidden=()):
        """full: also use "the checks before this one passed". If that is too much for the solver, try
        without them; fewer assumptions can only fail to prove."""
        names = set()
        for c in list(conds) + [goal]:
            names |= _free_names(c)
        nf = len(self.facts) if nfacts is None else nfacts
        exact = names <= self.inputs
        known = None
        for passed in ((True, False) if full else (False,)):
            facts = self.relevant(names, nf, passed, hidden)
            if known == len(facts):
                break                                  # nothing new to try
            known = len(facts)
            s = z3.Solver()
            s.set('timeout', ms)
            s.add(*facts)
            s.add(*conds)
            s.add(z3.Not(goal))
            r = s.check()
            if r == z3.unsat:
                return 'proved', None, False
            if r == z3.sat:
                break
        if r == z3.unknown:
            self.gave_up = True
            return 'open', None, False
        m = s.model()
        if exact:                                      # a readable input, if there is one: short, printable
            mine = [(x, k) for x, k in self.input_terms if _free_names(x) <= names]
            s.add(*[z3.And(x >= 32, x <= 126) if k == 'byte' else x <= 40 for x, k in mine])
            if mine and s.check() == z3.sat:
                m = s.model()
        if exact and full and self.undecided(m, names, nf):
            exact = False
        return ('refuted' if exact else 'open'), m, exact

    def undecided(self, m, names, nf):
        """On this input some earlier check runs whose outcome the prover does not know (it depends on a
        loop, parse_int…): the run may stop there, so this is not a counterexample yet."""
        self.relevant(names, nf)
        for i in self.strong:
            if i < nf and not self.fact_vars[i] <= self.inputs:
                here = self.facts[i].arg(0)
                if _free_names(here) <= self.inputs and z3.is_true(m.eval(here, model_completion=True)):
                    return True
        return False

    def claims(self, extra):
        """extra: `overflow` and what only `total` counts; otherwise the claims proper."""
        return [o for o in self.obs if (o.contract or o.kind == 'overflow') == extra]

    def quick(self, extra):
        """First round: a quick try at each claim."""
        limit = None if self.deadline is None else self.deadline + REST_BUDGET
        for ob in self.claims(extra):
            conds, goal, nf = ob.formula
            ob.trivial = z3.is_true(z3.simplify(goal))
            late = limit is not None and time.time() > limit
            if ob.trivial or not late and self.solve(_plain(conds), goal, nf, ms=QUICK_MS, hidden=ob.hidden)[0] == 'proved':
                ob.status = 'proved'

    def thorough(self, extra):
        """Second round: the full effort for what is left."""
        limit = None if self.deadline is None else self.deadline + (REST_BUDGET if extra else 0)
        for ob in self.claims(extra):
            if ob.status is not None:
                continue
            if limit is not None and time.time() > limit:
                ob.status = 'skipped'
                self.late = True
                continue
            conds, goal, nf = ob.formula
            ob.status, m, ob.exact = self.solve(conds, goal, nf, full=True, ms=FULL_MS, hidden=ob.hidden)
            if ob.status == 'refuted':
                ob.args = self.literals(m, ob.fn)
                ob.model = self.describe(m, ob.fn)
            elif m is not None and self.probes_left and ob.kind == 'div' and not ob.contract:
                # The path may depend on a loop while the divisor is fixed
                # by inputs. Only a matching trap can confirm this guess.
                names = _free_names(goal)
                if names and names <= self.inputs:
                    ob.args = self.literals(m, ob.fn)
                    if ob.args is not None:
                        ob.candidate = self.describe(m, ob.fn)
                        self.probes_left -= 1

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
            if not -I64 <= v < I64:
                v = 0                  # an element no claim looks at: any value will do
            return '(-9223372036854775807 - 1)' if v == -I64 else str(v)
        if s.kind == 'bool':
            return 'true' if z3.is_true(m.eval(s.z, model_completion=True)) else 'false'
        if s.kind == 'coll':
            n = m.eval(s.z, model_completion=True).as_long()
            if n > 4096:
                return None
            c = self.contents(s)
            if ty == 'Text':
                # Preserve observed bytes even far past the start of the input.
                bs = bytearray(b'x' * n)
                # xs[i] may be reconstructed at xs[0] when i=0.
                if depth:
                    for j in range(min(n, 64)):
                        self.read(c, z3.IntVal(j))
                for value, at in c.memo.values():
                    i = m.eval(at, model_completion=True).as_long()
                    if 0 <= i < n:
                        b = m.eval(value.z, model_completion=True).as_long()
                        if 0 <= b <= 255:
                            bs[i] = b
                return _text_expr(bs)
            if isinstance(ty, tuple) and ty[0] == 'List':
                out = []
                for i in range(n):
                    el = self.lit(m, self.read(c, z3.IntVal(i)), ty[1], depth + 1) if i < 64 else \
                        self.default_lit(ty[1], depth + 1)
                    if el is None:
                        return None
                    out.append(el)
                return '[' + ', '.join(out) + ']'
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
            if not 0 <= idx < len(self.ck.enums[ty]):
                idx = 0
            vname, fields = self.ck.enums[ty][idx]
            if not fields:
                return vname
            parts = []
            for f, t in fields:
                known = (s.payload or {}).get((vname, f))
                v = self.default_lit(t, depth + 1) if known is None else self.lit(m, known, t, depth + 1)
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
            v = self.lit(m, s, s.ty)
            if v is not None and len(v) <= 60:
                return v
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
    def walk(self, f, deadline=None):
        """Run the function on unknown inputs: collects its claims, still without verdicts."""
        self.deadline = deadline
        self.probes_left = PROBES
        self.fn = f.name
        n = f.node
        env, syms = {}, []
        for pn, pt in f.params:
            s = self.fresh(pt, pn, inp=True)
            env[pn] = s
            syms.append((pn, s))
        self.param_syms = {f.name: syms}
        path = Path([])
        self.cur_fn = f
        self.pure = not f.uses and f.name != "main"
        for e in n.needs:
            self.contract(e, env, path)          # what can trap in the need itself: for `total`
            mark = len(self.obs)                 # the need ran without trapping, or the body never starts
            c = self.cond(e, env, path)
            del self.obs[mark:]
            path = path.plus(c)
        self.empty_give_check(f, env, path)
        self.calls.setdefault(f.name, set())
        self.block(n.body, env, path, loop=None)

    def verdicts(self):
        """One claim per place (an assignment `xs[i].x = v` reads and writes the same place)
        and a `give` is run at every `return`: the worst verdict is the verdict of the place."""
        seen, rank = {}, ('proved', 'skipped', 'open', 'refuted')
        for ob in self.obs:
            k = (ob.fn, ob.kind, ob.node.line, ob.node.col, ob.what, ob.contract)
            if k not in seen or rank.index(ob.status) > rank.index(seen[k].status):
                seen[k] = ob
        return list(seen.values())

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
            vals = [self.expr(a, env, path) for a in c.args]
            if cur.kind != 'coll':
                self.gap(c, f"`.{c.name}` on a value the prover does not follow")
                return env, path
            if c.name == 'push':
                old = self.contents(cur)
                nv = self.coll(cur.ty, cur.z + 1, old and Cont('store', old, cur.z, vals[0], size=old.size + 1))
            elif c.name == 'pop':
                self.check(path, cur.z > 0, 'pop', c, f"`{_src(c.e)}` is not empty here (`.pop()`)")
                nv = self.coll(cur.ty, cur.z - 1, self.contents(cur))
            elif c.name == 'remove':
                n = self.fresh(cur.ty, 'rm')
                self.local_fact(path, z3.And(n.z <= cur.z, n.z >= cur.z - 1))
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
                    if not self.in_contract:
                        self.contract(g, e2, path)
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
                if i.kind != 'int':
                    self.gap(target, 'an index the prover does not follow')
                    return self.assign(target.e, Sym('coll', base.ty, z=base.z), env, path)
                self.check(path, z3.And(i.z >= 0, i.z < base.z), 'index', target,
                           f"`{_src(target)}`: the index is inside the list")
                old = self.contents(base)
                return self.assign(target.e, self.coll(base.ty, base.z, old and Cont('store', old, i.z, v, size=old.size + 1)),
                                   env, path)
            if base.kind == 'coll':           # a Map: set adds or replaces
                n = self.fresh(base.ty, 'mset')
                self.local_fact(path, z3.And(n.z >= base.z, n.z <= base.z + 1, n.z >= 1))
                return self.assign(target.e, n, env, path)
        self.gap(target, 'an assignment the prover does not follow')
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
            if k != 'coll' or elem_type(first.ty) is None:
                return Sym(k, first.ty, z=z)
            cs = [(c, self.contents(v)) for c, v in vals]
            one = all(x is cs[0][1] for _, x in cs)
            return self.coll(first.ty, z, cs[0][1] if one else Cont('ite', cs, size=sum(x.size for _, x in cs)))
        if k == 'enum' and all(v.kind == 'enum' for _, v in vals):
            tag = vals[-1][1].tag
            for c, v in reversed(vals[:-1]):
                tag = z3.If(c, v.tag, tag)
            out = Sym('enum', first.ty, tag=tag, fields={})
            if first.variant and all(v.variant == first.variant for _, v in vals):
                out.variant = first.variant
                out.fields = {f: self.join_vals([(c, v.fields[f]) for c, v in vals]) for f in first.fields}
            return out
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
                    for b in pat.binds:
                        e2[b] = self.payload(v, pat.name, b, ft[b])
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
            return self.equal(v, self.text(lit.v))
        return self.unknown_bool()

    def loop(self, s, env, path):
        """A loop: guess invariants (Houdini: keep the candidates that hold on entry and survive one
        pass of the body), then run the body once on an arbitrary pass that satisfies them."""
        changed = set()
        _mutated(s.body, changed)
        changed = {n for n in changed if n in env}
        a0 = b0 = col = None
        if s.k == 'ForRange':               # the bounds / the list are computed once, before the loop
            a0, b0 = self.expr(s.a, env, path), self.expr(s.b, env, path)
            count = s.name
        elif s.k == 'ForIn':                # for x in xs: x is xs[j], and the hidden j counts 0..len(xs)
            col = self.expr(s.e, env, path)
            count = f"#{s.name}:{s.line}:{s.col}"
            if col.kind == 'coll':
                a0, b0 = Sym('int', 'Int', z=z3.IntVal(0)), Sym('int', 'Int', z=col.z)
        if a0 is None or a0.kind != 'int' or b0.kind != 'int':
            a0 = b0 = None
            if s.k != 'While':
                self.gap(s, 'a loop over a value the prover does not follow')
        bounds = None if a0 is None else (count, a0, b0, col)
        cands = self.inv_candidates(s, env, changed, bounds)
        entry = dict(env)
        if bounds:
            entry[count] = a0           # at the first check of a `for i in a..b`, i is a
        cands = self.surviving(cands, [(entry, path)]) if path.alive else cands
        late = self.deadline is not None and time.time() > self.deadline
        self.late |= late
        for _ in range(0 if late else 8):       # out of time: no invariants, the rest stays sound
            mark = (len(self.obs), len(self.loop_info))
            h, inner, info, ends = self.loop_pass(s, env, path, changed, cands, bounds)
            del self.obs[mark[0]:]
            del self.loop_info[mark[1]:]
            keep = self.surviving(cands, ends)
            if len(keep) == len(cands):
                break
            cands = keep
        else:
            cands = []
        h, inner, info, ends = self.loop_pass(s, env, path, changed, cands, bounds)
        if s.k == 'While' and self.pure:
            self.termination(s, h, inner, ends)
        # after the loop: new unknowns that satisfy the invariants (if no `break` jumped out mid-pass);
        # for `while` the condition is then false
        after = Path(path.conds, path.alive)
        out = dict(env)
        for n in changed:
            out[n] = self.fresh(out[n].ty, n + '@after')
        at_end = dict(out)
        if bounds:
            at_end[count] = Sym('int', 'Int', z=z3.If(a0.z >= b0.z, a0.z, b0.z))   # i after the last pass
        if not info['exits']:
            for _, f in cands:
                c = f(at_end)
                if c is not None:
                    after = after.plus(c)
            if s.k == 'While':
                after = after.plus(z3.Not(self.cond(s.cond, out, after, quiet=True)))
        else:
            post = self.surviving(cands, [(e, p) for e, p in info['exits'] if p.alive])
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
            conds = _plain(p.conds)
            names = set()
            for x in conds + [g for _, g in goals if g is not None]:
                names |= _free_names(x)
            s = z3.Solver()
            s.set('timeout', INVARIANT_MS)
            s.add(*self.relevant(names, len(self.facts), passed=False))
            s.add(*conds)
            left = [(c, g) for c, g in goals if g is not None]
            nxt = []
            while left:                    # all at once; a model shows which of them fail
                s.push()
                s.add(z3.Not(z3.And(*[g for _, g in left])))
                r = s.check()
                self.gave_up |= r == z3.unknown
                if r == z3.unsat:
                    s.pop()
                    nxt = left
                    break
                m = s.model() if r == z3.sat else None
                s.pop()
                ok = [x for x in left if not z3.is_false(m.eval(x[1], model_completion=True))] if m is not None else left
                if len(ok) == len(left):   # no help from a model: one by one, not for long
                    s.set('timeout', 100)
                    stop = time.time() + 1
                    for x in left:
                        if self.nearby(conds, x[1]):
                            nxt.append(x)
                            continue
                        if time.time() > stop:
                            self.gave_up = True
                            continue
                        s.push()
                        s.add(z3.Not(x[1]))
                        if s.check() == z3.unsat:
                            nxt.append(x)
                        s.pop()
                    break
                left = ok
            kept = [c for c, _ in nxt]
            joined = _plain(p.conds, joins=True)
            if len(joined) > len(conds):       # branches met: what they did to the lengths may settle the rest
                kept += [c for c, g in goals if g is not None and c not in kept and self.nearby(joined, _blur(g))]
            alive = [c for c in alive if c in kept]
        return alive

    def nearby(self, conds, goal):
        """Does the goal follow from the conditions that share an unknown with it, and nothing else? Cheap, and
        a hard condition elsewhere (`i * i`) cannot get in the way. Fewer assumptions never prove too much."""
        names = _free_names(goal)
        s = z3.Solver()
        s.set('timeout', 50)
        s.add(*[c for c in conds if _free_names(c) & names])
        s.add(z3.Not(goal))
        return s.check() == z3.unsat

    def loop_pass(self, s, env, path, changed, cands, bounds):
        h = dict(env)
        for n in changed:
            h[n] = self.fresh(h[n].ty, n + '@loop')
        inner = path
        info = {'exits': [], 'conts': []}
        if bounds:                       # the counter first: invariants may speak about it
            count, a, b, col = bounds
            i = self.fresh('Int', s.name + '@i')
            h[count] = i
            inner = inner.plus(z3.And(i.z >= a.z, i.z < b.z))
            if col is not None:
                c = self.contents(col)
                h[s.name] = self.read(c, i.z) if c is not None else self.fresh(s.elem, s.name + '@x')
        elif s.k == 'ForRange':
            h[s.name] = self.fresh('Int', s.name + '@i')
        elif s.k == 'ForIn':
            h[s.name] = self.fresh(s.elem, s.name + '@x')
        for _, f in cands:
            c = f(h)
            if c is not None:
                inner = inner.plus(c)
        if s.k == 'While':
            inner = inner.plus(self.cond(s.cond, h, inner))
        end_env, end_path = self.block(s.body, dict(h), inner, info)
        ends = [(end_env, end_path)] + [x for x in info['conts']]
        ends = [(e, p) for e, p in ends if p.alive]
        if bounds:                     # the next check of the loop sees i + 1
            nxt = Sym('int', 'Int', z=h[count].z + 1)
            ends = [({**e, count: nxt}, p) for e, p in ends]
        return h, inner, info, ends

    def inv_candidates(self, s, env, changed, bounds):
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
        if bounds:
            count, av, _, _ = bounds
            for n in ints:
                v0, v = env[n].z, val(n)
                mk(f"{n} steps with {s.name}", lambda st, v=v, v0=v0, a=av.z: v(st) - v0 == st[count].z - a)
                mk(f"{n} grows at most with {s.name}", lambda st, v=v, v0=v0, a=av.z: v(st) - v0 <= st[count].z - a)
                mk(f"{n} grows at least with {s.name}", lambda st, v=v, v0=v0, a=av.z: v(st) - v0 >= st[count].z - a)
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
        return out[:90]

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
        if k == 'Float':
            return Sym('opaque', 'Float')
        if k == 'Str':
            return self.text(e.v)
        if k == 'Name':
            if e.name in env:
                return env[e.name]
            c = self.ck.consts.get(e.name)
            if c is not None and c.ty == 'Int':
                return Sym('int', 'Int', z=z3.IntVal(c.value))
            if c is not None and c.ty == 'Bool':
                return Sym('bool', 'Bool', z=z3.BoolVal(c.value))
            if c is not None and c.ty == 'Text':
                return self.text(c.value)
            return self.fresh(ty, e.name)
        if k == 'NoneLit':
            inner = ty[1] if isinstance(ty, tuple) else 'Int'
            return Sym('opt', ty, some=z3.BoolVal(False), val=self.fresh(inner, 'nonev'))
        if k == 'Some':
            return Sym('opt', ty, some=z3.BoolVal(True), val=self.expr(e.e, env, path, quiet))
        if k == 'ListLit':
            items = self.parts(e.items, env, path, quiet)
            return self.coll(ty, z3.IntVal(len(items)), Cont('lit', items, elem_type(ty)))
        if k == 'MapLit':
            keys = self.parts([x for kv in e.entries for x in kv], env, path, quiet)[::2]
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
                return self.fits(-v.z, e, path, quiet)
            return self.fresh(ty, 'neg')
        if k == 'Bin':
            return self.binop(e, env, path, quiet)
        if k == 'Field':
            b = self.expr(e.e, env, path, quiet)
            if b.kind == 'rec' and e.name in b.fields:
                return b.fields[e.name]
            return self.fresh(ty, 'field')
        if k == 'Index':
            b, i = self.parts([e.e, e.i], env, path, quiet)
            if b.kind == 'coll' and isinstance(b.ty, tuple) and b.ty[0] == 'List' and i.kind == 'int':
                self.check(path, z3.And(i.z >= 0, i.z < b.z), 'index', e,
                           f"`{_src(e)}`: the index is inside the list", quiet)
                c = self.contents(b)
                if c is not None:
                    return self.read(c, i.z)
            else:
                self.gap(e, f"`{_src(e)}`: a missing Map key traps, and Map keys are not followed (`get(m, k)` does not trap)")
            return self.fresh(ty, 'elem')
        if k == 'Ctor':
            vals = dict(zip([fn for fn, _ in e.fields], self.parts([fe for _, fe in e.fields], env, path, quiet)))
            if ty in self.ck.records:
                return Sym('rec', ty, fields=vals)
            if e.name in self.ck.variants:
                _, idx, _ = self.ck.variants[e.name]
                return Sym('enum', ty, tag=z3.IntVal(idx), fields=vals, variant=e.name)
            return self.fresh(ty, 'ctor')
        if k == 'With':
            b, *vs = self.parts([e.e] + [fe for _, fe in e.fields], env, path, quiet)
            vals = dict(zip([fn for fn, _ in e.fields], vs))
            if b.kind == 'rec':
                nf = dict(b.fields)
                nf.update(vals)
                return Sym('rec', b.ty, fields=nf)
            return self.fresh(ty, 'with')
        if k == 'Call':
            return self.call(e, env, path, quiet)
        self.gap(e, 'an expression the prover does not follow')
        return self.fresh(ty, 'x')

    def text(self, v):
        bs = v.encode('utf-8')
        items = [Sym('int', 'Int', z=z3.IntVal(b)) for b in bs[:4096]]
        return Sym('coll', 'Text', z=z3.IntVal(len(bs)), cont=Cont('lit', items, BYTE) if len(bs) <= 4096 else None)

    def binop(self, e, env, path, quiet):
        op = e.op
        ty = getattr(e, 'ty', None)
        if op in ('and', 'or'):
            a = self.expr(e.l, env, path, quiet)
            ac = a.z if a.kind == 'bool' else self.unknown_bool()
            b = self.expr(e.r, env, path.plus(ac if op == 'and' else z3.Not(ac)), quiet)
            bc = b.z if b.kind == 'bool' else self.unknown_bool()
            return Sym('bool', 'Bool', z=z3.And(ac, bc) if op == 'and' else z3.Or(ac, bc))
        a, b = self.parts([e.l, e.r], env, path, quiet)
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
                return self.fits(a.z + b.z, e, path, quiet)
            if op == '-':
                return self.fits(a.z - b.z, e, path, quiet)
            if op == '*':
                return self.fits(a.z * b.z, e, path, quiet)
            if op in ('/', '%'):
                self.check(path, b.z != 0, 'div', e, f"`{_src(e)}`: the divisor is not zero", quiet)
                if op == '%':
                    return Sym('int', 'Int', z=_tmod(a.z, b.z))
                if not (quiet or (z3.is_int_value(b.z) and b.z.as_long() != -1)):     # only MIN / -1 does not fit
                    self.check(path, z3.Not(z3.And(a.z == -I64, b.z == -1)), 'overflow', e, f"`{_src(e)}` fits in Int")
                return Sym('int', 'Int', z=_tdiv(a.z, b.z))
        if op == '+' and a.kind == 'coll' and b.kind == 'coll':
            ca, cb = self.contents(a), self.contents(b)
            if ca is None or cb is None:
                return Sym('coll', ty, z=a.z + b.z)
            return self.coll(ty, a.z + b.z, Cont('cat', ca, a.z, cb, size=ca.size + cb.size))
        if op in ('/', '%') and not (e.r.k == 'Float' and e.r.v != 0):      # Floats are not modelled
            self.gap(e, f"`{_src(e)}`: a Float division by zero traps, and Floats are not followed")
        return self.fresh(ty, 'op')

    def equal(self, a, b):
        if a.kind != b.kind:
            return self.unknown_bool()
        if a.kind in ('int', 'bool'):
            return a.z == b.z
        if a is b and not self.has_float(a.ty):
            return z3.BoolVal(True)
        if a.kind == 'coll':
            # equal values have equal lengths; `t == ""` / `xs == []` is exactly "length 0"
            if z3.is_int_value(b.z) and b.z.as_long() == 0:
                return a.z == 0
            if z3.is_int_value(a.z) and a.z.as_long() == 0:
                return b.z == 0
            return self.same_contents(a, b)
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

    def inline(self, g, args, path, quiet, needs):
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
        for condition in needs:
            p = p.plus(condition)
        mark = (len(self.obs), len(self.loop_info), len(self.gaps))
        saved = (self.cur_fn, self.pure, self.force_quiet)
        self.inline_stack.append(g.name)
        self.ck.body(g.name)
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
            del self.gaps[mark[2]:]
        if not rets:
            return None
        base = len(path.conds)
        if not (quiet or self.force_quiet):
            self.strong.add(len(self.facts))
            self.know(path, z3.Or(*[z3.And(*c[base:]) if len(c) > base else z3.BoolVal(True) for c, _ in rets]))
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
        args = self.parts(e.args, env, path, quiet)
        ints = all(a.kind == 'int' for a in args)
        if name == 'len' and args and args[0].kind == 'coll':
            return Sym('int', 'Int', z=args[0].z)
        if name in ('split', 'replace') and not (e.args[1].k == 'Str' and e.args[1].v):
            z = args[1].z if args[1].kind == 'coll' else None
            if z is None:
                self.gap(e, f"`{name}` traps on an empty pattern")
            else:
                saved, self.in_contract = self.in_contract, True      # counted for `total` only
                self.check(path, z > 0, 'pattern', e, f"`{_src(e)}`: the pattern is not empty", quiet)
                self.in_contract = saved
        if name == 'trunc':
            self.gap(e, f"`{_src(e)}`: trunc of a huge Float traps, and Floats are not followed")
        if name in ('starts_with', 'ends_with') and all(a.kind == 'coll' for a in args):
            x, pre = args
            if z3.is_int_value(pre.z) and pre.z.as_long() <= 24 and self.contents(x).size <= 20:
                n = pre.z.as_long()
                at = z3.IntVal(0) if name == "starts_with" else x.z - n
                same = [self.equal(self.read(x.cont, z3.simplify(at + j)), self.read(self.contents(pre), z3.IntVal(j)))
                        for j in range(n)]
                return Sym('bool', 'Bool', z=z3.And(x.z >= n, *same))
            r = self.fresh('Bool', name)
            self.local_fact(path, z3.Implies(r.z, pre.z <= x.z))
            return r
        if name == 'abs' and ints and args:
            x = args[0].z
            if not quiet:
                self.check(path, x != -I64, 'overflow', e, f"`{_src(e)}` fits in Int")
            return Sym('int', 'Int', z=z3.If(x >= 0, x, -x))
        if name in ('min', 'max') and ints and len(args) == 2:
            x, y = args[0].z, args[1].z
            return Sym('int', 'Int', z=z3.If(x <= y, x, y) if name == 'min' else z3.If(x >= y, x, y))
        if name == 'byte' and len(args) == 2:
            t, i = args
            if t.kind == 'coll' and i.kind == 'int':
                self.check(path, z3.And(i.z >= 0, i.z < t.z), 'index', e,
                           f"`{_src(e)}`: the position is inside the text", quiet)
                return self.read(self.contents(t), i.z)
            self.gap(e, 'a position the prover does not follow')
            r = self.fresh('Int', 'byte')
            self.facts.append(z3.And(r.z >= 0, r.z <= 255))
            return r
        if name == 'slice' and len(args) == 3:
            t, i, j = args
            if t.kind == 'coll' and i.kind == 'int' and j.kind == 'int':
                self.check(path, z3.And(i.z >= 0, i.z <= j.z, j.z <= t.z), 'slice', e,
                           f"`{_src(e)}`: 0 <= from <= to <= length", quiet)
                c = self.contents(t)
                return self.coll(ty, j.z - i.z, c and Cont('shift', c, i.z, size=c.size + 1))
            self.gap(e, 'a slice the prover does not follow')
            return self.fresh(ty, 'slice')
        if name == 'from_byte' and args:
            if args[0].kind != 'int':
                self.gap(e, 'a value the prover does not follow')
                return Sym('coll', 'Text', z=z3.IntVal(1))
            self.check(path, z3.And(args[0].z >= 0, args[0].z <= 255), 'byte', e,
                       f"`{_src(e)}`: the value is in 0..255", quiet)
            return Sym('coll', 'Text', z=z3.IntVal(1), cont=Cont('lit', [args[0]], BYTE))
        if name == 'trim' and args and args[0].kind == 'coll':
            r = self.fresh('Text', 'trim')
            # A hypothetical slice (loop invariant, empty-give probe) can
            # have negative length. A fresh result must never rule out such
            # an input: the slice check itself decides whether it can run.
            length = args[0].z
            self.local_fact(path.plus(length >= 0), r.z <= length)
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
            self.local_fact(path, z3.Implies(r.some, z3.And(r.val.z >= 0, r.val.z + args[1].z <= args[0].z)))
            t, pat = args
            if z3.is_int_value(pat.z) and pat.z.as_long() <= 8 and self.contents(t).size <= 20:    # it is there
                self.local_fact(path, z3.Implies(r.some, z3.And(*[
                    self.read(t.cont, r.val.z + j).z == self.read(self.contents(pat), z3.IntVal(j)).z
                    for j in range(pat.z.as_long())])))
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
            if not self.inline_stack:
                self.calls.setdefault(self.fn, set()).add(name)
            if name in self.expanding_needs:
                self.gap(e, "recursive precondition")
                return self.fresh(ty, name)
            cenv = {pn: a for (pn, _), a in zip(g.params, args)}
            here = path.here()
            needs = []
            self.expanding_needs.add(name)
            try:
                for nd in g.node.needs:
                    if not quiet and not self.in_contract:
                        self.contract(nd, cenv, path)
                    c = self.cond(nd, cenv, path, quiet=True)
                    needs.append(c)
                    if not quiet:
                        self.need_ob(path, c, 'need', e, f"`{name}`'s `need {nd.src}` at this call", nd)
                        if self.in_contract:
                            continue
                        self.ordered.add(len(self.facts))
                        self.facts.append(z3.Implies(here, c))   # past the call, the need held (checked at run time)
            finally:
                self.expanding_needs.remove(name)
            if g.ret == 'Void':
                return Sym('opaque', 'Void')
            if self.inlinable(g):
                v = self.inline(g, args, path, quiet, needs)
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
BYTE = '#byte'          # the element type of a Text


def elem_type(ty):
    if ty == 'Text':
        return BYTE
    return ty[1] if isinstance(ty, tuple) and ty[0] == 'List' else None


def _text_expr(bs):
    """A Text can contain arbitrary bytes, including incomplete UTF-8 sequences."""
    text = bs.decode('utf-8', 'surrogateescape')
    parts, start = [], 0
    for i, ch in enumerate(text):
        if 0xdc80 <= ord(ch) <= 0xdcff:
            if i > start:
                parts.append(text_literal(text[start:i]))
            parts.append(f'from_byte({ord(ch) - 0xdc00})')
            start = i + 1
    if start < len(text) or not parts:
        parts.append(text_literal(text[start:]))
    if len(parts) > 128:
        return None  # avoid deeply nested concatenations
    return ' + '.join(parts)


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
    if z3.is_int_value(b) and b.as_long() > 0:
        return z3.If(z3.And(a < 0, a % b != 0), q + 1, q)
    return z3.If(z3.And(a < 0, a % b != 0), z3.If(b > 0, q + 1, q - 1), q)


def _tmod(a, b):
    if z3.is_int_value(b) and b.as_long() != 0:       # no product of unknowns: far easier for the solver
        n = z3.IntVal(abs(b.as_long()))
        return z3.If(z3.And(a < 0, a % n != 0), a % n - n, a % n)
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
        if x.num_args() and x.decl().kind() == z3.Z3_OP_UNINTERPRETED:      # an element of unknown contents
            acc = frozenset([x.decl().name()])
        for k in kids:
            acc = acc | _FV[k.get_id()]
        _FV[xi] = acc
        _FV_KEEP.append(x)
    return _FV[i]


_AT = {}           # id -> (term, answer); the term is kept, so its id is never given to another one


def _reads(e):
    """Does the term look at an element of unknown contents?"""
    r = _AT.get(e.get_id())
    if r is None:
        r = _AT[e.get_id()] = (e, any('.at' in n for n in _free_names(e)))
    return r[1]


def _blur(c):
    """The same condition with every element read replaced by an unknown of its own."""
    found, todo, seen = [], [c], set()
    while todo:
        x = todo.pop()
        if x.get_id() in seen or not _reads(x):
            continue
        seen.add(x.get_id())
        if z3.is_app(x) and x.decl().kind() == z3.Z3_OP_UNINTERPRETED:
            found.append((x, z3.Const(f"read#{x.get_id()}", x.sort())))
        else:
            todo += x.children()
    return z3.substitute(c, *found) if found else c


def _plain(conds, joins=False):
    """For a guess about lengths and counters: leave out what is known about the CONTENTS of Texts and
    Lists (an element read). Fewer assumptions: fewer guesses proved, same soundness.
    joins: where branches meet (`or`), forget only the reads and keep what each branch did to the lengths.
    The goal must then go through _blur too: shown for any value of a read, it holds for the real one."""
    out, todo = [], list(conds)[::-1]
    while todo:
        c = todo.pop()
        if not _reads(c):
            out.append(c)
        elif z3.is_and(c):
            todo += c.children()[::-1]
        elif joins and z3.is_or(c):
            out.append(_blur(c))
    return out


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


class Proofs:
    """The verdicts about a program, function by function. In .obs the claims, in .arith Int operations that must
    fit, in .inner what can trap inside a contract; .total: see totals()."""

    def __init__(self, ck):
        self.ck = ck
        self.obs, self.arith, self.inner = [], [], []
        self.loop_info, self.gaps, self.empty_gives, self.calls = [], [], [], {}
        self.partial = self.rest_partial = False

    def add(self, fn, obs, loops, gaps, empty_gives, calls):
        self.arith += [o for o in obs if o.kind == 'overflow' and not o.contract]
        self.inner += [o for o in obs if o.contract]
        self.obs += [o for o in obs if o.kind != 'overflow' and not o.contract]
        self.loop_info += [(fn, n, st) for n, st in loops]
        self.gaps += [(fn, n, why) for n, why in gaps]
        self.empty_gives += [(fn, g) for g in empty_gives]
        self.calls[fn] = set(calls)

    def finish(self):
        self.partial |= any(o.status == 'skipped' for o in self.obs)
        self.rest_partial |= any(o.status == 'skipped' for o in self.arith + self.inner)
        for o in [o for o in self.obs + self.arith if o.candidate is not None][PROBES:]:
            o.candidate = o.args = None          # each guess is compiled and run: a few per program
        self.total = self.totals()
        return self

    def totals(self):
        """Pure function -> what stops it from being `total` ([] = total): for every input its `need`
        allows it returns, its `give` holds and nothing traps (short of memory or stack running out)."""
        why = {}
        for name in self.calls:
            if not self.ck.fns[name].uses and name != 'main':
                why[name] = []
        for ob in self.obs + self.arith + self.inner:
            if ob.fn in why and ob.status != 'proved':
                word = {'refuted': 'fails', 'skipped': 'not tried'}.get(ob.status, 'open')
                example = f" — for {ob.fn}({ob.model})" if ob.status == 'refuted' and ob.model else ''
                why[ob.fn].append((ob.node, f"{word}: {ob.what}" + example))
        for fn, s, st in self.loop_info:
            if fn in why and st != 'ends':
                why[fn].append((s, 'this loop is not shown to end'))
        seen = set()
        for fn, node, w in self.gaps:
            if fn in why and (fn, node.line, node.col, w) not in seen:
                seen.add((fn, node.line, node.col, w))
                why[fn].append((node, w))
        for fn in why:                                 # recursion: no measure is looked for
            todo, reach = list(self.calls[fn]), set()
            while todo:
                g = todo.pop()
                if g not in reach:
                    reach.add(g)
                    todo += self.calls.get(g, ())
            if fn in reach:
                why[fn].append((self.ck.fns[fn].node, 'it calls itself: not shown to end'))
        own = {fn: list(w) for fn, w in why.items()}
        changed = True
        while changed:                                 # a caller is total only if everything it calls is
            changed = False
            for fn in why:
                for g in sorted(self.calls[fn]):
                    if g != fn and (g not in own or why[g]) and not any(n is None and x == g for n, x in why[fn]):
                        why[fn].append((None, g))
                        changed = True
        return {fn: [(n, x if n is not None else f"calls `{x}`, which is not total") for n, x in w]
                for fn, w in why.items()}


def version():
    """What besides the program decides a verdict: this prover (its source) and the solver."""
    h = hashlib.sha256(z3.get_version_string().encode())
    for f in (__file__, syntax.__file__, store.__file__):
        with open(f, 'rb') as src:
            h.update(src.read())
    return h.hexdigest()[:32]


def remembered(r, fn):
    obs = []
    for d in r['obs']:
        o = Ob(fn, d['kind'], d['node'], d['what'])
        for a in store.OB + ('clause',):
            setattr(o, a, d[a])
        obs.append(o)
    return obs, r['loops'], r['gaps'], r['empty_gives'], r['calls']


def score(obs, loops):
    return sum(o.status == 'proved' for o in obs) + sum(st == 'ends' for _, st in loops)


def prove(ck, only=None, budget=None, again=False):
    """Returns Proofs, or None if Z3 is missing. again: retry the remembered functions where the solver had given up."""
    if z3 is None:
        return None
    deadline = time.time() + budget if budget else None
    out = Proofs(ck)
    cache = store.Cache(version()) if store.ON else None
    ok = {}

    def inlinable(g):
        if g.name not in ok:
            ok[g.name] = Prover(ck).inlinable(g)
        return ok[g.name]
    if cache is not None:
        cache.begin(ck, inlinable)
    order, known, provers = [], {}, {}
    for f in ck.fns.values():
        if f.node.extern or (only is not None and f.name not in only):
            continue
        order.append(f)
        r = cache.lookup(f) if cache is not None else None
        if r is not None:
            known[f.name] = remembered(r, f.name)
            if not (again and r['gave_up']):
                continue
        if deadline is not None and time.time() > deadline:
            if r is None:
                out.partial = True
            continue
        p = provers[f.name] = Prover(store.Reads(ck))
        p.walk(f, deadline)
    # Quick tries first, so that a few hard claims cannot eat the time of many easy ones;
    # the claims before `overflow` and the `total` extras.
    for step, extra in (('quick', False), ('quick', True), ('thorough', False), ('thorough', True)):
        for p in provers.values():
            getattr(p, step)(extra)
    for f in order:
        p = provers.get(f.name)
        if p is not None:
            mine = (p.verdicts(), [(n, st) for _, n, st in p.loop_info], [(n, why) for _, n, why in p.gaps],
                    [g for _, g in p.empty_gives], p.calls[f.name])
            better = f.name not in known or score(*mine[:2]) >= score(*known[f.name][:2])
            if better:
                if cache is not None and not p.late:
                    unsettled = any(o.status == 'open' for o in mine[0]) or any(st != 'ends' for _, st in mine[1])
                    cache.store(f, p.ck, *mine, gave_up=p.gave_up and unsettled)
                known[f.name] = mine
        if f.name in known:
            out.add(f.name, *known[f.name])
    if cache is not None:
        out.cached = cache.hits
        cache.close()
    return out.finish()
