# Dovod 0.8 — the whole language

Dovod ("довод": an argument, a piece of evidence) is a small compiled language designed for AI
agents to write and for humans to trust. This file is the complete specification; read it once and
you can write Dovod. Files end in `.dv`. The compiler emits C and builds a native binary.

## Why it looks the way it does

| An AI author…                                   | …so Dovod                                                                 |
|-------------------------------------------------|---------------------------------------------------------------------------|
| writes fast; checking is the bottleneck         | every pure function must carry examples; the compiler runs them           |
| can write tests that test nothing               | an example must call its own function; unreached branches are reported    |
| reads code in fragments                         | no globals, no references, no hidden effects: a signature tells all       |
| makes small slips (wrong name, missed case)     | no shadowing, no unused names, exhaustive `match`, no implicit conversion |
| writes examples that look at too little         | `dovod weak` lists every small change to the code that no example notices |
| checks a few inputs and misses the rest         | the compiler tries to prove each contract and "cannot trap" for every input; a counterexample is run to confirm it; `total` marks functions that cannot fail at all |
| hands code to a human who will not read it      | `dovod trust` prints what the program can touch and what is taken on faith|
| has never seen this language                    | one way to do each thing; the spec is this file                           |

## Program shape

```
use "other.dv"                       // include another file's items (path relative to this file; its `main` is skipped)
use video                            // bring in a module (see Modules)
const pi: Float = 3.14159            // constants: literal Int, Float, Bool or Text only

record Point { x: Float, y: Float }

enum Shape {
  Circle(r: Float)
  Rect(w: Float, h: Float)
  Dot
}

fn area(s: Shape) -> Float           // pure by default
  give out >= 0.0                    // postcondition; `out` is the result
  ex area(Rect(w: 2.0, h: 3.0)) == 6.0
  ex area(Dot) == 0.0
{
  match s {
    Circle(r) => { return pi * r * r }
    Rect(w, h) => { return w * h }
    Dot => { return 0.0 }
  }
}

fn main() uses io {                  // effects are declared; main takes nothing, returns nothing
  print("area: " + show(area(Circle(r: 1.0))))
}
```

Names: types and enum variants are `Capitalized`; everything else is `lower_case`. Comments: `// …`.
One statement per line. A line may continue after a binary operator or inside `( )` / `[ ]`.

## Types

`Int` (64-bit, overflow traps) · `Float` (64-bit) · `Bool` · `Text` (immutable UTF-8 bytes; `len`,
`slice`, `byte` count **bytes** — letters: `use text`) · `List[T]` · `Opt[T]` · `Map[K, V]` (K is `Int` or
`Text`) · records · enums.

There is no null, no references, no generics for user functions, no closures. A record or enum
cannot contain itself directly; nest through a list (or a Map): `enum Tree { Leaf(v: Int), Node(kids: List[Tree]) }`.

**Map** — a dictionary. `{}` (annotate: `var m: Map[Text, Int] = {}`), `{"a": 1, "b": 2}`. Read `m[k]`
(traps if `k` is missing) or `get(m, k)` → `Opt[V]`; `has(m, k)`; `len(m)`. On a `var` Map: `m[k] = v` sets,
`m.remove(k)` removes (nothing if absent). `keys(m)` and `values(m)` come **sorted by key**, and `show(m)`
prints in key order, so a Map compares and prints the same however it was built — examples can pin it:
`ex count("a b a") == {"a": 2, "b": 1}`. Walk it with `for k in keys(m) { … m[k] … }`. A set is a `Map[K, Bool]`.

**Everything is a value.** Assigning or passing copies (the compiler avoids real copies where it
can). Two names never alias the same data, so changing one thing never changes another.

## Evidence (the core rule)

Clauses sit between the signature and the body, one per line, any order:

