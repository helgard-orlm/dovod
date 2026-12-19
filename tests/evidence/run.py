"""Black-box regressions. All destructive test gestures target private copies."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
D = HERE.parents[1] / 'bin/dovod'


def run(*args, code=0):
    p = subprocess.run([D, *args], cwd=root, text=True, capture_output=True, timeout=40)
    assert p.returncode == code, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout


def data(*args, code=0):
    return json.loads(run(*args, '--json', code=code))


def put(file, src):
    (root / file).write_text(src, encoding='utf-8')


def proof():
    if not importlib.util.find_spec('z3'):
        print('Z3 absent, skipping proof tests')
        return
    review = HERE.parent / 'prove' / 'review.dv'
    verdict = data('prove', review, '--total')
    for kind in ('give', 'div'):
        assert any(c['kind'] == kind and c['confirmed'] and 'i=-1' in c['input']
                   for c in verdict['claims']), verdict
    checked = data('challenge', review, '--total')
    assert checked['total_functions'] == ['positive', 'use_it'], checked
    assert checked['tested'] == checked['passed'] > 0 and checked['rejected'] > 0, checked
    refused = data('challenge', review, 'size', '--total', code=2)
    assert not refused['ok'] and 'total' in refused['error'], refused
    assert 'size(-1)' in run('challenge', review, 'size', code=1)
    put('paths.dv', '''fn loopcut(i: Int) -> Int
  need i <= 3
  ex loopcut(1) == 1
{
  while i >= 0 and len(trim(slice("abc", 0, i))) > 0 { return i }
  return 1 / (i + 1)
}
fn postcut(i: Int) -> Int
  need i <= 3
  give len(trim(slice("abc", 0, i))) >= out
  ex postcut(2) == 0
{ return 1 / (i + 1) }
fn sibling(i: Int) -> Int
  need i <= 3
  ex sibling(1) == 1
{ return max(len(trim(slice("abc", 0, i))), 1 / (i + 1)) }
''')
    paths = data('prove', 'paths.dv', '--total')
    div = {c['fn']: c for c in paths['claims'] if c['kind'] == 'div'}
    for fn in ('loopcut', 'postcut'):
        assert div[fn]['confirmed'] and div[fn]['input'] == 'i=-1', paths
        assert paths['total'][fn], paths
    assert div['sibling']['status'] != 'proved', paths
    put('bytes.dv', '''fn mark(xs: List[Text], i: Int) -> Int
  need i >= 0 and i < len(xs) and i == 0
  give out == 0
  ex mark(["abc"], 0) == 0
{
  if xs[i] == "ёж" { return 1 }
  return 0
}
fn raw(t: Text) -> Int
  give out == 0
  ex raw("abc") == 0
{
  if len(t) == 1 and byte(t, 0) == 255 { return 1 }
  if len(t) == 91 and byte(t, 90) == 65 { return 2 }
  return 0
}
''')
    hits = [c['input'] for c in data('prove', 'bytes.dv')['claims'] if c['confirmed']]
    assert len(hits) == 3 and any('ёж' in x for x in hits) and 't=from_byte(255)' in hits, hits
    for name, kind in [('divide', 'div'), ('lazy', 'give')]:
        claims = data('prove', HERE / (name + '.dv'))['claims']
        bad = [x for x in claims if x['status'] == 'refuted']
        assert len(bad) == 1 and bad[0]['kind'] == kind and bad[0]['confirmed'], bad
    dynamic = (HERE / 'lazy.dv').read_text().split('fn pick')[0] + '''fn pick(x: Opt[Int], y: Int) -> Int
  give out > 0
  ex pick(some(1), 0) == 1
  ex pick(none, 1) == 1
{ return or_else(x, positive(y)) }
'''
    put('dynamic.dv', dynamic)
    found = {c['kind']: c for c in data('prove', 'dynamic.dv')['claims'] if c['confirmed']}
    assert 'x=none' in found['need']['input'] and 'x=some' in found['give']['input']
    put('both.dv', '''fn both(x: Int) -> Int
  give out > 0
  ex both(1) == 1
{ return 1 / x }
''')
    claims = data('prove', 'both.dv')['claims']
    assert any(c['kind'] == 'div' and c['confirmed'] for c in claims)
    put('shadow.dv', '''fn first(x: Int) -> Int
  need x >= 0
  give out > 0
  ex first(1) == 1
{
  let _y = 1 / x
  return x
}
''')
    claims = data('prove', 'shadow.dv')['claims']     # past the division, x is not zero
    assert any(c['kind'] == 'give' and c['status'] == 'proved' for c in claims), claims
    put('other.dv', '''fn first(m: Map[Text, Int], x: Int) -> Int
  need x >= 0
  give out > 0
  ex first({"a": 1}, 1) == 1
{
  let _y = m["a"]
  return x
}
''')
    report = data('prove', 'other.dv', '--total')
    claims = report['claims']
    assert any(x['why'].startswith('open:') for x in report['total']['first']), report
    assert 'fails:' not in run('prove', 'other.dv', '--total')
    assert any(c['kind'] == 'give' and not c['confirmed'] and c['other_trap'] for c in claims), claims
    (root / 'modules/own').mkdir(parents=True)
    put('modules/own/own.dv', '''module own

fn own_third(x: Int) -> Int
  ex own_third(9) == 3
{ return x / 3 }
''')
    put('beside.dv', '''use own
fn f(x: Int) -> Int
  ex f(9) == 3
{ return 27 / own_third(x) / 3 }
''')
    claims = data('prove', 'beside.dv')['claims']     # confirming a counterexample finds ./modules too
    assert any(c['kind'] == 'div' and c['confirmed'] for c in claims), claims
    put('keys.dv', '''fn size(x: Text) -> Int
  give out == 2
  ex size("a") == 2
{ return len({"b": 1, x: 2}) }
''')
    assert all(c['status'] != 'proved' for c in data('prove', 'keys.dv')['claims'] if c['kind'] == 'give')


def editing():
    original = 'fn twice(x: Int) -> Int\n  ex twice(2) == 4\n{ return x + x }\n'
    put('base.dv', original)
    put('other.dv', original.replace('4', '6').replace('x + x', 'x * 3'))
    for src, expr, status in [('other', 'twice(2) == 6', 'self-checked'),
                              ('base', 'true or twice(2) == 6', 'self-checked'),
                              ('base', 'twice(2) == 6', 'witness-failed'),
                              ('base', 'twice(2) == 4', 'witnessed')]:
        put('w.dv', f'use "{src}.dv"\nfn probe() -> Bool\n  ex probe()\n{{ return {expr} }}\n')
        report = data('trust', 'base.dv', '--witness', 'w.dv', '--strict',
                      code=0 if status == 'witnessed' else 1)
        assert report['functions'][0]['status'] == status, report
        assert report['witness_ok'] == (status == 'witnessed')
    put('w.dv', '''use "base.dv"
fn probe(b: Bool) -> Bool
  ex probe(false)
  ex probe(true)
{ return b or twice(2) == 4 }
''')
    assert data('trust', 'base.dv', '--witness', 'w.dv')['functions'][0]['witness'] == '1/1'
    r = data('replace', 'base.dv', 'other.dv', '--allow-errors', code=1)
    assert not r['written'] and 'got 6, expected 4' in str(r['evidence'])
    assert (root / 'base.dv').read_text() == original
    put('assume.dv', original.replace('ex twice(2) == 4', 'assume "later"'))
    assert not data('replace', 'base.dv', 'assume.dv', code=1)['written']
    assert data('replace', 'base.dv', 'other.dv', '--accept-change')['written']
    assert (root / 'base.dv').read_text() == (root / 'other.dv').read_text()


def ledger():
    put('faith.dv', '''fn oracle(n: Int) -> Int
  assume "unverified"
{ return n }
fn pre(n: Int) -> Int
  need oracle(n) > 0
  ex pre(1) == 1
{ return n }
fn post(n: Int) -> Int
  give oracle(out) == n
  ex post(1) == 1
{ return n }
fn via_example(n: Int) -> Int
  ex via_example(1) == oracle(1)
{ return n }
fn indirect(n: Int) -> Int
  ex indirect(1) == 1
{ return via_example(n) }
fn both(n: Int) -> Int
  ex both(1) == oracle(1)
{ return pre(n) }
''')
    rows = {r['name']: r for r in data('trust', 'faith.dv')['functions']}
    for name, row in rows.items():
        assert row['rests_on'] == ([] if name == 'oracle' else ['oracle']), row
        assert row['example_only'] == (['oracle'] if name in ('via_example', 'indirect') else []), row
    context = run('context', 'faith.dv', 'oracle')
    for name in ('pre', 'post', 'via_example'):
        assert f'in `{name}`' in context, context
    assert 'also calls itself' not in run('context', 'faith.dv', 'pre')


def conversion():
    put('bounds.dv', '''fn convert(x: Float) -> Int
  ex convert(-9223372036854775808.0) == (-9223372036854775807 - 1)
  ex convert(9223372036854774784.0) == 9223372036854774784
  ex convert(-1.75) == -1
{ return trunc(x) }
''')
    run('check', 'bounds.dv')
    for value in ('9223372036854775808.0', '-9223372036854777856.0'):
        put('outside.dv', 'use "bounds.dv"\nfn main() uses io { print(show(convert(' + value + '))) }\n')
        run('run', 'outside.dv', code=70)


def challenge():
    put('edge.dv', '''fn edge(x: Int, y: Int) -> Int
  need 40 < x and y < -50
  ex edge(42, -52) == 1
{ return 1 / max(x - 41, -51 - y) }
fn named(t: Text) -> Text
  need t == "ok"
  ex named("ok") == "ok"
{ return t }
fn width(xs: List[Int]) -> Int
  need len(xs) == 3
  ex width([1, 2, 3]) == 3
{ return len(xs) }
''')
    r = data('challenge', 'edge.dv', '--limit', '1', code=1)
    assert r['tested_by_function'] == {'edge': 1, 'named': 1, 'width': 1}, r
    assert r['failures'][0]['call'] == 'edge(41, -51)', r
    put('fair.dv', ''.join(f'fn same{i}(x: Int, y: Int) -> Bool\n  ex same{i}(37,37)\n'
                           '{ return x == y }\n' for i in range(17)))
    fair = data('challenge', 'fair.dv', code=2)
    assert fair['tested'] == 1024 and not fair['skipped'] and len(fair['truncated']) == 17, fair
    assert set(fair['tested_by_function'].values()) == {60, 61}, fair
    src = (HERE / 'divide.dv').read_text()
    put('p.dv', src)
    for _ in range(2):
        r = data('challenge', 'p.dv', 'count', '--save', 'cases', code=1)
        assert r['rejected'] and {f['call'] for f in r['failures']} == {'count(0)', 'count(9223372036854775807)'}
    assert len(list((root / 'cases').glob('*.dv'))) == 2
    assert len(data('check', 'p.dv', '--cases', 'cases', code=1)['errors']) == 2
    put('p.dv', src.replace('10 / (len(m) - 1 + x)', '10 / len(m)'))
    assert data('check', 'p.dv', '--cases', 'cases')['ok']
    assert data('check', 'base.dv', '--cases', 'cases', code=1)['errors'][0]['code'] == 'E-CASES'
    rows = data('challenge', HERE.parents[1] / 'examples/prices.dv', 'row')
    assert rows['tested'] and rows['rejected'] and not rows['skipped']
    put('loop.dv', '''fn loop(n: Int) -> Int
  ex loop(1) == 1
{
  while n == 0 { }
  return n
}
''')
    assert data('challenge', 'loop.dv', '--limit', '2', code=2)['limited'] == 1


def simulate():
    put('mix.dv', '''fn main() uses io, env, clock, rand {
  print(args()[0] + or_else(read_line(), "bad"))
  print(show(now_ms()))
  print(show(rand_int(3, 5)))
}
''')
    put('mix.json', json.dumps(dict(args=['abc'], stdin='123\n', now_ms=4, expect_stdout='abc123\n4\n3\n')))
    run('simulate', 'mix.dv', 'mix.json')
    put('data', 'host file')
    run('simulate', HERE / 'sim.dv', HERE / 'full.json')
    put('normal.json', json.dumps(dict(expect_files={'data': 'new'}, expect_stdout='missing\ntrue\nnew\n')))
    run('simulate', HERE / 'sim.dv', 'normal.json')
    assert (root / 'data').read_text() == 'host file'
    run('simulate', HERE / 'net.dv', HERE / 'net.json')
    put('empty.json', '{}')
    run('simulate', HERE / 'net.dv', 'empty.json', code=1)
    put('bad.json', '{"disk_ful":true}')
    run('simulate', HERE / 'sim.dv', 'bad.json', code=2)
    put('bad.json', '{"expect_stdout":"wrong"}')
    run('simulate', HERE / 'sim.dv', 'bad.json', code=1)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    proof()
    ledger()
    conversion()
    editing()
    challenge()
    simulate()
    print('evidence tests passed')
