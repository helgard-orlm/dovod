"""Dovod: proofs and example runs remembered between checks.

A verdict about a function depends on what the prover read to reach it, and on nothing else. So the prover
looks at the program through `Reads`, which writes down every name it asks for (a callee's contract, a helper's
body, a type, a constant, and also "there is no such name"). A remembered verdict is used only when
  * the function itself is the same (positions in the file do not count),
  * everything that was read is still the same, and
  * the prover (its source) and Z3 are the same.
Nothing here guesses dependencies from the text of the program.

A run of the examples depends on the generated C and on what it is linked with; the same bytes, the same outcome
(examples touch nothing outside: rt_sim.h).

The store is a file of the user, not of the project: ~/.cache/dovod/cache.db ($DOVOD_CACHE moves it;
DOVOD_CACHE=0 turns it off). Any trouble with it means "not remembered", never an error. Only the command line
turns it on (see cli.main): code that patches the prover, like tests/fuzz/sabotage.py, never shares verdicts.
"""
import hashlib
import json
import os
import sqlite3
import time

VERSIONS = 6             # the same function with other callees (branches, copies of a project): kept side by side
KEEP_DAYS, MAX_ROWS, MAX_RUNS = 60, 20000, 300
ON = False               # see above: the command line sets it
POSITION = ('file', 'line', 'col', 'end_line', 'exs', 'assume')     # not read by the prover


class NotPlain(Exception):
    """Something without a stable text form: do not remember this function."""


def flat(x, out, nodes):
    """A stable text form of an AST (without positions), and its nodes in the same order."""
    if hasattr(x, 'k') and hasattr(x, '__dict__'):
        nodes.append(x)
        out.append('<' + x.k)
        for name in sorted(x.__dict__):
            if name != 'k' and name not in POSITION:
                out.append(name)
                flat(x.__dict__[name], out, nodes)
        out.append('>')
    elif isinstance(x, (list, tuple)):
        out.append('[')
        for y in x:
            flat(y, out, nodes)
        out.append(']')
    elif x is None or isinstance(x, (bool, int, float, str)):
        out.append(type(x).__name__ + repr(x))
    else:
        raise NotPlain(type(x).__name__)


def digest(*parts):
    out = []
    for p in parts:
        flat(p, out, [])
    return hashlib.sha256('\x00'.join(out).encode('utf-8', 'surrogatepass')).hexdigest()[:32]


def fn_nodes(f, own):
    """The nodes a verdict may point at: all of the function itself, only the contracts of another one."""
    nodes = []
    n = f.node
    flat([n.needs, n.gives, n.body if own else None], [], nodes)
    return nodes


class Look:
    """A dict of the checker that remembers which names were asked for."""

    def __init__(self, table, kind, log):
        self.table, self.kind, self.log = table, kind, log

    def get(self, name, default=None):
        self.log.add((self.kind, name))
        return self.table.get(name, default)

    def __contains__(self, name):
        self.log.add((self.kind, name))
        return name in self.table

    def __getitem__(self, name):
        self.log.add((self.kind, name))
        return self.table[name]


class Reads:
    """The program as one function's proof sees it."""
    TABLES = ('fns', 'records', 'enums', 'variants', 'consts')

    def __init__(self, ck):
        self.log = set()
        for t in self.TABLES:
            setattr(self, t, Look(getattr(ck, t), t, self.log))

    def body(self, name):        # the prover looks into this helper, not only at its contract
        self.log.add(('body', name))


def content(ck, kind, name, inlinable, memo):
    """Digest of what the prover can learn by asking for this name."""
    key = (kind, name)
    if key not in memo:
        x = ck.fns.get(name) if kind == 'body' else getattr(ck, kind).get(name)
        if x is None:
            memo[key] = 'none'
        elif kind == 'fns':
            n = x.node
            memo[key] = digest(x.params, x.ret, sorted(x.uses), bool(n.extern), n.needs, n.gives, inlinable(x))
        elif kind == 'body':
            memo[key] = digest(x.node.body)
        elif kind == 'consts':
            memo[key] = digest(x.ty, x.value)
        else:
            memo[key] = digest(x)
    return memo[key]


OB = ('kind', 'what', 'status', 'model', 'args', 'candidate', 'contract', 'trivial', 'exact')


def connect():
    """The store, or None: turned off, or not usable (then nothing is remembered)."""
    where = os.environ.get('DOVOD_CACHE', '')
    if not ON or where == '0':
        return None
    root = where or os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'), 'dovod')
    try:
        os.makedirs(root, mode=0o700, exist_ok=True)
        db = sqlite3.connect(os.path.join(root, 'cache.db'), timeout=2)
        db.execute('pragma journal_mode=wal')
        db.execute('pragma synchronous=off')      # a lost entry costs a second proof, nothing else
        db.execute('create table if not exists proofs (fn text, reads text, result text, used integer, '
                   'primary key (fn, reads))')
        db.execute('create table if not exists runs (id text primary key, output text, used integer)')
        return db
    except (sqlite3.Error, OSError):
        return None


