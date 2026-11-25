# Dovod in a web page — `--target wasm`

    dovod build engine.dv --target wasm --export step,score -o engine.wasm

The program's examples run at build time as always; the `.wasm` holds the compiled program without them.
Only **pure functions whose parameters and result are all `Text`** can be exported (at most 8 parameters):
the page and the program exchange text — a line format, JSON (`use json`), whatever the program parses.
`main` is not run (it may still exist for the command line). Effects are not available in the page.

The page side is `dovod/wasm/dovod_wasm.js` (plain script, no dependencies; also works in Node):

    <script src="dovod_wasm.js"></script>
    <script>
      const dv = await DovodWasm.load("engine.wasm");    // or an ArrayBuffer / Uint8Array
      const out = dv.call("step", worldText, "3");       // Text in, Text out
    </script>

A trap (failed `need`/`give`, index out of range, `trap(...)`) is thrown into JavaScript as a
`DovodTrap` with the message and the source line; the instance keeps working afterwards.

Needs on the build machine: `clang`, `wasm-ld` (package lld) and `wasi-libc` (Debian/Parrot:
`apt install clang lld wasi-libc`). The C runtime and the loader are outside the evidence, as with
every target: `dovod trust` lists what the examples cannot reach.
