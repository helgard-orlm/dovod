#!/bin/bash
# Real-disk test of module `disk` + examples/sdcard.dv on SIMULATED fake memory cards (Linux, root,
# device-mapper). Creates dm devices dvtest_* over loop devices over files in a mktemp folder and removes
# exactly those afterwards. Usage: sudo tests/disk_fake.sh
set -u
cd "$(dirname "$0")/.."
[ "$(id -u)" = 0 ] || { echo "needs root"; exit 2; }
command -v dmsetup >/dev/null || { echo "needs dmsetup"; exit 2; }
T=$(mktemp -d); fail=0; LOOPS=(); DMS=()
cleanup() {
  for d in "${DMS[@]}"; do dmsetup remove "$d" 2>/dev/null; done
  for l in "${LOOPS[@]}"; do losetup -d "$l" 2>/dev/null; done
  rm -f "$T"/*.img "$T"/sdcard "$T"/fill.bin "$T"/back.bin "$T"/SDCard-log.txt; rmdir "$T"
}
trap cleanup EXIT
bin/dovod build examples/sdcard.dv -o "$T/sdcard" >/dev/null || { echo "FAIL: build"; exit 1; }
R=524288; C=$((4 * R))                                    # real 256 MiB, claimed 1 GiB (sectors)
mk() { truncate -s 256M "$T/$1.img"; losetup -f --show "$T/$1.img"; }
l=$(mk wrap); LOOPS+=("$l"); printf "0 $R linear $l 0\n$R $R linear $l 0\n$((2*R)) $R linear $l 0\n$((3*R)) $R linear $l 0\n" | dmsetup create dvtest_wrap && DMS+=(dvtest_wrap)
l=$(mk lost); LOOPS+=("$l"); printf "0 $R linear $l 0\n$R $((3*R)) zero\n" | dmsetup create dvtest_lost && DMS+=(dvtest_lost)
l=$(mk lost201); LOOPS+=("$l"); printf "0 $((201 * 2048)) linear $l 0\n$((201 * 2048)) $((C - 201 * 2048)) zero\n" | dmsetup create dvtest_lost201 && DMS+=(dvtest_lost201)
l=$(mk ok); LOOPS+=("$l"); printf "0 $R linear $l 0\n" | dmsetup create dvtest_ok && DMS+=(dvtest_ok)
l=$(mk odd); LOOPS+=("$l"); O=$((201 * 2048)); tbl=""; s=0
while [ $s -lt $C ]; do n=$O; [ $((s + n)) -gt $C ] && n=$((C - s)); tbl+="$s $n linear $l 0\n"; s=$((s + n)); done
printf "$tbl" | dmsetup create dvtest_odd && DMS+=(dvtest_odd)
run() { (cd "$T" && DOVOD_DISK_TEST=dvtest ./sdcard --run "$1" "/dev/mapper/dvtest_$2" --yes 2>&1) | grep -o 'real_bytes=[0-9]* how=[a-z]* kind=[a-z]*'; }
expect() { local got; got=$(run "$1" "$2"); [ "$got" = "$3" ] && echo "ok   $1 $2: $got" || { echo "FAIL $1 $2: got '$got', want '$3'"; fail=1; }; }
expect quick wrap "real_bytes=268435456 how=quick kind=mirror"
expect quick lost "real_bytes=268435456 how=quick kind=lost"
expect quick ok   "real_bytes=268435456 how=quick kind="
expect quick lost201 "real_bytes=210763776 how=quick kind=lost"   # a boundary between grid points: found by halving
expect full wrap  "real_bytes=268435456 how=full kind=mirror"
expect full lost  "real_bytes=268435456 how=full kind=lost"
expect full ok    "real_bytes=268435456 how=full kind="
expect full odd   "real_bytes=210763776 how=full kind=mirror"       # 201 MiB, not a power of two
# the quick test is known to miss a modulo-201-MiB fake (it reports more); a repair must still be exact
expect fix odd    "real_bytes=210763776 how=full kind=mirror"
expect fix wrap   "real_bytes=268435456 how=full kind=mirror"
for n in odd wrap; do
  L=$(losetup -f --show -o 4194304 "/dev/mapper/dvtest_$n")
  fsck.fat -n "$L" >/dev/null 2>&1 && echo "ok   fsck $n" || { echo "FAIL fsck $n"; fail=1; }
  if command -v mcopy >/dev/null; then                      # fill the new partition to the last cluster
    cl=$(fsck.fat -n -v "$L" 2>/dev/null | awk '/data clusters/{print $1}')
    if [ -n "$cl" ]; then
      head -c $(( (cl - 2) * 2048 )) /dev/urandom > "$T/fill.bin"
      mcopy -i "$L" "$T/fill.bin" ::fill.bin 2>/dev/null
      losetup -d "$L"; echo 3 > /proc/sys/vm/drop_caches
      L=$(losetup -f --show -o 4194304 "/dev/mapper/dvtest_$n")
      mcopy -i "$L" ::fill.bin "$T/back.bin" 2>/dev/null
      cmp -s "$T/fill.bin" "$T/back.bin" && echo "ok   full partition of $n keeps its data" || { echo "FAIL data on repaired $n"; fail=1; }
      rm -f "$T/fill.bin" "$T/back.bin"
    else
      echo "FAIL: no cluster count on $n"; fail=1
    fi
  fi
  losetup -d "$L"
done
(cd "$T" && ./sdcard --run wipe /dev/mapper/dvtest_ok --yes >/dev/null 2>&1)      # not listed without DOVOD_DISK_TEST: refused
cmp -s -n 4096 /dev/mapper/dvtest_ok /dev/zero && { echo "FAIL: an unlisted disk was wiped"; fail=1; } || echo "ok   unlisted disk refused"
(cd "$T" && DOVOD_DISK_TEST=dvtest ./sdcard --run wipe /dev/mapper/dvtest_ok --yes >/dev/null 2>&1)
grep -q "← ok" "$T/SDCard-log.txt" && grep -q "=== старт (консоль)" "$T/SDCard-log.txt" && echo "ok   log written" || { echo "FAIL: no log"; fail=1; }
[ -n "${KEEP_LOG:-}" ] && cp "$T/SDCard-log.txt" "$KEEP_LOG"
cmp -s -n 268435456 /dev/mapper/dvtest_ok /dev/zero && echo "ok   wipe" || { echo "FAIL wipe"; fail=1; }
[ $fail = 0 ] && echo "disk_fake: all passed" || { echo "disk_fake: FAILED"; exit 1; }
