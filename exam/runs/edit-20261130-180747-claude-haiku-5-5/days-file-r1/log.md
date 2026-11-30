
## user
prog.dv:
```dovod
// SD-проверка — честный объём карты памяти, ремонт поддельной, стирание. Окно в браузере (`ui`),
// диск сектор за сектором (`disk`).
// Run:    sudo dovod run examples/sdcard.dv          (Linux: needs root)
// Build:  dovod build examples/sdcard.dv --target win64   -> one .exe; asks for administrator rights itself
//
// How a fake card is caught. Every 512-byte sector is written with a stamp: this run + its own address.
// Writes go from the END of the card to the beginning, reads from the beginning. A fake card maps its
// upper addresses onto real lower ones (or drops them); the lower address is written LATER, so reading
// the upper one returns the lower one's stamp (`lower` in DiskCheck) or no stamp at all — the card is
// caught at the first address that does not keep its own data.
//   Quick test: 256 KiB at a power-of-two grid (≤ 65 points), then halving the gap down to 256 KiB.
//     Catches the usual fakes (addresses cut to fewer bits, or writes dropped); not every exotic one.
//   Full test: the whole range in 4 MiB pieces — catches any mapping; slow (the card's own speed).
//   Repair: quick test -> full test of what looked real -> a new MBR with ONE FAT32 partition that ends
//     before the first bad place. The card's controller keeps lying about its size; nothing outside a
//     factory tool can change that — but no file will land beyond the real end again.
//   Wipe: zeros over the real part (the closest thing to a "low-level format" a card reader allows).
use ui
use disk
use files

const mib: Int = 1048576
const probe_blk: Int = 262144
const part_start: Int = 8192                 // the partition starts at 4 MiB (sectors), like the SD standard
const vol_label: Text = "SDCARD     "        // 11 bytes
const log_name: Text = "SDCard-log.txt"      // in the folder the program runs in (next to the .exe)

enum Op { OpFill(at: Int, n: Int), OpCheck(at: Int, n: Int), OpZero(at: Int, n: Int), OpPut(at: Int, data: Text), OpFlush, OpReread }
enum Res { ROk, RFail(why: Text), RChecked(c: DiskCheck) }
record Got { at: Int, n: Int, c: DiskCheck }
enum Stage { SIdle, SQuick, SRefine(lo: Int, hi: Int), SFull(upto: Int), SFix(real: Int), SWipe }
record Verdict { path: Text, claimed: Int, real: Int, how: Text, kind: Text, fixed: Bool }
record Fat { start: Int, sectors: Int, spc: Int, reserved: Int, fatsz: Int, clusters: Int }
record Model {
  platform: Text, admin: Bool, disks: List[DiskInfo], sel: Text, ask: Int, want: Text,
  stage: Stage, plan: List[Op], pos: Int, seed: Int, got: List[Got], fixing: Bool, kind: Text,
  total: Int, done: Int, wbytes: Int, wms: Int, rbytes: Int, rms: Int, started: Int,
  known: Opt[Verdict], msg: Text
}

// ---------------------------------------------------------------------------------------- numbers --

fn pow2_at_least(x: Int) -> Int
  need x >= 1 and x <= 4611686018427387904
  ex pow2_at_least(1) == 1
  ex pow2_at_least(5) == 8
  ex pow2_at_least(8) == 8
  ex pow2_at_least(9) == 16
{
  v

## assistant (41560 read, 1327 wrote)
```dovod
fn minutes(ms: Int) -> Text
  need ms >= 0
  ex minutes(30000) == "меньше минуты"
  ex minutes(600000) == "≈ 10 мин"
  ex minutes(7500000) == "≈ 2 ч 5 мин"
  ex minutes(86399999) == "≈ 23 ч 59 мин"
  ex minutes(86400000) == "≈ 1 д 0 ч"
  ex minutes(93600000) == "≈ 1 д 2 ч"
  ex minutes(183600000) == "≈ 2 д 3 ч"
  ex minutes(172740000) == "≈ 1 д 23 ч"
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
OK: 71 function(s), 224 example(s) passed, 20 warning(s)
module ui: 5 native function(s) (351 lines of C, targets: native, win64, win32); 11 Dovod function(s), 45 example(s) passed, strength 41/41
module disk: 17 native function(s) (429 lines of C, targets: native, win64, win32); 5 Dovod function(s), 14 example(s) passed, strength 20/33
module files: 10 native function(s) (165 lines of C, targets: native, win64, win32); 9 Dovod function(s), 28 example(s) passed, strength 41/42
strength: the examples notice 387 of 565 small changes to the code — `dovod weak` lists the 178 they miss
proofs: 45 of 120 claims hold for every input, 18 have a counterexample; 7 of 7 `while` loops shown to end — `dovod prove` lists them
prog.dv:857:1: W-UNREACHED: no example ever runs this `match arm` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:862:1: W-UNREACHED: no example ever runs this `match arm` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:872:1: W-UNREACHED: no example ever runs this `if` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:881:1: W-UNREACHED: no example ever runs this `if` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:926:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:933:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:943:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:988:1: W-UNREACHED: no example ever runs this `match arm` block of `update`
    fix: add an `ex` that reaches it
prog.dv:1024:1: W-UNREACHED: no example ever runs this `if` block of `drive_rows`
    fix: add an `ex` that reaches it
prog.dv:1057:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1059:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1061:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1074:1: W-UNREACHED: no example ever runs this `match arm` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1076:1: W-UNREACHED: no example ever runs this `for` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1079:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1093:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1094:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1098:1: W-UNREACHED: no example ever runs this `else` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1107:1: W-UNREACHED: no example ever runs this `match arm` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1110:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
```

## record
```
{
 "arm": "file",
 "task": "days",
 "calls": 1,
 "read": 41560,
 "wrote": 1327,
 "sec": 7.284532785415649,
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
