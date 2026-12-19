#!/usr/bin/env python3
"""Would fuzz_prove.py notice? Breaks the prover in one known way, then fuzzes: a lie must show up.

    python3 tests/fuzz/sabotage.py NAME [fuzz options]      NAME: one of the list below"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fuzz_prove  # noqa: E402
from dovod import prove  # noqa: E402

z3, P = prove.z3, prove.Prover


def write_lost():          # a write is not seen: the old element is read back
    read = P.read
    P.read = lambda self, c, j: read(self, c.a[0] if c.op == 'store' else c, j)


def overflow_off():          # Int operations make no claims
    P.fits = lambda self, z, e, path, quiet: prove.Sym('int', 'Int', z=z)


def slice_shift():           # a slice is read without its offset
    read = P.read
    P.read = lambda self, c, j: read(self, c.a[0] if c.op == 'shift' else c, j)


def leaky_branch():          # what a check proves in one branch is believed everywhere
    def know(self, path, goal):
        self.passed.add(len(self.facts))
        self.ordered.add(len(self.facts))
        self.facts.append(z3.Implies(z3.BoolVal(True), goal))
    P.know = know


def leaky_result():          # a result bound escapes the branch that computed it
    P.local_fact = lambda self, path, goal: self.facts.append(goal)


def stale_loop():            # a loop is believed to change nothing
    prove._mutated = lambda stmts, acc: acc


if __name__ == '__main__':
    globals()[sys.argv.pop(1)]()
    sys.exit(fuzz_prove.main())
