
## user
`dovod context prog.dv dec1` printed:
```
// context of `dec1` in prog.dv — what you need to change it, bodies of other functions left out
// file sha256 826e06c903203e1f  (`dovod replace prog.dv NEW.dv --base 826e06c903203e1f` refuses if the file changed)

// --- `dec1` itself — prog.dv:544–550: self-checked, examples 2/2, blocks run 1/1
fn dec1(x10: Int) -> Text
  need x10 >= 0
  ex dec1(79) == "7.9"
  ex dec1(320) == "32.0"
{
  return show(x10 / 10) + "." + show(x10 % 10)
}

// --- who calls `dec1` (2 function(s)) — call sites
prog.dv:561 in `human`: return dec1(bytes / 100000000) + " ГБ"
prog.dv:574 in `speed`: return dec1(bytes * 10 / ms / 1000) + " МБ/с"

// --- what a change to it touches
through other functions: card_box (depth 2), cli (depth 2), drive_rows (depth 2), op_human (depth 2), progress_box (depth 2), stage_name (depth 2), verdict_lines (depth 2), log_changes (depth 3), main (depth 3), view (depth 3)
examples that run `dec1` after a change: its own 2, plus the examples of card_box (1), drive_rows (2), human (4), op_human (6), progress_box (2), speed (2), stage_name (5), verdict_lines (8), view (1) (they may reach it)
reaches the real program through: cli, log_changes, main (no example runs these)
```

Task: Rename the function `dec1` to `one_decimal` everywhere (the definition and every call). Behaviour stays the same; no function named `dec1` may remain.

Answer with ONE fenced code block that holds ONLY the definitions you change or add, each one complete
(a `fn` with its contract lines, examples and body; a `record`, `enum` or `const`). Each replaces the item
of the same name in prog.dv; items you leave out stay exactly as they are. To delete an item, put the line
`// DROP name` inside the block. Keep or update the examples of every function you change: they are run.
You see only part of prog.dv. If you need another function's code first (for example the callers
you must change), answer with lines `NEED context NAME` and nothing else; you will get it.

## assistant (10322 read, 301 wrote)
NEED context human
NEED context speed

## user
`dovod context prog.dv human` printed:
```
// context of `human` in prog.dv — what you need to change it, bodies of other functions left out
// file sha256 826e06c903203e1f  (`dovod replace prog.dv NEW.dv --base 826e06c903203e1f` refuses if the file changed)

// --- `human` itself — prog.dv:553–564: self-checked, examples 4/4, blocks run 2/2
// sizes as written on cards: 1 GB = 1 000 000 000 bytes
fn human(bytes: Int) -> Text
  need bytes >= 0
  ex human(31914983424) == "31.9 ГБ"
  ex human(7948206080) == "7.9 ГБ"
  ex human(268435456) == "268 МБ"
  ex human(1000) == "0 МБ"
{
  if bytes >= 1000000000 {
    return dec1(bytes / 100000000) + " ГБ"
  }
  return show(bytes / 1000000) + " МБ"
}

// --- what `human` calls (1) — contracts only
fn dec1(x10: Int) -> Text   // prog.dv:544, self-checked
  need x10 >= 0
  ex dec1(79) == "7.9"
  ex dec1(320) == "32.0"

// --- who calls `human` (6 function(s)) — call sites
prog.dv:1048 in `card_box`: var kids: List[UiNode] = [UiText(text: d.name + " · " + d.path + " · заявлено " + human(d.size))]
prog.dv:1316 in `cli`: print(d.path + "  " + human(d.size) + "  " + d.bus + "  [" + d.mounts + "]  " + d.name + "  — " + why)
prog.dv:1021 in `drive_rows`: rows.push(UiRow(kids: [UiText(text: d.name), UiText(text: d.path), UiText(text: human(d.size)), UiText(text: d.bus), UiText(text: d.mounts), pick]))
prog.dv:1169 in `op_human`: OpFill(at) => { return "пишу метки на " + human(at) }
prog.dv:1170 in `op_human`: OpCheck(at) => { return "читаю метки на " + human(at) }
prog.dv:1171 in `op_human`: OpZero(at) => { return "пишу нули на " + human(at) }
prog.dv:678 in `stage_name`: SFull(upto) => { return "Полная проверка " + human(upto) + ": пишу с конца, потом читаю с начала" }
prog.dv:644 in `verdict_lines`: var ok = ["Карта честная: весь заявленный объём " + human(v.claimed) + " хранит данные."]
prog.dv:650 in `verdict_lines`: var out = ["ПОДДЕЛКА: заявлено " + human(v.claimed) + ", по-настоящему хранит " + human(v.real) + " (" + show(v.real * 100 / v.claimed) + "%)."]
prog.dv:652 in `verdict_lines`: "mirror" => { out.push("Всё, что пишется дальше " + human(v.real) + ", попадает поверх начала карты и портит уже записанные файлы.") }
prog.dv:653 in `verdict_lines`: "lost" => { out.push("Всё, что пишется дальше " + human(v.real) + ", пропадает: при чтении там пусто.") }
prog.dv:654 in `verdict_lines`: "damaged" => { out.push("Дальше " + human(v.real) + " данные читаются испорченными.") }
prog.dv:655 in `verdict_lines`: "readerr" => { out.push("Дальше " + human(v.real) + " карта отвечает ошибкой чтения.") }
prog.dv:662 in `verdict_lines`: out.push("ПОЧИНЕНА: создан один раздел FAT32 «SDCARD» на " + human(v.real) + ". Карта продолжит показывать " + human(v.claimed) + " как устройство, но файлы больше не попадут за настоящий конец.")

// --- what a change to it touches
through other functions: log_changes (depth 2), main (depth 2), progress_box (depth 2), view (depth 2)
examples that run `human` after a change: its own 4, plus 

## assistant (12652 read, 1238 wrote)
```
// DROP dec1

