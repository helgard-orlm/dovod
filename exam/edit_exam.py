#!/usr/bin/env python3
"""Edit exam: does `dovod context` + `dovod replace` help a model change code in a BIG file?

Two arms, same model, same tasks, same output form (the model sends only the definitions it changes;
they replace same-named items in the file):
  file  — the model sees SPEC + the whole file; after each answer the definitions are put in
          (`replace --allow-errors`, the file keeps the attempt) and it sees plain `dovod check`.
  tools — the model sees SPEC + `dovod context FILE fn` only; may ask `NEED context NAME` for any other
          function (not an attempt); each answer goes through `dovod replace` (nothing written unless
          the whole file checks) and it sees replace's report.
An attempt = one code answer; at most ATTEMPTS. Once the file checks: hidden tests (never shown) + `absent`.
Tokens: what the model read (input + cache) and wrote, summed over every call of the task.

Usage: edit_exam.py ARM[,ARM] [TASK_ID,...] [--runs N]     (model: EXAM_MODEL, default claude-haiku-5-5)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DOVOD = os.path.join(ROOT, 'bin', 'dovod')
MODEL = os.environ.get('EXAM_MODEL', 'claude-haiku-5-5')
BACKEND = os.environ.get('EXAM_BACKEND', 'claude')          # claude (claude -p) | openai (llama-server etc.)
URL = os.environ.get('EXAM_URL', 'http://localhost:8081/v1/chat/completions')   # any OpenAI-API server
MAX_TOKENS = int(os.environ.get('EXAM_MAX_TOKENS', '6000'))


class Overflow(Exception):
    pass
ATTEMPTS = int(os.environ.get('EXAM_ATTEMPTS', '4'))
NEEDS = 6                      # NEED rounds allowed per task (tools arm)
CWD = os.path.expanduser('~/.cache/dovod-edit-exam')
TASKS = json.load(open(os.path.join(HERE, 'edit_tasks.json'), encoding='utf-8'))

SPEC = open(os.path.join(ROOT, 'SPEC.md'), encoding='utf-8').read()
SYSTEM = ("You are changing existing code written in Dovod, a programming language you have not seen before. "
          "Its complete specification is below.\n\n=== SPEC.md ===\n" + SPEC)
RULES = """Answer with ONE fenced code block that holds ONLY the definitions you change or add, each one complete
(a `fn` with its contract lines, examples and body; a `record`, `enum` or `const`). Each replaces the item
of the same name in prog.dv; items you leave out stay exactly as they are. To delete an item, put the line
`// DROP name` inside the block. Keep or update the examples of every function you change: they are run."""
NEED_RULE = """You see only part of prog.dv. If you need another function's code first (for example the callers
you must change), answer with lines `NEED context NAME` and nothing else; you will get it."""


def ask_openai(prompt):
    import urllib.request, urllib.error
    body = json.dumps({'model': MODEL, 'messages': [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt}],
                       'max_tokens': MAX_TOKENS, 'temperature': 0.2}).encode()
    t = time.time()
    req = urllib.request.Request(URL, body, {'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=1800) as r:
            d = json.load(r)
    except urllib.error.HTTPError as ex:
        msg = ex.read().decode('utf-8', 'replace')
        if 'context' in msg.lower() or 'exceed' in msg.lower():
            raise Overflow(msg[:300])
        raise SystemExit(f"model call failed: {ex} {msg[:500]}")
    u = d.get('usage', {})
    m = d['choices'][0]['message']
    return (m.get('content') or ''), u.get('prompt_tokens', 0), u.get('completion_tokens', 0), time.time() - t


def ask(prompt):
    """One stateless call; the whole conversation is in `prompt`. Returns (text, read_tokens, wrote_tokens, sec)."""
    if BACKEND == 'openai':
        return ask_openai(prompt)
    os.makedirs(CWD, exist_ok=True)
    cmd = ['claude', '-p', '--model', MODEL, '--setting-sources', '', '--settings', '{"disableAllHooks":true}',
           '--tools', '', '--strict-mcp-config', '--system-prompt', SYSTEM, '--output-format', 'json']
    t = time.time()
    for _ in range(3):
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=CWD, timeout=900)
        try:
            d = json.loads(r.stdout)
            if d.get('is_error'):
                raise ValueError(d.get('result'))
            u = d.get('usage', {})
            read = u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0) + u.get('cache_read_input_tokens', 0)
            return d['result'], read, u.get('output_tokens', 0), time.time() - t
        except (ValueError, KeyError, json.JSONDecodeError) as ex:
            err = f"{ex} | {r.stderr[-500:]} | {r.stdout[-500:]}"
            time.sleep(15)
    raise SystemExit(f"model call failed: {err}")


def code_of(reply):
    blocks = re.findall(r"```[a-zA-Z]*\n(.*?)```", reply, re.S)
    return max(blocks, key=len) if blocks else None


def sh(args, cwd):
    r = subprocess.run([DOVOD] + args, capture_output=True, text=True, cwd=cwd, timeout=600)
    return r.returncode, (r.stdout + r.stderr).strip()


def apply(arm, code, d):
    drops = re.findall(r"^\s*//\s*DROP\s+(\w+)", code, re.M)
    code = re.sub(r"^\s*//\s*DROP\s+\w+\s*\n?", '', code, flags=re.M)   # an instruction, not a comment to keep
    open(os.path.join(d, 'new.dv'), 'w', encoding='utf-8').write(code)
    args = ['replace', 'prog.dv', 'new.dv'] + [x for n in drops for x in ('--drop', n)]
    if arm == 'file':
        rc, out = sh(args + ['--allow-errors'], d)  # the whole-file arm keeps every attempt, as a plain editor would
        if not re.search(r'^written', out, re.M):     # the block itself could not be put in (parse error...)
            return False, out
        rc, out = sh(['check', 'prog.dv'], d)
        return rc == 0, out
    rc, out = sh(args, d)
    return rc == 0, out


def hidden(task, d):
    lines = ['use "prog.dv"', '']
    for i, e in enumerate(task['hidden']):
        lines += [f'fn hidden_{i}() -> Bool', f'  ex hidden_{i}()', '{', f'  return {e}', '}', '']
    open(os.path.join(d, 'hidden.dv'), 'w', encoding='utf-8').write('\n'.join(lines))
    rc, out = sh(['check', 'hidden.dv', '--json'], d)
    try:
        rep = json.loads(out[out.index('{'):])
    except ValueError:
        return 0, out[-400:]
    bad = [e for e in rep['errors'] if e.get('file', '').endswith('hidden.dv')]
    other = [e for e in rep['errors'] if not e.get('file', '').endswith('hidden.dv')]
    if other:
        return 0, json.dumps(other[:3], ensure_ascii=False)
    return len(task['hidden']) - len(bad), json.dumps(bad[:3], ensure_ascii=False)


def run_task(arm, task, d):
    os.makedirs(d, exist_ok=True)
    shutil.copy(os.path.join(ROOT, task['file']), os.path.join(d, 'prog.dv'))
    if arm == 'file':
        src = open(os.path.join(d, 'prog.dv'), encoding='utf-8').read()
        first = f"prog.dv:\n```dovod\n{src}```\n\nTask: {task['prompt']}\n\n{RULES}"
    else:
        flag = ['--callers'] if arm == 'callers' else []
        _, ctx = sh(['context', 'prog.dv', task['fn']] + flag, d)
        first = (f"`dovod context prog.dv {task['fn']}{' --callers' if flag else ''}` printed:\n```\n{ctx}\n```\n\nTask: {task['prompt']}\n\n"
                 f"{RULES}\n{NEED_RULE}")
    conv = [('user', first)]
    rec = {'arm': arm, 'task': task['id'], 'calls': 0, 'read': 0, 'wrote': 0, 'sec': 0.0, 'needs': 0,
           'attempts': 0, 'checked': False, 'hidden': 0, 'hidden_total': len(task['hidden']), 'absent_ok': None}
    log = open(os.path.join(d, 'log.md'), 'w', encoding='utf-8')
    while rec['attempts'] < ATTEMPTS:
        prompt = '\n\n'.join((f"=== {who.upper()} ===\n{text}") for who, text in conv) + "\n\n=== ASSISTANT ===\n"
        try:
            reply, rd, wr, sec = ask(prompt)
        except Overflow as ex:
            rec['overflow'] = str(ex)[:200]
            log.write(f"\n## CONTEXT OVERFLOW\n{ex}\n")
            break
        rec['calls'] += 1
        rec['read'] += rd
        rec['wrote'] += wr
        rec['sec'] += sec
        log.write(f"\n## user\n{conv[-1][1][:3000]}\n\n## assistant ({rd} read, {wr} wrote)\n{reply}\n")
        conv.append(('assistant', reply))
        code = code_of(reply)
        need = re.findall(r"^\s*NEED context (\w+)", reply, re.M)
        if arm != 'file' and need and code is None:
            rec['needs'] += 1
            if rec['needs'] > NEEDS:
                conv.append(('user', "No more NEED requests: write the change now."))
                continue
            parts = []
            for n in need[:6]:
                _, c = sh(['context', 'prog.dv', n], d)
                parts.append(f"`dovod context prog.dv {n}` printed:\n```\n{c}\n```")
            conv.append(('user', '\n\n'.join(parts)))
            continue
        rec['attempts'] += 1
        if code is None:
            conv.append(('user', "No code block found. " + RULES))
            continue
        ok, out = apply(arm, code, d)
        log.write(f"\n## result of attempt {rec['attempts']}: {'OK' if ok else 'FAIL'}\n```\n{out[:4000]}\n```\n")
        if ok:
            rec['checked'] = True
            break
        if arm == 'file':
            msg = f"Your definitions were put into prog.dv. `dovod check prog.dv` now says:\n```\n{out[:6000]}\n```\nFix it. {RULES}"
        else:
            msg = (f"`dovod replace` said (nothing was written; your next block is put into the ORIGINAL file, so send "
                   f"every definition of the change again):\n```\n{out[:6000]}\n```\nFix it. {RULES}")
        conv.append(('user', msg))
    if rec['checked']:
        rec['hidden'], rec['hidden_detail'] = hidden(task, d)
        final = open(os.path.join(d, 'prog.dv'), encoding='utf-8').read()
        rec['absent_ok'] = all(not re.search(p, final) for p in task.get('absent', []))
    rec['pass'] = rec['checked'] and rec['hidden'] == rec['hidden_total'] and rec['absent_ok'] is not False
    log.write("\n## record\n```\n" + json.dumps(rec, ensure_ascii=False, indent=1) + "\n```\n")
    log.close()
    return rec


def main():
    a = sys.argv[1:]
    runs = int(a[a.index('--runs') + 1]) if '--runs' in a else 1
    a = [x for i, x in enumerate(a) if x != '--runs' and (i == 0 or a[i - 1] != '--runs')]
    arms = a[0].split(',') if a else ['file', 'tools']
    ids = a[1].split(',') if len(a) > 1 else [t['id'] for t in TASKS]
    stamp = time.strftime('%Y%m%d-%H%M%S')
    out_dir = os.path.join(HERE, 'runs', f"edit-{stamp}-{MODEL}")
    os.makedirs(out_dir, exist_ok=True)
    recs = []
    for r in range(runs):
        for t in [t for t in TASKS if t['id'] in ids]:
            for arm in arms:
                rec = run_task(arm, t, os.path.join(out_dir, f"{t['id']}-{arm}-r{r + 1}"))
                rec['run'] = r + 1
                recs.append(rec)
                print(json.dumps({k: rec[k] for k in ('task', 'arm', 'run', 'pass', 'attempts', 'needs', 'hidden',
                                                      'hidden_total', 'absent_ok', 'calls', 'read', 'wrote')}
                                 | {'sec': round(rec['sec']), 'overflow': bool(rec.get('overflow'))}, ensure_ascii=False), flush=True)
                json.dump(recs, open(os.path.join(out_dir, 'results.json'), 'w'), ensure_ascii=False, indent=1)
    print(f"results: {out_dir}/results.json")


if __name__ == '__main__':
    main()
