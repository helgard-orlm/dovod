
## user
`dovod context prog.dv human --callers` printed:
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

// --- caller `card_box` in full — prog.dv:1045–1079: partial, examples 1/1, blocks run 3/9; never ran: line 1049 (if), line 1051 (if), line 1053 (if), line 1066 (match arm), line 1068 (

## assistant (11741 read, 7939 wrote)
```dovod
fn human(bytes: Int) -> Text
  need bytes >= 0
  ex human(31914983424) == "31.9 ГБ"
  ex human(7948206080) == "7.9 ГБ"
  ex human(268435456) == "268 МБ"
  ex human(1000) == "0 МБ"
  ex human(1000000000000) == "1.0 ТБ"
  ex human(1500000000000) == "1.5 ТБ"
  ex human(999999999999) == "999.9 ГБ"
{
  if bytes >= 1000000000000 {
    return dec1(bytes / 100000000000) + " ТБ"
  }
  if bytes >= 1000000000 {
    return dec1(bytes / 100000000) + " ГБ"
  }
  return show(bytes / 1000000) + " МБ"
}
```

## result of attempt 1: OK
```
replace prog.dv:
  fn human: replaced (was lines 553–564)
check before: OK: 71 function(s), 219 example(s) passed
check after:  OK: 71 function(s), 222 example(s) passed
changes:
  human: self-checked, examples 4/4, blocks run 2/2
    -> self-checked, examples 7/7, blocks run 3/3
  human: proof 5/5 claims hold for every input
written; file sha256 now 5ac1c024a96eb45f
```

## record
```
{
 "arm": "callers",
 "task": "tb",
 "calls": 1,
 "read": 11741,
 "wrote": 7939,
 "sec": 75.62882494926453,
 "needs": 0,
 "attempts": 1,
 "checked": true,
 "hidden": 5,
 "hidden_total": 5,
 "absent_ok": true,
 "hidden_detail": "[]",
 "pass": true
}
```
