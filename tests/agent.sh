#!/bin/sh
# `dovod context` / `dovod replace` (agent editing): run on a copy, never on the fixtures themselves
cd "$(dirname "$0")/.." || exit 1
fail=0
D=$(mktemp -d) || exit 1
trap 'rm -f "$D"/*.dv "$D"/*.dovod-tmp; rmdir "$D"' EXIT
cp tests/agent/base.dv "$D/p.dv"
out=$(bin/dovod context "$D/p.dv" greet)
echo "$out" | grep -q "^fn greet(name: Text) -> Text" || { echo "FAIL: context: no source of greet"; fail=1; }
echo "$out" | grep -q "p.dv:16 in \`main\`: print(greet(a\[0\]))" || { echo "FAIL: context: call site in main"; fail=1; }
echo "$out" | grep -q "self-checked, examples 2/2" || { echo "FAIL: context: status"; fail=1; }
bin/dovod context "$D/p.dv" greet --callers | grep -q "^// --- caller .main. in full" || { echo "FAIL: context --callers"; fail=1; }
bin/dovod context "$D/p.dv" greet | grep -q "in full" && { echo "FAIL: context without --callers shows callers in full"; fail=1; }
bin/dovod context "$D/p.dv" gret 2>&1 | grep -q "did you mean .greet." || { echo "FAIL: context: unknown name hint"; fail=1; }
# a wrong change: example fails -> not written, file untouched
out=$(bin/dovod replace "$D/p.dv" tests/agent/two.dv 2>&1) && { echo "FAIL: replace: wrong change passed"; fail=1; }
echo "$out" | grep -q "fn twice: added" || { echo "FAIL: replace: plan"; fail=1; }
echo "$out" | grep -q "NOT written" || { echo "FAIL: replace: should refuse to write"; fail=1; }
cmp -s tests/agent/base.dv "$D/p.dv" || { echo "FAIL: replace wrote a failing file"; fail=1; }
# a signature change without its caller: the caller is named as not changed by you
out=$(bin/dovod replace "$D/p.dv" tests/agent/sig.dv --dry 2>&1)
echo "$out" | grep -q "in \`main\` (you did not change it" || { echo "FAIL: replace: broken caller not named"; fail=1; }
echo "$out" | grep -q "E-ARGS" || { echo "FAIL: replace: E-ARGS"; fail=1; }
# signature + caller in one go -> written; the file head comment stays
{ cat tests/agent/sig.dv; printf '\nfn main() uses io, env {\n  let a = args()\n  if len(a) > 0 {\n    print(greet(a[0], "!"))\n  } else {\n    print(greet("", "!"))\n  }\n}\n'; } > "$D/new.dv"
sha=$(sha256sum "$D/p.dv" | cut -c1-16)
bin/dovod replace "$D/p.dv" "$D/new.dv" --base deadbeef >/dev/null 2>&1; [ $? = 3 ] || { echo "FAIL: replace: stale --base not refused"; fail=1; }
out=$(bin/dovod replace "$D/p.dv" "$D/new.dv" --base "$sha" --accept-change 2>&1) || { echo "FAIL: replace: good change refused"; echo "$out"; fail=1; }
echo "$out" | grep -q "^written" || { echo "FAIL: replace: not written"; fail=1; }
bin/dovod check "$D/p.dv" >/dev/null 2>&1 || { echo "FAIL: replace: written file does not check"; fail=1; }
[ "$(grep -c '^fn ' "$D/p.dv")" = 2 ] || { echo "FAIL: replace: duplicated functions"; fail=1; }
head -1 "$D/p.dv" | grep -q "^// The smallest" || { echo "FAIL: replace: head comment lost"; fail=1; }
# --drop: removing a function that is still called is refused
bin/dovod replace "$D/p.dv" /dev/null --drop greet --dry 2>&1 | grep -q "unknown function .greet." || { echo "FAIL: replace --drop"; fail=1; }
# hints: a function that callers no longer use (a rename without --drop), a new one nobody calls
printf 'fn welcome(name: Text) -> Text\n  ex welcome("world") == "Hello, world!"\n  ex welcome("") == "Hello, stranger!"\n{\n  if len(name) == 0 {\n    return "Hello, stranger!"\n  }\n  return "Hello, " + name + "!"\n}\n\nfn main() uses io, env {\n  let a = args()\n  if len(a) > 0 {\n    print(welcome(a[0], "!"))\n  } else {\n    print(welcome(""))\n  }\n}\n' > "$D/ren.dv"
sed -i 's/welcome(a\[0\], "!")/welcome(a[0])/' "$D/ren.dv"
out=$(bin/dovod replace "$D/p.dv" "$D/ren.dv" --dry 2>&1)
echo "$out" | grep -q "^  .greet. was called by main; now nothing calls it" || { echo "FAIL: replace: rename leftover hint"; echo "$out"; fail=1; }
bin/dovod replace "$D/p.dv" "$D/ren.dv" --drop greet --dry 2>&1 | grep -q "nothing calls it" && { echo "FAIL: replace: hint despite --drop"; fail=1; }
# --json
bin/dovod replace "$D/p.dv" tests/agent/two.dv --dry --json 2>&1 | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["written"] is False and d["errors"] and d["errors"][0]["function"]' \
  || { echo "FAIL: replace --json"; fail=1; }
[ $fail = 0 ] && echo "agent tests passed"
exit $fail
