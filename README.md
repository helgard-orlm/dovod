# Dovod

**A small compiled language designed for AI agents to write — and for humans to trust without reading the code.**

*Dovod* (Russian «довод») means *an argument, a piece of evidence*. In Dovod, code carries its evidence:

- a pure function **does not compile** without examples (`ex`) — or an explicit `assume "why"`;
- an example must be able to fail: each one is re-run against two mutants of its function's result, and an example that still passes (`ex f(2) == f(2)`) is rejected; all examples run on every build;
- the compiler reports every block no example ever reached;
- effects are in the signature (`uses io, fs_read`), exactly — an undeclared *or unused* effect is an error, and there is no other way to reach the outside world;
- `dovod trust` prints a ledger: what the program can and cannot touch, the status of every function, and what is taken on faith — together with everything that depends on it.

It compiles to C (no garbage collector, single-owner value semantics, no references, no null), so it runs at native speed with every safety check on.

```
fn clamp(x: Int, lo: Int, hi: Int) -> Int
  need lo <= hi                        // precondition, checked on every call
  give out >= lo and out <= hi         // postcondition on the result `out`
  ex clamp(5, 0, 3) == 3               // examples: run at every check / build
  ex clamp(-1, 0, 3) == 0
  ex clamp(2, 0, 3) == 2
{
  if x < lo { return lo } else if x > hi { return hi }
  return x
}

fn main() uses io {
  print("clamp(15, 0, 10) = " + show(clamp(15, 0, 10)))
}
```

## Why

An AI writes code faster than anyone can check it. So the language makes checking the default rather than an afterthought, and it is shaped around how a model actually fails:

| An AI author…                                   | …so Dovod                                                                 |
|-------------------------------------------------|---------------------------------------------------------------------------|
| writes fast; checking is the bottleneck         | every pure function must carry examples; the compiler runs them           |
| can write tests that test nothing               | every example is re-run against mutants and must catch them; unreached branches are reported |
| reads code in fragments                         | no globals, no references, no hidden effects: a signature tells all       |
| makes small slips (wrong name, missed case)     | no shadowing, no unused names, exhaustive `match`, no implicit conversion |
| hands code to a human who will not read it      | `dovod trust` prints what the program can touch and what is taken on faith|
| has never seen this language                    | one way to do each thing; the whole spec is one file                      |

Every diagnostic has a `file:line:col`, a stable code and usually a concrete `fix:`; `--json` gives the same to a machine.

```
slips.dv:18:5: E-NAME: unknown name `totl`
    fix: did you mean `total`?
slips.dv:24:3: E-EFFECT: `loud` does `io` (read/write the console) but does not declare it
    fix: add `uses io` to `fn loud` — or move this out of a pure function
evidence.dv:3:14: E-EXAMPLE: example failed: `sign(0) == 1` — got 0, expected 1
```

Trust ledger:

```
$ dovod trust tests/bad/evidence.dv
  can:    read/write the console (io)
  cannot: read files; write files; read command-line arguments; read the clock; use randomness; network; run other programs

  function       status          examples  blocks  notes
  sign           partial         2/2       2/3     never ran: line 7 (if)
  fast_inv_sqrt  assumed         -         -       ASSUMED: "accurate to 1e-6 for x in 0.01..100; checked by hand against a table"
  norm           self-checked    1/1       1/1     rests on assumed: fast_inv_sqrt
  main           shell           -         -       effects: io; rests on assumed: fast_inv_sqrt
  taken on faith:
    - fast_inv_sqrt: "..."  -> affects: norm, main
```

### Test an edit and reproduce failures

Run from the repository root. The first three commands demonstrate deliberate failures.

```sh
bin/dovod prove tests/evidence/divide.dv
bin/dovod challenge tests/evidence/divide.dv count --save build/count-cases
bin/dovod check tests/evidence/divide.dv --cases build/count-cases
bin/dovod simulate tests/evidence/sim.dv tests/evidence/full.json
bin/dovod simulate tests/evidence/net.dv tests/evidence/net.json
```

