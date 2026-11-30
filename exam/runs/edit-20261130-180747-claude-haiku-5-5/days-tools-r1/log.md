
## user
`dovod context prog.dv minutes` printed:
```
// context of `minutes` in prog.dv — what you need to change it, bodies of other functions left out
// file sha256 826e06c903203e1f  (`dovod replace prog.dv NEW.dv --base 826e06c903203e1f` refuses if the file changed)

// --- `minutes` itself — prog.dv:577–591: self-checked, examples 3/3, blocks run 3/3
fn minutes(ms: Int) -> Text
  need ms >= 0
  ex minutes(30000) == "меньше минуты"
  ex minutes(600000) == "≈ 10 мин"
  ex minutes(7500000) == "≈ 2 ч 5 мин"
{
  let m = ms / 60000
  if m < 1 {
    return "меньше минуты"
  }
  if m < 60 {
    return "≈ " + show(m) + " мин"
  }
  return "≈ " + show(m / 60) + " ч " + show(m % 60) + " мин"
}

// --- who calls `minutes` (1 function(s)) — call sites
prog.dv:1033 in `progress_box`: eta = minutes((now - m.started) * (m.total - m.done) / m.done)

// --- what a change to it touches
through other functions: card_box (depth 2), view (depth 3), main (depth 4)
examples that run `minutes` after a change: its own 3, plus the examples of card_box (1), progress_box (2), view (1) (they may reach it)
reaches the real program through: main (no example runs these)
```

Task: Change `minutes` so that 24 hours and more are shown as days and hours, without minutes: "≈ 1 д 2 ч". Shorter times stay exactly as they are now.

Answer with ONE fenced code block that holds ONLY the definitions you change or add, each one complete
(a `fn` with its contract lines, examples and body; a `record`, `enum` or `const`). Each replaces the item
of the same name in prog.dv; items you leave out stay exactly as they are. To delete an item, put the line
`// DROP name` inside the block. Keep or update the examples of every function you change: they are run.
You see only part of prog.dv. If you need another function's code first (for example the callers
you must change), answer with lines `NEED context NAME` and nothing else; you will get it.

## assistant (10290 read, 1650 wrote)
```dovod
fn minutes(ms: Int) -> Text
  need ms >= 0
  ex minutes(30000) == "меньше минуты"
  ex minutes(600000) == "≈ 10 мин"
  ex minutes(7500000) == "≈ 2 ч 5 мин"
  ex minutes(86340000) == "≈ 23 ч 59 мин"
  ex minutes(93600000) == "≈ 1 д 2 ч"
  ex minutes(180000000) == "≈ 2 д 2 ч"
{
  let m = ms / 60000
  if m < 1 {
    return "меньше минуты"
  }
  if m < 60 {
    return "≈ " + show(m) + " мин"
  }
  if m < 1440 {
    return "≈ " + show(m / 60) + " ч " + show(m % 60) + " мин"
  }
  return "≈ " + show(m / 1440) + " д " + show((m % 1440) / 60) + " ч"
}
```

## result of attempt 1: OK
```
replace prog.dv:
  fn minutes: replaced (was lines 577–591)
check before: OK: 71 function(s), 219 example(s) passed
check after:  OK: 71 function(s), 222 example(s) passed
changes:
  minutes: self-checked, examples 3/3, blocks run 3/3
    -> self-checked, examples 6/6, blocks run 4/4
  minutes: proof 6/6 claims hold for every input
written; file sha256 now 6b3691ffc32b97ce
```

## record
```
{
 "arm": "tools",
 "task": "days",
 "calls": 1,
 "read": 10290,
 "wrote": 1650,
 "sec": 8.913778305053711,
 "needs": 0,
 "attempts": 1,
 "checked": true,
 "hidden": 4,
 "hidden_total": 4,
 "absent_ok": true,
 "hidden_detail": "[]",
 "pass": true
}
```