- `ex <Bool expr>` — an example. Must call the function it belongs to. Usually `ex f(args) == expected`.
  All examples run at every `check`/`run`/`build`; a failing example is a compile error showing got/expected.
  **An example must be able to fail.** Each passing example is run twice more with `f`'s result (its
  outermost calls) replaced by a mutant: the zero value (`0`, `0.0`, `false`, `""`, `[]`, `none`, first
  variant) and a perturbed result (Int ±1, Float +1.0, `not`, Text + `"\x01"`, list + one element, Opt
  flipped, every field of a record/variant perturbed, a field-less variant → the next one). If the example
  passes under every mutant that changed the result, it pins nothing down: `E-VACUOUS`
  (`ex f(2) == f(2)`, `ex len([f(1)]) == 1`, `ex f(1) == 2 or true`). A mutant that cannot differ from the
  real result, or that never fires (f called only from inside another function), is not judged.
  A mutant run that traps (e.g. division by the zero mutant) is also not judged, so a tautology cannot
  hide behind a trap (`ex 100 / f(4) == 100 / f(4)` is still `E-VACUOUS`). An example must also actually
  run `f` — `ex true or f(1) == 2` is an error. By design this also flags symmetric examples like
  `ex abs(-5) == abs(5)` — write `ex abs(-5) == 5`.
  An example whose two sides are written the same (`ex g(f(1)) == g(f(1))`) is rejected without running.
  The Int mutant never turns `-1` into `0` (`-1` → `-2`), so a "not found" sentinel cannot hide a
  tautology behind a division trap. Remaining known gap: an example built so that *both* mutants trap
  while the two sides are written differently is not judged.
  **Refutable is not strong:** `ex f(1) != 0` passes the rule but pins down almost nothing. The rule
  removes examples that cannot fail; how much the examples prove is measured by **strength** (below),
  and whether they prove the right thing — by witnesses.
- `need <Bool expr>` — precondition over the parameters. Checked on every call.
- `give <Bool expr>` — postcondition; must mention `out`. Checked on every return.
- `assume "reason"` — "I could not example this; take it on faith because …". Allowed, but it is
  reported forever, together with every function that depends on it. The ledger follows calls
  through bodies, `need`, `give` and `ex`. In JSON, `rests_on` includes all reachable assumptions.
  Its subset `example_only` lists those reached exclusively through examples.
- `uses a, b` — effects (goes right after the signature).

Rules:
- A pure function with neither `ex` nor `assume` does not compile.
- A function with effects may have `ex`: they run in a small world in memory, never the real one (see
  **Examples with effects**). Without `ex` it is a **shell**: keep it thin and put logic into pure functions.
- `uses` must list exactly the effects the function performs, itself or through callees — no more, no less.
- Statuses in `dovod trust`: `self-checked` (its own examples pass and reach every block) · `partial`
  (some block never ran — the report names the line) · `assumed` · `shell` · `witnessed` /
  `witness-failed` (see below). A block that starts with `trap(...)` is not counted.
- **Limit, stated plainly:** examples written by the same author as the code catch slips and forgotten
  cases, but not a misunderstood task — the same misunderstanding goes into both. For that, give
  `dovod trust FILE --witness W.dv`: W.dv is written by someone else (a human, another model), starts
  with `use "FILE"`, and holds functions like `fn w1() -> Bool  ex w1() { return f(2) == 4 }`.
  Each example counts only for definitions it actually calls directly from its witness function.
  The source path and function name must match. A skipped branch gives no credit.
  With `--strict`, missing or failing independent evidence makes the command fail.
  JSON reports `witness_ok` separately from the program check. A function becomes `witnessed`
  (if it was `self-checked`) or `witness-failed` (if any of those examples fails); `assumed` and
  `partial` stay as they are, with the witness result in the notes.

**Examples with effects.** `with` says what the world holds before the call, `after` what the call must leave
behind. Both are optional and may start the next line:

```
fn bump(path: Text) -> Int
  uses fs_read, fs_write
  ex bump("n") == 6 with files {"n": "5"} after files {"n": "6"}
  ex bump("n") == 1 after files {"n": "1"}                     // no such file yet
  ex bump("n") == -1 with files {"n": "5"}, disk_full after files {"n": "5"}
{ … }

fn stamp(log: Text)                                            // returns nothing: `after` is required
  uses clock, fs_write
  ex stamp("log") with now 1000 after files {"log": "1000"}
{ … }
```

- `with`: `files {"path": "contents"}` · `disk_full` (every `write_file` returns false) · `now 1000` (a clock that
  stands still) · `lines ["a", "b"]` (what `read_line` gives, then `none`) · `args ["x"]` · `rand 4` (what every
  `rand_int` returns; it must lie inside lo..hi). Left out: no files, `now 0`, no lines, no arguments, `rand` = lo.
- `after`: `files {"path": "contents"}` (exactly this in each file named; other files are not looked at) ·
  `printed ["one", "two"]` (everything printed, one item per `print`).
