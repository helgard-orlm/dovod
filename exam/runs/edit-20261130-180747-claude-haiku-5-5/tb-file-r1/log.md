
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

## assistant (41579 read, 1167 wrote)
```dovod
fn human(bytes: Int) -> Text
  need bytes >= 0
  ex human(31914983424) == "31.9 ГБ"
  ex human(7948206080) == "7.9 ГБ"
  ex human(268435456) == "268 МБ"
  ex human(1000) == "0 МБ"
  ex human(999999999999) == "999.9 ГБ"
  ex human(1500000000000) == "1.5 ТБ"
  ex human(2000000000000) == "2.0 ТБ"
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
OK: 71 function(s), 222 example(s) passed, 20 warning(s)
module ui: 5 native function(s) (351 lines of C, targets: native, win64, win32); 11 Dovod function(s), 45 example(s) passed, strength 41/41
module disk: 17 native function(s) (429 lines of C, targets: native, win64, win32); 5 Dovod function(s), 14 example(s) passed, strength 20/33
module files: 10 native function(s) (165 lines of C, targets: native, win64, win32); 9 Dovod function(s), 28 example(s) passed, strength 41/42
strength: the examples notice 383 of 563 small changes to the code — `dovod weak` lists the 180 they miss
proofs: 46 of 121 claims hold for every input, 18 have a counterexample; 7 of 7 `while` loops shown to end — `dovod prove` lists them
prog.dv:855:1: W-UNREACHED: no example ever runs this `match arm` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:860:1: W-UNREACHED: no example ever runs this `match arm` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:870:1: W-UNREACHED: no example ever runs this `if` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:879:1: W-UNREACHED: no example ever runs this `if` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:924:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:931:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:941:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:986:1: W-UNREACHED: no example ever runs this `match arm` block of `update`
    fix: add an `ex` that reaches it
prog.dv:1022:1: W-UNREACHED: no example ever runs this `if` block of `drive_rows`
    fix: add an `ex` that reaches it
prog.dv:1055:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1057:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1059:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1072:1: W-UNREACHED: no example ever runs this `match arm` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1074:1: W-UNREACHED: no example ever runs this `for` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1077:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1091:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1092:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1096:1: W-UNREACHED: no example ever runs this `else` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1105:1: W-UNREACHED: no example ever runs this `match arm` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1108:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
```

## record
```
{
 "arm": "file",
 "task": "tb",
 "calls": 1,
 "read": 41579,
 "wrote": 1167,
 "sec": 6.738343715667725,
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
