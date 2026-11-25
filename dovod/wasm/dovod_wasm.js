// Dovod in a web page: the loader for a module built with `dovod build F.dv --target wasm --export f,g`.
//   const dv = await DovodWasm.load(bytesOrUrl);   // ArrayBuffer/Uint8Array, or a URL to fetch
//   const text = dv.call("f", "arg1", "arg2");     // pure Text -> Text; throws DovodTrap on a trap
// Text crosses as UTF-8. Effects are not available in the page (no files, no console input); print goes to
// console.log. After a trap the instance keeps working (memory of the interrupted call is not reclaimed).
(function (root) {
  class DovodTrap extends Error { constructor(m) { super(m); this.name = "DovodTrap"; } }
  const enc = new TextEncoder(), dec = new TextDecoder();

  function wasi(getMem) {
    const ENOSYS = 52, EBADF = 8;
    let line = "";
    return {
      fd_write(fd, iovs, n, nwritten) {
        const m = getMem(), dv = new DataView(m.buffer);
        let total = 0;
        for (let i = 0; i < n; i++) {
          const p = dv.getUint32(iovs + 8 * i, true), l = dv.getUint32(iovs + 8 * i + 4, true);
          line += dec.decode(new Uint8Array(m.buffer, p, l)); total += l;
        }
        let k;
        while ((k = line.indexOf("\n")) >= 0) { (fd === 2 ? console.warn : console.log)(line.slice(0, k)); line = line.slice(k + 1); }
        dv.setUint32(nwritten, total, true);
        return 0;
      },
      clock_time_get(_id, _prec, out) {
        new DataView(getMem().buffer).setBigUint64(out, BigInt(Math.round(Date.now() * 1e6)), true); return 0;
      },
      random_get(p, n) { crypto.getRandomValues(new Uint8Array(getMem().buffer, p, n)); return 0; },
      args_sizes_get(a, b) { const dv = new DataView(getMem().buffer); dv.setUint32(a, 0, true); dv.setUint32(b, 0, true); return 0; },
      args_get() { return 0; },
      environ_sizes_get(a, b) { const dv = new DataView(getMem().buffer); dv.setUint32(a, 0, true); dv.setUint32(b, 0, true); return 0; },
      environ_get() { return 0; },
      proc_exit(c) { throw new DovodTrap("program exited with code " + c); },
      fd_close() { return 0; }, fd_seek() { return EBADF; }, fd_fdstat_get() { return EBADF; },
      fd_read() { return EBADF; }, fd_prestat_get() { return EBADF; }, fd_prestat_dir_name() { return EBADF; },
      _nosys() { return ENOSYS; },
    };
  }

  async function load(src) {
    let bytes = src;
    if (typeof src === "string") bytes = await (await fetch(src)).arrayBuffer();
    const mod = await WebAssembly.compile(bytes);
    let mem = null;
    const w = wasi(() => mem);
    const imports = { env: { dv_trap(p, n) { throw new DovodTrap(dec.decode(new Uint8Array(mem.buffer, p, n))); } } };
    for (const im of WebAssembly.Module.imports(mod)) {
      if (im.kind !== "function" || im.module === "env") continue;
      imports[im.module] = imports[im.module] || {};
      imports[im.module][im.name] = w[im.name] || w._nosys;
    }
    const inst = await WebAssembly.instantiate(mod, imports);
    const ex = inst.exports;
    mem = ex.memory;
    if (ex._initialize) ex._initialize();
    const names = Object.keys(ex).filter(k => k.startsWith("dv_call_")).map(k => k.slice(8));
    function call(name, ...args) {
      const fn = ex["dv_call_" + name];
      if (!fn) throw new Error("not exported: " + name + " (exported: " + names.join(", ") + ")");
      if (args.length !== fn.length) throw new Error(name + " takes " + fn.length + " Text arguments, got " + args.length);
      const lens = args.map((a, k) => {
        const b = enc.encode(String(a)), p = ex.dv_in(k, b.length);
        new Uint8Array(mem.buffer, p, b.length).set(b);
        return b.length;
      });
      const n = fn(...lens);
      return dec.decode(new Uint8Array(mem.buffer, ex.dv_out_ptr(), n));
    }
    return { call, names, exports: ex, memory: () => mem };
  }
  const api = { load, DovodTrap };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else root.DovodWasm = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
