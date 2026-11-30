
## user
`dovod context prog.dv piece_len --callers` printed:
```
// context of `piece_len` in prog.dv — what you need to change it, bodies of other functions left out
// file sha256 826e06c903203e1f  (`dovod replace prog.dv NEW.dv --base 826e06c903203e1f` refuses if the file changed)

// --- `piece_len` itself — prog.dv:149–155: self-checked, examples 2/2, blocks run 1/1
fn piece_len(at: Int, upto: Int) -> Int
  need at < upto
  ex piece_len(0, 9437184) == 4194304
  ex piece_len(8388608, 9437184) == 1048576
{
  return min(disk_chunk, upto - at)
}

// --- types and constants it uses
const disk_chunk: Int = 4194304                    // the largest single transfer

// --- who calls `piece_len` (3 function(s)) — call sites
prog.dv:527 in `fix_plan`: out.push(OpZero(at: p, n: piece_len(p, sys_end)))
prog.dv:166 in `full_plan`: out.push(OpFill(at: p, n: piece_len(p, upto)))
prog.dv:170 in `full_plan`: out.push(OpCheck(at: q, n: piece_len(q, upto)))
prog.dv:181 in `wipe_plan`: out.push(OpZero(at: p, n: piece_len(p, upto)))

// --- caller `fix_plan` in full — prog.dv:512–540: self-checked, examples 8/8, blocks run 2/2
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
    out.push(OpZero(at: p, n: piece_len(p, sys_end)))
  }
  out.push(OpPut(at: a, data: fat_boot(f, sig)))
  out.push(OpPut(at: a + 512, data: fat_info(f)))
  out.push(OpPut(at: a + 6 * 512, data: fat_boot(f, sig)))
  out.push(OpPut(at: a

## assistant (9080 read, 12000 wrote)


## user
No code block found. Answer with ONE fenced code block that holds ONLY the definitions you change or add, each one complete
(a `fn` with its contract lines, examples and body; a `record`, `enum` or `const`). Each replaces the item
of the same name in prog.dv; items you leave out stay exactly as they are. To delete an item, put the line
`// DROP name` inside the block. Keep or update the examples of every function you change: they are run.

## assistant (9196 read, 2634 wrote)
```dovod
fn piece_len(at: Int, upto: Int, step: Int) -> Int
  need at < upto and step > 0
  ex piece_len(0, 9437184, 4194304) == 4194304
  ex piece_len(8388608, 9437184, 4194304) == 1048576
{
  return min(step, upto - at)
}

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
```

## result of attempt 2: OK
```
replace prog.dv:
  fn piece_len: replaced (was lines 149–155)
  fn fix_plan: replaced (was lines 512–540)
  fn full_plan: replaced (was lines 158–173)
  fn wipe_plan: replaced (was lines 175–186)
check before: OK: 71 function(s), 219 example(s) passed
check after:  OK: 71 function(s), 219 example(s) passed
changes:
  piece_len: unchanged — self-checked, examples 2/2, blocks run 1/1
  full_plan: unchanged — self-checked, examples 1/1, blocks run 3/3
  full_plan: proof 1/3 claims hold for every input, 2 open
  wipe_plan: unchanged — self-checked, examples 1/1, blocks run 2/2
  wipe_plan: proof 1/2 claims hold for every input, 1 open
  fix_plan: unchanged — self-checked, examples 8/8, blocks run 2/2
  fix_plan: proof 4/5 claims hold for every input, 1 open
written; file sha256 now 0497235708d7aa79
```

## record
```
{
 "arm": "callers",
 "task": "step",
 "calls": 2,
 "read": 18276,
 "wrote": 14634,
 "sec": 124.25612568855286,
 "needs": 0,
 "attempts": 2,
 "checked": true,
 "hidden": 5,
 "hidden_total": 5,
 "absent_ok": true,
 "hidden_detail": "[]",
 "pass": true
}
```