- Paths are compared as text: `"a"` and `"./a"` are two files. Every example starts from its own world.
- The rule that an example must be able to fail holds here too, with one more mutant: the function that does
  nothing at all. `ex idle("a") with files {"a": "1"} after files {"a": "1"}` is `E-VACUOUS`.
- Only the core effects have stand-ins. A function that `uses` a module's own effect (`disk`, `audio`, …) cannot
  have `ex`, and an example that reaches native code of a module (`files_append`, `proc_sleep`) traps and says so.
- `main` has no examples: `dovod simulate` runs the whole program with a scenario.
- What is not shown: how a real disk, clock or console behaves.

**Strength.** After the examples pass, the compiler makes small changes to each exampled function's
body, one at a time — an Int/Float literal +1, `true`↔`false`, `<`↔`<=`, `>`↔`>=`, `==`↔`!=`, `+`↔`-`,
`and`↔`or`, a dropped `not`, a removed assignment or `.push`/`.pop` — and re-runs the examples that
reach that function. A change is *noticed* if some example stops passing (a trap, a failed `need`/`give`
or a run that needs more than 10× the loop/call steps of the original plus 100000 also count). Not
changed: Int literals ≥ 2^62, Float literals too large for +1.0 to matter, `*` `/` `%`, Text literals.
The phase stops after 20 s; `check`, `weak` and `trust` then say that the numbers are incomplete. `check` prints the total, `trust` shows
`noticed/tried` per function, and `dovod weak FILE` lists every unnoticed change with its line:
`f.dv:19:3: W-WEAK: in \`tidy\` no example notices if this assignment is removed`. Each such line is a place
where the code could be wrong and every example would still pass: add an example that pins it down, or
leave it when the change cannot matter (`max(ms, 0)` vs `max(ms, 1)` before `/ 1000`). Strength is
information, not an error — but compare whole values (`ex f(x) == Rec(...)` or `== base() with { n: 2 }`)
rather than one field, and try the boundaries; that is what raises it.

**Proofs** (when the Z3 solver is installed: `apt install python3-z3` or `pip install z3-solver`).
Examples check a few inputs; `check` also tries to show claims for **every** input, with nothing to write:
each `give` on every `return`, each callee's `need` at every call, no index/`byte`/`slice` out of range,
no division by zero, no `pop` on an empty list, `from_byte` in 0..255, every `trap(...)` in a pure function
unreachable, and every `while` loop of a pure function ends (a measure from its condition shrinks on each
pass). Loop invariants of simple shapes (`i >= 0`, "only grows", `i <= n`, two counters that step together)
are found by themselves, and so is how a `for` loop's counter moves a length (`out.push` per pass ->
`len(out) == n`). A small pure helper without loops (up to 40 statements) is looked into: its result is what
its body computes, so `need has_knob(p)` — where `has_knob` is a `match` that returns true or false — tells
the prover which variants can arrive, and a `trap` in the arms it rules out is proved unreachable. Write such a
helper (with its examples) when a `need` has to say "only these variants". Each claim ends up **proved**, **counterexample** (an input that breaks it —
`dovod prove` runs that input and says "confirmed" when the matching check traps at the expected site) or **open** (true or not, the
prover could not tell). Counterexamples are mostly a missing `need`: say which inputs a function accepts.
Replay uses up to 100000 loop/call steps per case. For up to 16 uncertain divisions with
input-dependent divisors, `prove` also tries the solver's candidate input. It reports a
counterexample only if execution reaches that division and traps there. Text examples preserve
UTF-8 and use `from_byte` for bytes outside valid UTF-8 sequences.
`W-GIVE-FAILS` — the body can break its own `give`; `W-EMPTY-GIVE` — a `give` that holds whatever the body
returns (`give out == true or out == false`) says nothing. `trust` shows `proved/claims` per function.
The contents of a Text or List are followed through literals, `push`, `pop`, `xs[i] = v`, `+`, `slice` and
`byte`, so `give out[i] == v` or `give starts_with(out, "id:")` is proved or refuted; a loop keeps only
what it did to the length. A check that passed is known afterwards.
**What a proof means, plainly:** whenever the function returns, the claim is true. It does not cover
Float, Map keys (`m[k]`), or whether the contract says what you meant — a proof is exactly as
strong as the `give` it proves. Run-time checks stay on. `DOVOD_PROOFS=0` skips the proofs in `check`.
**Remembered.** A function is proved again only when something its proof read has changed: its own text, a contract
or a small helper it calls, a type, a constant. Moving it in the file, or changing its examples, does not count.
So the first `check` of a large program may take half a minute and the next ones about as long as the edit
deserves; a `check` that ran out of time goes on where it stopped. `prove` also tries again what the solver gave
up on. Examples are run again when the generated code differs in any way. The store is
`~/.cache/dovod/cache.db` (`DOVOD_CACHE=DIR` moves it, `DOVOD_CACHE=0` turns it off); deleting it is always safe.