fn one_decimal(x10: Int) -> Text
  need x10 >= 0
  ex one_decimal(79) == "7.9"
  ex one_decimal(320) == "32.0"
{
  return show(x10 / 10) + "." + show(x10 % 10)
}

// sizes as written on cards: 1 GB = 1 000 000 000 bytes
fn human(bytes: Int) -> Text
  need bytes >= 0
  ex human(31914983424) == "31.9 ГБ"
  ex human(7948206080) == "7.9 ГБ"
  ex human(268435456) == "268 МБ"
  ex human(1000) == "0 МБ"
{
  if bytes >= 1000000000 {
    return one_decimal(bytes / 100000000) + " ГБ"
  }
  return show(bytes / 1000000) + " МБ"
}

fn speed(bytes: Int, ms: Int) -> Text
  need bytes >= 0 and ms >= 0
  ex speed(10485760, 1000) == "10.4 МБ/с"
  ex speed(0, 0) == "—"
{
  if ms <= 0 {
    return "—"
  }
  return one_decimal(bytes * 10 / ms / 1000) + " МБ/с"
}
```

## result of attempt 1: OK
```
replace prog.dv:
  fn one_decimal: added
  fn human: replaced (was lines 552–564)
  fn speed: replaced (was lines 566–575)
  dec1: removed (was lines 544–551)
check before: OK: 71 function(s), 219 example(s) passed
check after:  OK: 71 function(s), 219 example(s) passed
changes:
  human: unchanged — self-checked, examples 4/4, blocks run 2/2
  human: proof 3/3 claims hold for every input
  speed: unchanged — self-checked, examples 2/2, blocks run 2/2
  speed: proof 3/3 claims hold for every input
  one_decimal: new — self-checked, examples 2/2, blocks run 1/1
  dec1: gone
written; file sha256 now 5e8e59432946bf60
```

## record
```
{
 "arm": "tools",
 "task": "rename",
 "calls": 2,
 "read": 22974,
 "wrote": 1539,
 "sec": 10.280174255371094,
 "needs": 1,
 "attempts": 1,
 "checked": true,
 "hidden": 3,
 "hidden_total": 3,
 "absent_ok": true,
 "hidden_detail": "[]",
 "pass": true
}
```
