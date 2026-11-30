
## user
`dovod context prog.dv rate_of` printed:
```
// context of `rate_of` in prog.dv — what you need to change it, bodies of other functions left out
// file sha256 77bce4769bda9c8e  (`dovod replace prog.dv NEW.dv --base 77bce4769bda9c8e` refuses if the file changed)

// --- `rate_of` itself — prog.dv:116–152: self-checked, examples 10/10, blocks run 10/10
// the panel's speed menu: "0.5" -> 50 percent
fn rate_of(t: Text) -> Opt[Int]
  ex rate_of("1") == some(100)
  ex rate_of("0.5") == some(50)
  ex rate_of("1.25") == some(125)
  ex rate_of("0.25") == some(25)
  ex rate_of("4") == some(400)
  ex rate_of("") == none
  ex rate_of("x") == none
  ex rate_of("1.2.3") == none
  ex rate_of("1.x") == none
  ex rate_of("e.5") == none
{
  let parts = split(t, ".")
  if len(parts) == 1 {
    match parse_int(parts[0]) {
      none => { return none }
      some(w) => { return some(w * 100) }
    }
  }
  if len(parts) != 2 {
    return none
  }
  match parse_int(parts[0]) {
    none => { return none }
    some(w) => {
      match parse_int(parts[1]) {
        none => { return none }
        some(f) => {
          if len(parts[1]) == 1 {
            return some(w * 100 + f * 10)
          }
          return some(w * 100 + f)
        }
      }
    }
  }
}

// --- who calls `rate_of` (1 function(s)) — call sites
prog.dv:674 in `on_ui`: match rate_of(value) {

// --- what a change to it touches
through other functions: main (depth 2)
examples that run `rate_of` after a change: its own 10, plus the examples of on_ui (26) (they may reach it)
reaches the real program through: main (no example runs these)
```

Task: Make `rate_of` also accept a comma as the decimal separator: "1,5" means the same as "1.5". Everything else stays as it is (text with more than one separator is still `none`).

Answer with ONE fenced code block that holds ONLY the definitions you change or add, each one complete
(a `fn` with its contract lines, examples and body; a `record`, `enum` or `const`). Each replaces the item
of the same name in prog.dv; items you leave out stay exactly as they are. To delete an item, put the line
`// DROP name` inside the block. Keep or update the examples of every function you change: they are run.
You see only part of prog.dv. If you need another function's code first (for example the callers
you must change), answer with lines `NEED context NAME` and nothing else; you will get it.

## assistant (10476 read, 1503 wrote)
```
// the panel's speed menu: "0.5" or "0,5" -> 50 percent
fn rate_of(t: Text) -> Opt[Int]
  ex rate_of("1") == some(100)
  ex rate_of("0.5") == some(50)
  ex rate_of("1.25") == some(125)
  ex rate_of("0.25") == some(25)
  ex rate_of("4") == some(400)
  ex rate_of("") == none
  ex rate_of("x") == none
  ex rate_of("1.2.3") == none
  ex rate_of("1.x") == none
  ex rate_of("e.5") == none
  ex rate_of("1,5") == some(150)
  ex rate_of("0,25") == some(25)
  ex rate_of("1,2,3") == none
  ex rate_of("1.2,3") == none
{
  let norm = replace(t, ",", ".")
  let parts = split(norm, ".")
  if len(parts) == 1 {
    match parse_int(parts[0]) {
      none => { return none }
      some(w) => { return some(w * 100) }
    }
  }
  if len(parts) != 2 {
    return none
  }
  match parse_int(parts[0]) {
    none => { return none }
    some(w) => {
      match parse_int(parts[1]) {
        none => { return none }
        some(f) => {
          if len(parts[1]) == 1 {
            return some(w * 100 + f * 10)
          }
          return some(w * 100 + f)
        }
      }
    }
  }
}
```

The change rewrites the comma to a dot with `replace` before splitting, so the rest of the logic is untouched. Two separators of either kind, such as `"1,2,3"` or `"1.2,3"`, still give `none`. The `on_ui` caller needs no change because the signature is the same.

## result of attempt 1: OK
```
replace prog.dv:
  fn rate_of: replaced (was lines 115–152)
check before: OK: 37 function(s), 187 example(s) passed
check after:  OK: 37 function(s), 191 example(s) passed
changes:
  rate_of: self-checked, examples 10/10, blocks run 10/10
    -> self-checked, examples 14/14, blocks run 10/10
  rate_of: proof 4/4 claims hold for every input
written; file sha256 now dc7138a77b94e0f9
```

## record
```
{
 "arm": "tools",
 "task": "comma",
 "calls": 1,
 "read": 10476,
 "wrote": 1503,
 "sec": 7.807348012924194,
 "needs": 0,
 "attempts": 1,
 "checked": true,
 "hidden": 6,
 "hidden_total": 6,
 "absent_ok": true,
 "hidden_detail": "[]",
 "pass": true
}
```