**Total.** Int overflow is a claim of its own, counted apart (`7 of 12 Int operations cannot overflow`): a
function whose `give` is proved can still trap on huge numbers. A pure function is marked `total` in
`trust` when NOTHING can trap — overflow, indexes, division, its own `need`/`give` expressions, every
function it calls — and every loop ends, for every input its `need` allows (memory and stack aside).
`dovod prove FILE --total` says for each other function what is missing, with an input when there is one.
Usual fixes: bound the inputs (`need n <= 1000000`), write `lo + (hi - lo) / 2` for `(lo + hi) / 2`, use
`get(m, k)` for `m[k]`. Float division, `trunc`, `m[k]` and recursion are never total. Not every function
has to be: aim for it where a trap would hurt. Where all this can be wrong: `LIMITS.md` in the repository.

Effects: `io` (console) · `fs_read` · `fs_write` · `env` (arguments) · `clock` · `rand`, plus the
effects of the modules a program `use`s. There is no other way to reach the outside world, so the
effects of `main` are the whole truth about what a program can do.

## Modules

This page is the core and it stays this size. Everything task-specific (a window, a device, a
network) lives in a **module**: `use NAME` at the top, then call its functions. A module adds names —
never syntax, never rules. All its functions and constants start with `name_`, its types and variants
with `Name`, and nothing else may start that way, so every name shows where it comes from.
`dovod modules` lists the modules; **`dovod spec NAME` prints a module's page — read it before using
the module**; `dovod spec modules` explains how to write one (native code behind `extern fn`).
Built in: `text` (letters, case, padding, number formats) · `json` · `date` (calendar, clock times) ·
`files` (folders, sizes, mkdir, append, delete) · `proc` (run programs, env vars, sleep, exit code) ·
`web` (an HTTP site/API served by the program; fetch URLs) · `ui` (a window drawn by the browser) ·
`video` · `ble` (Windows) · `disk` (whole disks sector by sector: test, wipe, partition a memory card) · `mcu` (microcontroller boards). `text`, `json` and `date` are pure Dovod with examples.
A module's native code is outside the evidence; `trust` says how much of it there is.

## Statements

```
let x = expr                 // immutable; type is inferred
let n: Opt[Int] = none       // annotate when it cannot be inferred (`none`, `[]`)
var total = 0                // mutable; must actually be changed somewhere, or use `let`
total = total + 1
p.x = 3.0                    // fields and elements of a `var` can be assigned
xs[i] = v
xs.push(v)                   // only on a `var` List
xs.pop()                     // removes the last element; traps if empty
m[k] = v                     // on a `var` Map: add or replace
m.remove(k)                  // on a `var` Map; nothing happens if k is absent

if cond { … } else if cond { … } else { … }      // cond must be Bool
while cond { … }
for i in 0..n { … }          // i = 0, 1, …, n-1
for x in xs { … }            // iterates a snapshot: changing xs inside is safe
break / continue

match value {                // enums and Opt: must name every case (no `else` — a new variant must not slip by)
  Circle(r) => { … }         // bindings are FIELD NAMES of the variant, any subset, any order
  Rect(w, h) => { … }
  Dot => { … }
}
match shape {
  Circle(r) => { … }
  Rect, Dot => { … }         // several variants in one arm (no bindings there); still every case named
}
match key {                  // Int, Text, Bool: literal arms, several per arm with `,`, then a mandatory `else`
  "N", "PGDN" => { … }
  "Q" => { … }
  else => { … }              // (a Bool match with both `true` and `false` needs no `else`)
}
match find(t, "=") {
  some(i) => { … }
  none => { … }
}

return expr                  // every path of a non-Void function must return (or trap)
trap("message")              // stop the program: for states that cannot happen
f(x)                         // a call as a statement — only if it returns nothing
```

