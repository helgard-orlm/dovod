# Where Dovod can be wrong

Dovod asks you to believe its ledger instead of reading the code. This page is what that belief rests on.

## What is trusted

Nothing checks these; a bug here can make a wrong program look right.

- **The checker and the translator to C** (`check.py`, `cgen.py`). Proofs are about the Dovod source, not about
  the C or the machine code: a wrong translation is not noticed by a proof. Examples do run the real thing.
- **The C runtime** (`rt_pre.h`, `rt_post.h`) and **the C compiler**.
- **The prover** (`prove.py`) **and Z3.** There is no proof certificate to recheck. The prover is fuzzed (below), not proved.
- **The native code of modules.** An `extern` function is believed to do what its signature and effects say.
- **The store of earlier verdicts** (`~/.cache/dovod/cache.db`). Whoever can write to it can make a claim look
  proved. For a verdict that must stand on its own (another author's program, a release) run with `DOVOD_CACHE=0`.
- **You**, for every `assume`. `dovod trust` lists each one and everything that depends on it.

If the prover is wrong, the program still stops at the run-time check instead of going on with bad data: `proved`
removes no check. So a prover bug costs a false promise, not silent damage.

## What `proved` does not say

- That the contract is what you meant. `give out >= 0` is proved for a function that always returns 0.
- Anything about Float: division by zero, NaN, rounding. Float claims stay open.
- That a Map key exists (`m[k]`), or what a Map holds.
- What a loop did to the contents of a Text or List. Its length is followed, its elements are forgotten.
- What an example of a function with effects shows about the real world. It ran against files and a clock in memory:
  no permissions, no folders, no half-written file, no other program, and time stands still.
- Int overflow: counted apart, see `dovod prove FILE --total`.

## What `total` does not say

- That memory or stack is enough, or how long it takes: a total function may still run for years.
- Anything about functions with effects. Only pure functions can be total.
- That the function is right: only that it returns, and that its `give` holds.

## Known gaps

- Assumptions are tracked through all syntactic calls. Even a branch that never runs may appear as a dependency.
- `self-checked` examples have the same author as the code. A misread task passes them. Use `--witness`.
- The time limit (15 s in `check`, 60 s in `prove`) leaves claims "not tried" in large programs. They are never
  counted as proved, but the numbers can differ between a fast and a slow computer.
- `need` and `give` are code too: one that traps (`need xs[0] > 0` on an empty list) is reported by `--total` only.
- A counterexample may be real and still shown as `open`, when the run stops earlier for another reason.
- Which of two failing operands of one operation traps first (`max(xs[1], xs[0])`) is not fixed. Effects always run left to right.

## How the prover is tested

- `tests/prove/*.dv`: functions with known outcomes, wrong ones included.
- `tests/fuzz/fuzz_prove.py`: random programs; everything called proved or total is run on boundary inputs.
  A trap there is a lie. While 0.7 was written it found three mistakes in the new prover; all are fixed.
- `tests/fuzz/fuzz_cache.py`: edits programs at random and compares every remembered verdict with a fresh one.
  With `--break` the store ignores one kind of change (a contract, a helper's body, a constant, a type); the
  comparison has to notice each.
- `tests/fuzz/sabotage.py`: breaks the prover in six known ways, including letting a result bound escape its branch. The fuzzer has to notice each.

Fuzzing finds lies, it does not show there are none.
