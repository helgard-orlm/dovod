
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

## assistant (41584 read, 3067 wrote)
```dovod
fn piece_len(at: Int, upto: Int, step: Int) -> Int
  need at < upto and step > 0
  ex piece_len(0, 9437184, 4194304) == 4194304
  ex piece_len(8388608, 9437184, 4194304) == 1048576
  ex piece_len(0, 9437184, 1048576) == 1048576
{
  return min(step, upto - at)
}

// full test of [0, upto): fill from the end, read from the start
fn full_plan(upto: Int) -> List[Op]
  need upto > 0
  ex full_plan(5242880) == [OpFill(at: 4194304, n: 1048576), OpFill(at: 0, n: 4194304), OpFlush,
                            OpCheck(at: 0, n: 4194304), OpCheck(at: 4194304, n: 1048576)]
{
  let ps = pieces(0, upto)
  var out: List[Op] = []
  for p in reversed(ps) {
    out.push(OpFill(at: p, n: piece_len(p, upto, disk_chunk)))
  }
  out.push(OpFlush)
  for q in ps {
    out.push(OpCheck(at: q, n: piece_len(q, upto, disk_chunk)))
  }
  return out
}

fn wipe_plan(upto: Int) -> List[Op]
  need upto > 0
  ex wipe_plan(5242880) == [OpZero(at: 0, n: 4194304), OpZero(at: 4194304, n: 1048576), OpFlush, OpReread]
{
  var out: List[Op] = []
  for p in pieces(0, upto) {
    out.push(OpZero(at: p, n: piece_len(p, upto, disk_chunk)))
  }
  out.push(OpFlush)
  out.push(OpReread)
  return out
}

// everything written by a repair, in order
fn fix_plan(f: Fat, sig: Int) -> List[Op]
  need sig >= 0 and sig <= 4294967295
  ex len(fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)) == 13
  ex fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)[0] == OpZero(at: 0, n: 4194304)
  ex fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)[2] == OpZero(at: 8388608, n: 2048)
  ex fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)[3] == OpPut(at: 4194304, data: fat_boot(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5))
  ex fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)[7] == OpPut(at: 7358464, data: fat_head())
  ex fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)[8] == OpPut(at: 7873536, data: fat_head())
  ex fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)[9] == OpPut(at: 8388608, data: root_dir())
  ex fix_plan(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5)[10] == OpPut(at: 0, data: mbr(Fat(start: 8192, sectors: 516096, spc: 4, reserved: 6180, fatsz: 1006, clusters: 126976), 5))
{
  let a = f.start * 512
  let sys_end = (f.start + f.reserved + 2 * f.fatsz + f.spc) * 512     // boot area, both FATs, the root cluster
  var out: List[Op] = []
  for p in pieces(0, sys_end) {
    out.push(OpZero(at: p, n: piece_len(p, sys_end, disk_chunk)))
  }
  out.push(OpPut(at: a, data: fat_boot(f, sig)))
  out.push(OpPut(at: a + 512, data: fat_info(f)))
  out.push(OpPut(at: a + 6 * 512, data: fat_boot(f, sig)))
  out.push(OpPut(at: a + 7 * 512, data: fat_info(f)))
  out.push(OpPut(at: (f.start + f.reserved) * 512, data: fat_head()))
  out.push(OpPut(at: (f.start + f.reserved + f.fatsz) * 512, data: fat_head()))
  out.push(OpPut(at: (f.start + f.reserved + 2 * f.fatsz) * 512, data: root_dir()))
  out.push(OpPut(at: 0, data: mbr(f, sig)))                 // the partition table last: until then nothing is visible
  out.push(OpFlush)
  out.push(OpReread)
  return out
}
```

## result of attempt 1: OK
```
OK: 71 function(s), 220 example(s) passed, 20 warning(s)
module ui: 5 native function(s) (351 lines of C, targets: native, win64, win32); 11 Dovod function(s), 45 example(s) passed, strength 41/41
module disk: 17 native function(s) (429 lines of C, targets: native, win64, win32); 5 Dovod function(s), 14 example(s) passed, strength 20/33
module files: 10 native function(s) (165 lines of C, targets: native, win64, win32); 9 Dovod function(s), 28 example(s) passed, strength 41/42
strength: the examples notice 382 of 560 small changes to the code — `dovod weak` lists the 178 they miss
proofs: 45 of 120 claims hold for every input, 18 have a counterexample; 7 of 7 `while` loops shown to end — `dovod prove` lists them
prog.dv:850:1: W-UNREACHED: no example ever runs this `match arm` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:855:1: W-UNREACHED: no example ever runs this `match arm` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:865:1: W-UNREACHED: no example ever runs this `if` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:874:1: W-UNREACHED: no example ever runs this `if` block of `advance`
    fix: add an `ex` that reaches it
prog.dv:919:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:926:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:936:1: W-UNREACHED: no example ever runs this `match arm` block of `after_op`
    fix: add an `ex` that reaches it
prog.dv:981:1: W-UNREACHED: no example ever runs this `match arm` block of `update`
    fix: add an `ex` that reaches it
prog.dv:1017:1: W-UNREACHED: no example ever runs this `if` block of `drive_rows`
    fix: add an `ex` that reaches it
prog.dv:1050:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1052:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1054:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1067:1: W-UNREACHED: no example ever runs this `match arm` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1069:1: W-UNREACHED: no example ever runs this `for` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1072:1: W-UNREACHED: no example ever runs this `if` block of `card_box`
    fix: add an `ex` that reaches it
prog.dv:1086:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1087:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1091:1: W-UNREACHED: no example ever runs this `else` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1100:1: W-UNREACHED: no example ever runs this `match arm` block of `view`
    fix: add an `ex` that reaches it
prog.dv:1103:1: W-UNREACHED: no example ever runs this `if` block of `view`
    fix: add an `ex` that reaches it
```

## record
```
{
 "arm": "file",
 "task": "step",
 "calls": 1,
 "read": 41584,
 "wrote": 3067,
 "sec": 11.887603282928467,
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