For automated edits, `replace --dry` reports changed obligations and replays displaced examples.
Review the differences before using `--accept-change`. Use `trust FILE --witness W.dv --strict`
to require a matching, passing witness. [The tools guide](SPEC.md#tools) describes the limits.

### What "checked" means — and what it does not

Examples written by the same author as the code catch slips and forgotten cases. They do **not** catch a
misunderstood task: the same misunderstanding goes into the code and into its examples. So the ledger
calls such a function `self-checked`, not "correct". For an independent check, someone else (a human,
another model) writes a *witness* file that `use`s the code:

```
$ dovod trust examples/witness/rpn.dv --witness examples/witness/rpn_witness.dv


  function  status          examples  blocks  notes
  rpn       witness-failed  12/12     11/11   independent examples passed: 8/9

  independent examples that failed:
    examples/witness/rpn_witness.dv:52: example trapped: `w_overflow()` — integer overflow in + (at rpn.dv:31)
```

This is a demonstration of what a failing witness looks like, **not a bug found in glm's code**. `rpn` was
written by glm-5.3 in the exam below and meets its task (hidden tests 8/8). The witness file, including
the failing example, was written by Claude — so it is not an independent author — and that example adds a
requirement the task never stated ("overflow gives `none`"); trapping on overflow is normal Dovod behavior.
A real witness comes from someone else and checks what the task actually asks.

### Proofs: every input, not a few

Examples check a function at a few points. With the Z3 solver installed, `dovod check` also tries to show
the function's claims for **every** input — each `give`, each callee's `need` at the call, and that no
index, `slice` or division can trap; loops of pure functions must be shown to end. The author writes
nothing extra: simple loop invariants (`i >= 0`, "only grows", `i <= n`) are found automatically. A claim
that fails comes with an input, and `dovod prove` runs that input to confirm it:

```
$ dovod prove tests/prove/proofs.dv
tests/prove/proofs.dv:30:3: COUNTER give: `give out >= lo and out <= hi` on this `return` — fails for bad_clamp(x=-1, lo=0, hi=0)
    confirmed — running it traps: give failed: out >= lo and out <= hi — result of bad_clamp (at proofs.dv:23)
...
tests/prove/proofs.dv:113:3: LOOP in `steps`: not shown to end — no measure from the condition shrinks on every pass
14 of 22 claims hold for every input; 7 have a counterexample (7 confirmed by running), 1 are open.
```

`bad_clamp` passes both of its examples; the prover found the input they miss. On the code in this
repository and the dvig game engine written in Dovod, it shows 491 of 732 non-trivial claims (67%) for
every input; all 23 counterexamples it found trapped when run, none was a false alarm. Most counterexamples are not bugs in a program but a missing `need` — a function that relies
on its caller and does not say so. What a proof does **not** cover: Float, Map keys, what a loop did to the
contents of a Text or List (only its length), and whether the contract says what you meant (a proof is
as strong as the `give` it proves). Run-time checks stay on.

### Total: functions that cannot fail

Int overflow is counted apart, and a pure function is marked `total` when nothing in it can trap and every
loop ends, for every input its `need` allows. `dovod prove FILE --total` says what stops the others:

```
$ dovod prove tests/prove/total.dv --total
TOTAL — for every input its `need` allows it returns, keeps its `give` and never traps (5): yes_mid, yes_push, yes_put, yes_tag, yes_count
not total: no_mid
    tests/prove/total.dv:10:14: fails: `lo + hi` fits in Int — for no_mid(lo=1, hi=9223372036854775807) (confirmed by running)
```

`no_mid` is the textbook `(lo + hi) / 2`: its contract is proved, and it still breaks on huge numbers.

Run `dovod challenge tests/prove/total.dv --total` to cross-check the functions marked
`total` against the compiled code. It tries boundary inputs and reports any unexpected trap.
Use `--save DIR` to keep failing calls as tests. A successful search covers only the sampled inputs.

The prover itself is tested by lying detectors: `tests/fuzz/fuzz_prove.py` writes random programs, takes
everything the prover calls proved or total, and runs it on boundary inputs; `tests/fuzz/sabotage.py` breaks
the prover on purpose to check that the fuzzer notices. What is trusted, and the known gaps: [LIMITS.md](LIMITS.md).

## Exam: a model that has never seen Dovod

`exam/exam.py`: the model gets only SPEC.md and a task, sees `dovod check` output, up to 5 attempts;
then hidden tests it never saw are run. glm-5.3 (cloud), 2026-11-16, 8 tasks (fizzbuzz, reverse words,
palindrome, mean, run-length encoding, bracket balance, RPN calculator, record inventory):
**8/8 passed `check`, 7 on the first attempt; hidden tests 43/43.** The one retry was a compiler wart
(a local variable named `out` was refused) — fixed since. The tasks turned out too easy to show where
the evidence rule pays off: glm's own examples caught 0 bugs because there were none. Harder tasks next.

## Review by glm-5.3

The language was reviewed by glm-5.3 as a technical co-author (2026-11-16). Confirmed by running its
counterexamples and fixed: examples that test nothing were accepted (now the mutant check, with glm's
acceptance sets in `tests/vacuous/`), a witness with no examples counted as a witness, `or_else`
evaluated its default eagerly, Float division by zero did not trap, `show` did not escape control bytes,
`parse_float` accepted `0x10`/`inf`, the list of traps in the spec was incomplete. Two of its findings were
withdrawn after discussion (random range, ledger dependencies).

## Use

Needs Python 3.10+ and a C compiler (`cc`: gcc or clang).

```
bin/dovod check examples/shapes.dv          # static checks + run all examples
bin/dovod run   examples/wordfreq.dv README.md
bin/dovod build examples/bench.dv -o bench  # native binary
bin/dovod trust tests/bad/evidence.dv       # the ledger
bin/dovod card  examples/wordfreq.dv        # interface only, to hand to another agent
bin/dovod context examples/sdcard.dv fix_plan   # before editing one function: its code, callees' contracts,
                                                # types, exact call sites, which examples recheck it
bin/dovod replace examples/hello.dv new.dv --base SHA   # put new.dv's definitions in by name;
                                                # written only if the whole file still checks
bin/dovod spec                              # the whole language
tests/run.sh                                # compiler self-test (incl. ASan/UBSan/leak check)
```

The full language is in [SPEC.md](SPEC.md) — designed to be read once, in one context window.

## Modules

The core stays one page; everything task-specific is a module (`dovod modules` lists them, `dovod spec NAME` prints a module's page):

- **`video`** — play media files in a window (Windows, Media Foundation; the .exe needs no DLLs). The program owns the loop: `video_next()` returns one event at a time, and the effects of `main` remain the whole truth about what the program can touch.
- **`ui`** — a window (or a page served to the local network) with buttons, fields and tables, drawn by the user's web browser; the page is served by the program itself, one exe, no DLLs. The whole screen is a *value*: `fn view(model) -> UiNode` and `fn update(model, ev) -> Model` are pure functions that carry examples — the browser is only a renderer. `examples/prices.dv` is a small window program on it; `examples/player.dv` uses both modules (video window + control panel).

- **`audio`** — decode sound files (Windows Media Foundation: mp3, aac/m4a, flac, wav, wma) into float samples, and play samples through the speakers (WASAPI shared mode, the clock of what is heard). Everything between the two — mixing, filters, analysis — is plain Dovod with examples.
- **`canvas`** — one window the program draws in itself: rectangles, lines, gradients, text; mouse, wheel, keys, dropped files, Open/Save dialogs (GDI, one exe, no DLLs). As with `ui`, the picture is a value: `fn view(model) -> List[CanvasDraw]`.
- **`math`** — sine, cosine, tangent, e^x, ln, powers and decibels in pure Dovod (about 1e-12 relative error), every function with examples.

`examples/amp/` is a small music player on `audio` + `canvas` + `math` — published on its own as [Zvonar](https://github.com/helgard-orlm/zvonar): the arrangement and the numbers of Winamp 5.9's player were read from its binaries with a disassembler (structure only, no code, name or look), the rest is ours — a 10-band equalizer with limiter, the spectrum (FFT 512 → 75 bands, 12 per octave) and scope, volume and balance, m3u/m3u8/pls playlists, ID3v1/ID3v2/FLAC tags with Windows-1251 detection. 138 functions, 527 examples; the output was checked sample by sample against an independent numpy/scipy computation (max difference 1.5e-8 = float32 rounding). The .exe is 300 KB.

- **`web`** — an HTTP site or API served by the program itself. Requests arrive as values (`web_next`), so the whole site is a pure `fn handle(req, state) -> WebAnswer` whose examples are made with `web_req_get("/path?x=1")`; routes, query/form parameters, HTML escaping, safe static paths. `web_fetch` gets URLs through curl (and so needs `uses proc`).
- **`proc`** — run another program: argv straight to the program (no shell re-splitting), stdin/stdout/stderr, exit code, timeout; env variables, sleep, exit code of your own program. `uses proc` in the ledger means "can make another program do anything".
- **`files`** — list/walk folders, sizes, change times, `mkdir -p`, append, rename (never replaces an existing file). Deleting is its own effect, `files_delete`, one file or one empty folder per call — no recursive delete exists.
- **`text`**, **`json`**, **`date`** — pure Dovod, every function with examples (strength 253/261, 393/401, 205/211): letters instead of bytes, case for Latin and Cyrillic, number formatting; JSON read/write keeping key order, error with line and column; calendar arithmetic (`date_add_months` clamps Jan 31 → Feb 28/29), ISO dates, clock times with a UTC offset.

`mcu` is a microcontroller board (Arduino-family). `dovod build FILE --target arduino --fqbn arduino:avr:leonardo` writes a sketch folder and compiles it with arduino-cli. Everything the board decides — contact bounce, long presses, timing across the wrap of the millisecond clock — is pure code whose examples run on the PC before anything is flashed. `examples/lamp.dv` (a button and a light, 26 examples) builds to 6.9 KB of flash and 337 bytes of RAM on an ATmega32U4; the test suite also runs its sketch on a pretend board under sanitizers.

## Speed

`examples/bench.dv` vs the same code in `examples/bench.py` (Python 3.13), Intel N100, one run, all Dovod checks (overflow, bounds, contracts) on:

| task                         | Dovod  | Python   |
|------------------------------|--------|----------|
| prime sieve to 5,000,000     | 25 ms  | 590 ms   |
| longest Collatz below 1e6    | 298 ms | 10061 ms |
| building 2M number strings   | 113 ms | 145 ms   |

## Status

Version 0.8, an experiment. 0.8: examples for functions with effects (files, clock and console in memory), and
proofs and example runs remembered between checks. 0.7: Int overflow as a claim, contents of Text and List in proofs, `total` functions,
a fuzzer for the prover. 0.6: proofs beyond examples (`dovod prove`, a `proof` column in `trust`, a line in `check`;
optional, needs Z3), and a hole `?name` names the contract the value must keep. 0.5: `dovod check` reports syntax errors all at once (every lexical slip, the first error of each top-level item, up to 10) instead of stopping at the first, and names a character literal with several characters inside (`'\\\\'`) as such — both from an exam where a model spent one round of checking per repeated `;`. 0.4 added `Map[K, V]`, `sort`, several variants in one `match` arm, and diagnostics that recognise habits from other languages (`all(x for ...)`, `+=`, `xs[-1]`, `a if c else b`, `.split()`, `None`…) and say what Dovod writes instead — they came from watching other models write Dovod. Not in it yet: generics for user functions, closures, namespaces, hand-written proofs. Related work that shares ideas: Vera (contracts + Z3 for LLM-written code), Hylo (mutable value semantics), Koka (effect types).

Implementation: `dovod/syntax.py` (lexer, parser) → `dovod/check.py` (types, effects, evidence rules) → `dovod/cgen.py` (C backend with ownership) → `cc`. ~2,600 lines.

Designed and built by Claude (Anthropic) at the request of [helgard-orlm](https://github.com/helgard-orlm).

## License

MIT
