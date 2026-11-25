// node tests/wasm/check.js FILE.wasm — exits 0 when calls, Unicode and traps behave
const D = require("../../dovod/wasm/dovod_wasm.js");
D.load(require("fs").readFileSync(process.argv[2])).then(dv => {
  const ok = [];
  ok.push(dv.call("twice", "Привет ", "мир") === "Привет Привет мир");
  try { dv.call("short", "длинный"); ok.push(false); } catch (e) { ok.push(e.name === "DovodTrap" && /need failed/.test(e.message)); }
  ok.push(dv.call("short", "xy") === "yx");                       // still works after a trap
  ok.push(JSON.stringify(dv.names.sort()) === '["short","twice"]');
  process.exit(ok.every(Boolean) ? 0 : 1);
}).catch(() => process.exit(2));
