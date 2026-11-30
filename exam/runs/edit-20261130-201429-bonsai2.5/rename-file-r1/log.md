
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

## assistant (32668 read, 99 wrote)


## CONTEXT OVERFLOW
{"error":{"code":400,"message":"request (32784 tokens) exceeds the available context size (32768 tokens), try increasing it","type":"exceed_context_size_error","n_prompt_tokens":32784,"n_ctx":32768}}

## record
```
{
 "arm": "file",
 "task": "rename",
 "calls": 1,
 "read": 32668,
 "wrote": 99,
 "sec": 1.8612990379333496,
 "needs": 0,
 "attempts": 1,
 "checked": false,
 "hidden": 0,
 "hidden_total": 3,
 "absent_ok": null,
 "overflow": "{\"error\":{\"code\":400,\"message\":\"request (32784 tokens) exceeds the available context size (32768 tokens), try increasing it\",\"type\":\"exceed_context_size_error\",\"n_prompt_tokens\":32784,\"n_ctx\":32768}}",
 "pass": false
}
```
