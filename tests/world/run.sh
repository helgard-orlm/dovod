#!/bin/sh
# Examples of functions with effects (tests/world/*.dv), and what is remembered between checks (dovod/cache.py).
cd "$(dirname "$0")/../.." || exit 1
fail=0
bad() { echo "FAIL: world: $1"; fail=1; }
has() { echo "$out" | grep -qF -- "$1" || bad "no \"$1\""; }
t=$(mktemp -d)
export DOVOD_CACHE=0
out=$(bin/dovod check tests/world/good.dv 2>&1) || bad "good.dv does not pass"
has "14 example(s) passed"
out=$(DOVOD_CFLAGS="-fsanitize=address,undefined -g" bin/dovod check tests/world/good.dv 2>&1) || bad "good.dv under sanitizers: $out"
out=$(bin/dovod check tests/world/bad.dv 2>&1) && bad "bad.dv passes"
has 'got file "a" = "new", expected "old"'
has 'got printed ["hello"], expected ["hello", "bye"]'
has 'got no file "a", expected "x"'
has 'passes when `idle` does nothing'
has 'passes when `taut` does nothing'
out=$(bin/dovod check tests/world/bad_static.dv 2>&1) && bad "bad_static.dv passes"
has '`pure_world` has no effects'
has '`no_after` returns nothing'
has '`ex` must be pure but `now_ms` does `clock`'
has '`now` must be Int, got Text'
out=$(bin/dovod check tests/world/native.dv 2>&1) && bad "native.dv passes"
has 'an example has no stand-in for it'
out=$(bin/dovod check tests/world/bad_word.dv 2>&1) && bad "bad_word.dv passes"
has 'unknown word `time` in `with`'
# the real disk is neither read nor written
echo real > "$t/real.txt"
printf 'fn f(p: Text) -> Text\n  uses fs_read, fs_write\n  ex f("%s") == "none" after files {"%s": "x"}\n{\n  let t = or_else(read_file(p), "none")\n  let _ok = write_file(p, "x")\n  return t\n}\n' "$t/real.txt" "$t/real.txt" > "$t/disk.dv"
bin/dovod check "$t/disk.dv" >/dev/null 2>&1 || bad "an example reads the real disk"
[ "$(cat "$t/real.txt")" = real ] || bad "an example wrote to the real disk"

# remembered = fresh, word for word: the first run, the second, and one without the store
f=tests/prove/proofs.dv
bin/dovod check $f > "$t/fresh" 2>&1
DOVOD_CACHE="$t/c" bin/dovod check $f > "$t/first" 2>&1
DOVOD_CACHE="$t/c" bin/dovod check $f > "$t/second" 2>&1
cmp -s "$t/fresh" "$t/first" && cmp -s "$t/first" "$t/second" || bad "the store changes what check says"
[ -s "$t/c/cache.db" ] || bad "nothing was remembered"
# a store that is broken, or cannot be made, is the same as none
mkdir "$t/b" && echo garbage-garbage-garbage > "$t/b/cache.db"
DOVOD_CACHE="$t/b" bin/dovod check $f 2>&1 | cmp -s - "$t/fresh" || bad "a damaged store changes the outcome"
DOVOD_CACHE=/proc/nowhere bin/dovod check $f 2>&1 | cmp -s - "$t/fresh" || bad "a store that cannot be made changes the outcome"
# two at once
DOVOD_CACHE="$t/p" bin/dovod check $f > "$t/p1" 2>&1 & p1=$!
DOVOD_CACHE="$t/p" bin/dovod check $f > "$t/p2" 2>&1
wait $p1
cmp -s "$t/p1" "$t/fresh" && cmp -s "$t/p2" "$t/fresh" || bad "two checks at once disturb each other"
# a failing example must fail again
for i in 1 2; do DOVOD_CACHE="$t/c" bin/dovod check tests/world/bad.dv >/dev/null 2>&1 && bad "a remembered failure passes"; done
if python3 -c 'import z3' 2>/dev/null; then
  python3 tests/fuzz/fuzz_cache.py --seed 3 --edits 30 tests/fuzz/deps.dv > "$t/z" || bad "a remembered verdict differs: $(head -1 "$t/z")"
  for kind in fns body consts records; do
    python3 tests/fuzz/fuzz_cache.py --seed 3 --edits 45 --break $kind tests/fuzz/deps.dv | grep -q "^DIFFERS" || bad "a store blind to $kind went unnoticed"
  done
  python3 tests/fuzz/fuzz_cache.py --seed 5 --edits 60 --break enums,variants tests/fuzz/deps.dv | grep -q "^DIFFERS" || bad "a store blind to enums went unnoticed"
fi
rm -f "$t"/c/cache.db* "$t"/b/cache.db* "$t"/p/cache.db* "$t"/*.* "$t"/fresh "$t"/first "$t"/second "$t"/p1 "$t"/p2 "$t"/z
rmdir "$t"/c "$t"/b "$t"/p "$t"
[ $fail = 0 ] && echo "world and cache tests passed"
exit $fail