Strictness (all are compile errors, each comes with a `fix:` hint):
a variable may not reuse the name of a visible variable or constant (no shadowing; a function's name is free for variables: `f(…)` and `f` cannot be confused; `out` may be a local name, not a parameter) · unused variables and
parameters (prefix with `_` to keep one) · `var` never changed · ignoring a returned value
(`let _ok = write_file(…)` to discard on purpose) · code after `return`/`break` · non-Bool conditions ·
mixing `Int` and `Float` (use `float(i)`, `trunc(f)`).

Parameters, `let` names, loop variables and match bindings are immutable. To change a parameter's
data, copy it: `var mine = param`.

## Expressions

Literals: `42` `0xff8800` (hex Int) `3.5` `1e9` `2.5e-3` `true` `false` `"text\n"` (escapes `\n \t \r \\ \" \0 \xNN` with NN in 00..7F) `[1, 2, 3]` `{"k": 1}` `none` `some(x)`.
`'a'` is an Int: the byte value of one ASCII character (`'0'` = 48, `'\n'`, `'\\'`, `'\''`) — for `byte(t, i) == '/'`.
`[]` and `none` take their type from where they stand (a parameter, a field, a `return`); annotate a `let`.
Constructors always name their fields: `Point(x: 1.0, y: 2.0)`, `Rect(w: 2.0, h: 3.0)`, `Dot`.
Access: `p.x`, `xs[i]` (out of range traps).
Changed copy of a record: `p with { x: 3.0 }` — `p` itself is untouched; fields may be separated by `,` or
newlines. This is the way to "update" a record in pure code (not `var q = p` / `q.x = …` / `return q`).
Calls may label arguments with the parameter name: `seek(p, delta: 5000, pos: 0)`. A label must match the
parameter at that position (labels check the order; they never reorder). Use them whenever two
neighbouring arguments have the same type. Built-ins take no labels.

Operators, lowest to highest: `or` · `and` · `not` · `== != < <= > >=` (do not chain) · `+ -` ·
`* / %` · unary `-`. `and`/`or` are lazy. `+` also joins two `Text` or two lists of the same type.
`==` works structurally on every type. `<` works on `Int`, `Float`, `Text`.
`trunc(x)` accepts finite Floats in [-2^63, 2^63) and rounds toward zero.
Integer `/` truncates; division by zero (Int or Float) and Int overflow trap. Float overflow gives
infinity (IEEE), it does not trap. `or_else(o, d)` computes `d` only when `o` is `none`.

A typed hole `?name` may stand for any expression: the checker reports the type expected there and
the names in scope. Use it to ask the compiler what is needed.

## Built-in functions (the whole standard library)

```
len(Text|List|Map) -> Int             show(any) -> Text            // show(5)="5", show("a")="\"a\""
slice(Text|List, from, to) -> same    or_else(Opt[T], T) -> T
abs(n) min(a, b) max(a, b)            // Int or Float
float(Int) -> Float   trunc(Float) -> Int   sqrt(Float) -> Float   near(a, b, eps) -> Bool
find(t, sub) -> Opt[Int]     contains(t, sub) -> Bool
starts_with(t, p) -> Bool    ends_with(t, p) -> Bool
split(t, sep) -> List[Text]  join(List[Text], sep) -> Text
trim(t) -> Text              replace(t, from, to) -> Text
byte(t, i) -> Int            from_byte(Int) -> Text
parse_int(t) -> Opt[Int]     parse_float(t) -> Opt[Float]
sort(List[Int|Float|Text]) -> same    // a sorted copy (bytes order for Text)
get(m, k) -> Opt[V]   has(m, k) -> Bool   keys(m) -> List[K]   values(m) -> List[V]   // Map; keys sorted

print(Text)                          uses io        // adds a newline
read_line() -> Opt[Text]             uses io        // none at end of input
read_file(path) -> Opt[Text]         uses fs_read   // none if it cannot be read
write_file(path, text) -> Bool       uses fs_write
args() -> List[Text]                 uses env       // env also covers environment variables (proc_env)
now_ms() -> Int                      uses clock
rand_int(lo, hi) -> Int              uses rand      // inclusive

```
## Tools

```
dovod check FILE [--cases DIR] [--json]   static checks + run all examples. Diagnostics: file:line:col, code, msg, fix.
                            Syntax errors come all at once (every lexical slip; the first error of each top-level item; at most 10, then `E-MORE`): fix them all before checking again.
dovod run FILE [ARGS…]      check, compile (-O2), run
dovod build FILE [-o OUT] [--target native|win64|win32|linux|linux-arm64] [--ui window|browser]
                            check, compile to a binary; win64/win32 = Windows .exe (needs MinGW);
                            linux/linux-arm64 = one static file for any Linux on x86-64 / ARM64;
                            --ui: a `ui` program in its own window or in the browser (default: it decides)
dovod build FILE --target wasm --export f,g [-o OUT.wasm]
                            a WebAssembly module for a web page: pure Text -> Text functions f, g
                            (`dovod spec wasm` — the page side)
dovod build FILE --target arduino [-o DIR] [--fqbn BOARD]
                            a sketch folder for a microcontroller board (module `mcu`: `dovod spec mcu`)
dovod challenge FILE [FUNCTION] [--total] [--limit N] [--save DIR] [--json]
dovod simulate FILE SCENARIO.json
dovod trust FILE [--witness W.dv] [--strict] [--json]
                            the ledger: capabilities, per-function status, what is taken on faith
dovod weak FILE             every small change to the code that no example notices (see Strength)
dovod prove FILE [--open] [--total] [--json]
                            claims shown for every input; counterexamples, each run to confirm it (see Proofs);
                            --total: which functions can never trap, and what stops the others
dovod card FILE             interface only: signatures, contracts, two examples each — hand this to
                            another agent instead of the source
dovod context FILE NAME [--callers] [--budget TOKENS]
                            before changing NAME: its code, contracts of what it calls (no bodies), the types and
                            constants it uses, the exact lines that call it, which examples will recheck it;
                            --callers adds the whole code of every direct caller (for a new signature or name)
dovod replace FILE NEW.dv [--accept-change] [--base SHA] [--dry] [--drop NAME] [--allow-errors] [--strength] [--json]
                            put every fn/record/enum/const of NEW.dv into FILE by name (same name = replaced,
                            new name = added, `use` lines added; `-` = stdin), check the file as it would be,
                            write only if it passes; errors are grouped by function (callers you did not touch
                            are named as such); --base refuses if the file changed since `context` printed its sha
                            hints: a function nothing calls any more (a rename left the old one: --drop it),
                            a new function nothing calls
dovod spec                  this file
dovod modules               the modules; `dovod spec NAME` — a module's page; `dovod spec modules` — writing one
```

Changing existing code: `dovod context FILE f` instead of reading the whole file (`--callers` when the
signature or the name changes); write the new `f` (and,
in the same NEW.dv, every caller a changed signature breaks — one `replace` is one atomic change);
`dovod replace FILE NEW.dv --base SHA`; nothing is written until the whole file checks.

Workflow for an agent: write the signature and the examples first, put `?todo` in the body, run
`check`, read the diagnostics (`--json` for machines), fill in, repeat until `OK`; then read
`trust` and remove every `partial` and every avoidable `assume`; then run `weak` and pin down what
it lists; then `prove`: add the `need` each counterexample asks for, or handle that input. The ledger ends with what no example can reach (the C runtime, an effect's native code, the
shells, whether the task was understood) — say so to the human instead of "all checked".

### Keep earlier evidence during edits

`replace` compares the clauses of replaced functions by text. Removing an `ex` or `give`, adding
a `need`, `uses` effect or `assume`, or changing the corresponding clause requires `--accept-change`.
Review the diff with `--dry`. For two valid programs with compatible parameter and result types,
the old examples displaced by an edit are also run against the candidate. Unchanged examples
already run in the ordinary check. The report lists any skipped replay. This checks examples,
not semantic equivalence. An intentional `--drop` removes the entire definition. The separate
`--allow-errors` option permits invalid intermediate code, where comparison may be unavailable.
Use `--base SHA` when applying the reviewed edit.

### Search for failing inputs

`dovod challenge FILE --total` selects functions marked `total` by the prover and runs the
compiled code on boundary inputs. A trap on an allowed input contradicts the verdict.
Passing samples cannot establish totality. JSON lists the selected trial functions under
`total_functions`. Missing or disabled Z3, incomplete proofs and an empty selection exit with code 2.

`challenge` calls pure functions defined in the program file. It tries small values, both Int
limits, constants from each function and their neighbours, empty and repeated elements, and
simple combinations across arguments. It first tries simultaneous bounds from simple `need`
comparisons, including integer limits, literal strings, and Text or List lengths up to 32.
These hints can miss valid inputs. It samples records and variants to limited depth.
A rejected entry `need` is counted separately. A failure inside the body, including a callee's
`need`, is a finding. Search uses 64 inputs per function by default (1–512), up to 1024 total,
and 100000 loop/call steps per case. Functions take turns until the global budget runs out.
JSON reports accepted trials per function in `tested_by_function` and functions cut short
by the global cap in `truncated`. Exit 0 means the sampled calls passed, 1 means a failure,
2 indicates an incomplete search or invalid invocation. An explicit `--limit` controls sample size.

`--save DIR` writes one small Dovod test per failing location. Use one directory per program.
The test calls the function and expects it to finish with all contracts satisfied. It makes no
guess about the intended return value. Add your own expected value when known. A repeated
search leaves identical files alone. Run `dovod check FILE --cases DIR` to include all saved
`dvcase*.dv` alongside the ordinary examples. An empty directory or a case for another program
is an error. Case files are source code. Review them as you would any other Dovod source.

### Simulate effects

`simulate` checks examples and runs `main` with a JSON scenario. All fields are optional.
`files` seeds an in-memory table of exact path strings and text contents. Missing reads return
`none`. Writes update this table or return false under `disk_full`. `expect_files` checks selected
final contents. `stdin` and `args` supply input, `now_ms` is a fixed clock (default 0), and
`rand_int` returns the lower bound. `expect_stdout` checks the entire output including newlines.
The simulated main has a ten-second timeout.

```json
{"files":{"data":"old"},"disk_full":true,"expect_files":{"data":"old"},"expect_stdout":"old\nfalse\nold\n"}
```

Module C and linked module libraries are omitted. An executed external function without a
substitute traps. Use `fixture` for a Dovod file relative to the scenario, and `mocks` to map
effectful function names to pure Dovod substitutes of matching argument and result types.
The replaced function's contracts still apply. See `tests/evidence/net.json` for a disconnected
network. Simulation is a testing tool for trusted project code. It does not sandbox the compiler.

## Coming from Python (the compiler says the same when it sees these)

| you would write                    | Dovod                                                                  |
|------------------------------------|------------------------------------------------------------------------|
| `def f(x):` + indentation          | `fn f(x: Int) -> Int` + `ex …` lines + `{ … }`                         |
| `[x*2 for x in xs]`, `all(...)`    | a `for` loop — usually in a small helper `fn` with its own examples    |
| `a if c else b`                    | `if`/`else` that sets a `var`, or `match c { true => … false => … }`   |
| `x in xs` / `d.get(k)` / `s.split()` | `contains(t, s)` / `get(m, k)` / `split(s, sep)` — the value goes first |
| `i += 1`, `xs[-1]`, `xs[1:3]`      | `i = i + 1`, `xs[len(xs) - 1]`, `slice(xs, 1, 3)`                      |
| `None`, `True`, `&&`, `!x`         | `none`, `true`, `and`, `not x`                                         |
| `try/except`, `raise`              | return `Opt[T]` (or an enum with the error); `trap("…")` for the impossible |
| `f"n = {n}"`, `str(n)`             | `"n = " + show(n)`                                                     |
| `sorted(xs)`, `dict`, `set`        | `sort(xs)`, `Map[K, V]`, `Map[K, Bool]`                                |

## Not in 0.8 (deliberately small)

(`with` became a keyword in 0.2.) Generics for user functions, closures, namespaces, a formatter, hand-written
proofs (the prover's are automatic and stop at what it can show). Network, processes, files beyond read/write, Unicode text, JSON and dates are modules
(`dovod modules`).

Runtime traps (the complete list): failed `need`/`give` · Int overflow (`+ - *`, unary `-`, `abs`) ·
division by zero (`/`, `%`; Int and Float) · index/slice out of range (`xs[i]`, `byte`, `slice`) · a missing Map key (`m[k]`) ·
`pop` on an empty list · `trunc` of a Float outside Int range · `from_byte` outside 0..255 ·
`split`/`replace` with an empty pattern · `rand_int` with lo > hi · a module's native function on a target it has no code for · out of memory · `trap(...)`.