def run_id(csrc, cc, links, bounded):
    """What decides the outcome of the examples: the C text, the compiler, the libraries, the limits."""
    parts = [csrc, str(bounded)]
    try:
        for f in [cc] + [x for x in links if not x.startswith('-')]:
            st = os.stat(f)
            parts += [os.path.realpath(f), str(st.st_size), str(st.st_mtime_ns)]
    except (OSError, TypeError):
        return None
    parts += [x for x in links if x.startswith('-')]
    return hashlib.sha256('\x00'.join(parts).encode('utf-8', 'surrogatepass')).hexdigest()


def recall_run(key):
    db = connect() if key else None
    if db is None:
        return None
    try:
        with db:
            row = db.execute('select output from runs where id = ?', (key,)).fetchone()
            if row:
                db.execute('update runs set used = ? where id = ?', (time.time_ns(), key))
        db.close()
        return row and row[0].split('\n')
    except sqlite3.Error:
        return None


def remember_run(key, lines):
    db = connect() if key else None
    if db is None:
        return
    try:
        with db:
            db.execute('insert or replace into runs values (?, ?, ?)', (key, '\n'.join(lines), time.time_ns()))
            db.execute('delete from runs where id not in (select id from runs order by used desc limit ?)', (MAX_RUNS,))
        db.close()
    except sqlite3.Error:
        pass


class Cache:
    """One run's view of the store: lookups for a checked program, new verdicts written at the end."""

    def __init__(self, version):
        self.version = version
        self.hits = self.misses = 0
        self.new = []
        self.db = connect()

    def begin(self, ck, inlinable):
        self.ck, self.inlinable, self.memo = ck, inlinable, {}

    def key(self, f):
        n = f.node
        return digest(self.version, f.name, f.params, f.ret, sorted(f.uses), n.needs, n.gives, n.body)

    def lookup(self, f):
        """The remembered result as plain data with real nodes put back, or None."""
        if self.db is None:
            return None
        try:
            key = self.key(f)
            for reads, result in self.db.execute('select reads, result from proofs where fn = ? order by used desc', (key,)):
                if all(content(self.ck, k, n, self.inlinable, self.memo) == d for k, n, d in json.loads(reads)):
                    r = self.unpack(json.loads(result), f.name)
                    self.db.execute('update proofs set used = ? where fn = ? and reads = ?', (int(time.time()), key, reads))
                    self.hits += 1
                    return r
        except (NotPlain, sqlite3.Error, ValueError, KeyError, IndexError, TypeError, AttributeError):
            pass
        self.misses += 1
        return None

    def unpack(self, r, name):
        nodes = {}

        def node(ref):
            if ref is None:
                return None
            fn, i = ref
            if fn not in nodes:
                nodes[fn] = fn_nodes(self.ck.fns[fn], fn == name)
            return nodes[fn][i]
        r['obs'] = [dict(o, node=node(o['node']), clause=node(o['clause'])) for o in r['obs']]
        r['loops'] = [(node(n), st) for n, st in r['loops']]
        r['gaps'] = [(node(n), why) for n, why in r['gaps']]
        r['empty_gives'] = [node(n) for n in r['empty_gives']]
        return r

    def store(self, f, reads, obs, loops, gaps, empty_gives, calls, gave_up):
        if self.db is None:
            return
        try:
            where = {}
            for g in [f.name] + sorted({n for k, n in reads.log if k in ('fns', 'body') and n in self.ck.fns}):
                for i, x in enumerate(fn_nodes(self.ck.fns[g], g == f.name)):
                    where.setdefault(id(x), (g, i))

            def ref(x):
                return None if x is None else where[id(x)]
            result = {
                'obs': [dict({a: getattr(o, a) for a in OB}, node=ref(o.node), clause=ref(o.clause)) for o in obs],
                'loops': [(ref(n), st) for n, st in loops], 'gaps': [(ref(n), why) for n, why in gaps],
                'empty_gives': [ref(g) for g in empty_gives], 'calls': sorted(calls), 'gave_up': gave_up}
            seen = sorted((k, n, content(self.ck, k, n, self.inlinable, self.memo)) for k, n in reads.log
                          if isinstance(n, str))
            self.new.append((self.key(f), json.dumps(seen), json.dumps(result), int(time.time())))
        except (NotPlain, KeyError, TypeError, ValueError):
            pass                      # a node or a value that cannot be named again: prove it next time too

    def close(self):
        if self.db is None:
            return
        try:
            with self.db:
                self.db.executemany('insert or replace into proofs values (?, ?, ?, ?)', self.new)
                for key in {k for k, *_ in self.new}:
                    self.db.execute('delete from proofs where fn = ? and reads not in (select reads from proofs '
                                    'where fn = ? order by used desc limit ?)', (key, key, VERSIONS))
                if self.new:
                    self.db.execute('delete from proofs where used < ?', (int(time.time()) - KEEP_DAYS * 86400,))
                    self.db.execute('delete from proofs where rowid not in (select rowid from proofs '
                                    'order by used desc limit ?)', (MAX_ROWS,))
            self.db.close()
        except sqlite3.Error:
            pass
        self.db = None

