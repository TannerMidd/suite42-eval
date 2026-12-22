#!/usr/bin/env python3
"""Offline qualification, sealed paired run and sanitized export."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import uuid

from grade import grade, _expected, _score, _source, _Invalid
from protocol import ARMS, Config, digest, encode, load, plan, require, save, tasks
from report import report
from solver import ApprovalRequired, probe, solve
from status import Feed
from wire import Broker, Budget, TransportFailure, metrics


def sealed(data):
    return digest(encode(data))


def display(plan):
    print('Run:', plan['run_id'] or '(not created)', '|', plan['model'], plan['thinking'])
    for name, label in plan['labels'].items():
        print(sum(s['arm'] == name for s in plan['slots']), label)
    print('42 tasks × 3 passes × 4 arms =', len(plan['slots']), 'fresh slots')


def probes(cfg, root, pins):
    task = tasks()[0]
    path = root / 'probes' / uuid.uuid4().hex
    path.mkdir(parents=True)
    proofs = {}
    for arm in ARMS:
        proof = probe(cfg, arm, task, pins['images'][task['id']]['base'], path / arm)
        proofs[arm] = proof
        print(arm, 'requests:', proof['requests'], 'tools:', ', '.join(proof['opening']['tools']), flush=True)
    require(proofs['pocket']['profile'] == proofs['roam']['profile'] and
            proofs['pocket']['opening'] == proofs['roam']['opening'], 'Roam/Pocket opening mismatch')
    require(proofs['pocket-bare']['reference'] == proofs['base']['opening'], 'CLI capture mismatch')
    require(len({p['patch_sha256'] for p in proofs.values()}) == 1, 'Synthetic patches differ')
    save(path / 'proofs.json', proofs)
    return proofs


def verify_evidence(cfg, task, folder, control):
    conf = json.loads(_source(task, cfg.dataset, 'tests/config.json'))
    verdict = load(folder / 'verdict.json')
    return _score(task['id'], _expected(task, conf), load(folder / 'report.json'),
                  verdict['reward'], verdict['exit'], control)


def controls(cfg, root, pins, prepare):
    def pair(task):
        receipts = []
        tid = task['id']
        for name, patch in (('empty', None), ('reference', 'gold')):
            folder = root / 'controls' / tid / name
            image = pins['images'][tid]['grader']
            if prepare and not folder.exists():
                folder.mkdir(parents=True)
                result = grade(task, cfg.dataset, image, cfg.docker, patch, folder)
                save(folder / 'result.json', result)
                print(tid, name, result['reason'], flush=True)
            result = load(folder / 'result.json')
            require(result['status'] == 'graded' and result == verify_evidence(cfg, task, folder, patch),
                    f'Control failed: {tid} {name}')
            receipts.append({n: digest((folder / n).read_bytes()) for n in
                             ('result.json', 'verifier.log', 'verdict.json', 'report.json')})
        return receipts
    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(pair, tasks()))


def qualify(cfg, root, protocol, prepare=False):
    pins = cfg.pins()
    inputs = dict(protocol=sealed(protocol), pins=pins)
    file = root / 'inputs.json'
    if prepare and not file.exists():
        save(file, inputs)
    require(inputs == load(file), 'Protocol, image, source or runtime drift')
    seal = root / 'seal.json'
    if prepare and not seal.exists():
        proof = probes(cfg, root, pins)
        receipts = controls(cfg, root, pins, True)
        save(seal, dict(inputs=sealed(inputs), probes=proof, controls=receipts))
    else:
        proof = load(seal)['probes']
        receipts = controls(cfg, root, pins, False)
    data = dict(inputs=sealed(inputs), probes=proof, controls=receipts)
    require(set(proof) == set(ARMS) and data == load(seal), 'Bad preflight seal')
    print('Verified 84 fresh controls. Seal:', sealed(data), flush=True)
    return pins, data


def interruption(cfg, task, folder):
    # A claim is spent, even when a process dies. Recover a complete private verdict, never infer a failure.
    calls = load(folder / 'wire.json')['calls'] if (folder / 'wire.json').exists() else []
    stats = metrics(calls)
    outcome = dict(status='error', resolved=None, reason='interrupted')
    solved = folder / 'solved.json'
    seconds = 0
    if solved.exists():
        seconds = load(solved)['seconds']
        if (folder / 'verdict.json').exists() and (folder / 'report.json').exists():
            try:
                outcome = verify_evidence(cfg, task, folder, b'')
            except (_Invalid, KeyError, ValueError, TypeError):
                outcome = dict(status='error', resolved=None, reason='interrupted_invalid_verdict')
    return dict(**outcome, **stats, seconds=seconds)


def retryable(attempt):
    return (attempt.get('status') == 'infra' and attempt.get('resolved') is None and
            attempt.get('reason') == 'provider' and TransportFailure(attempt.get('code')).transient)


def attempt(cfg, folder, slot, task, key, images, expected, on_stats):
    cfg.check_data(task)
    prompt = (cfg.dataset / task['id'] / 'instruction.md').read_bytes().decode()
    broker = Broker(slot['arm'], prompt, key, folder, expected)
    broker.on_stats = on_stats
    try:
        proof, patch = solve(cfg, task, images['base'], broker)
        (folder / 'candidate.patch').write_bytes(patch)
        save(folder / 'solved.json', dict(proof=proof, seconds=broker.seconds, patch_sha256=digest(patch)))
        outcome = grade(task, cfg.dataset, images['grader'], cfg.docker, patch, folder)
    except Budget:
        outcome = dict(status='budget', resolved=None, reason='solver_limit')
    except ApprovalRequired:
        outcome = dict(status='human-block', resolved=None, reason='approval_required')
    except TransportFailure as exc:
        outcome = dict(status='infra' if exc.transient else 'error', resolved=None, reason='provider', code=exc.code)
    except (subprocess.SubprocessError, OSError):
        outcome = dict(status='infra', resolved=None, reason='runtime_io')
    except Exception as exc:
        outcome = dict(status='error', resolved=None, reason=type(exc).__name__)
    return dict(**outcome, **metrics(broker.calls), seconds=broker.seconds)


def claim_info(run_id, seal, idx, slot, number):
    return dict(run_id=run_id, seal=seal, index=idx, slot=slot, number=number)


def evidence(folder):
    return {n: digest((folder / n).read_bytes()) for n in ('wire.json', 'candidate.patch', 'solved.json',
            'report.json', 'verdict.json', 'verifier.log') if (folder / n).is_file()}


def finish(folder, claim, result):
    require(not (folder / 'outcome.json').exists(), 'An outcome is immutable')
    result['ended_at'] = time.time()
    save(folder / 'outcome.json', dict(claim=claim, attempt=result, evidence=evidence(folder)))


def history(root, protocol, seal, recover=None):
    planned = protocol['slots']
    tasks_by_id = {t['id']: t for t in tasks()}
    rows = {}
    for folder in sorted((root / 'claims').iterdir()):
        require(re.fullmatch('[0-9]{3}-[12]', folder.name) and not folder.is_symlink(), 'Unknown claim')
        idx, n = map(int, folder.name.split('-'))
        slot = planned[idx]
        claim = claim_info(protocol['run_id'], seal, idx, slot, n)
        require(load(folder / 'claim.json') == claim, 'Claim mismatch')
        previous = rows.setdefault(idx, dict(**slot, attempts=[]))['attempts']
        require(n == len(previous)+1 and (n == 1 or retryable(previous[0])), 'Forbidden replacement')
        path = folder / 'outcome.json'
        if recover and not path.exists():
            finish(folder, claim, interruption(recover, tasks_by_id[slot['task']], folder))
        saved = load(path)
        require(saved['claim'] == claim and saved['evidence'] == evidence(folder), 'Attempt drift')
        result = saved['attempt']
        require((result['status'] == 'graded') == (type(result['resolved']) is bool), 'Bad grade state')
        calls = load(folder / 'wire.json')['calls'] if (folder / 'wire.json').is_file() else []
        require(all(result[k] == v for k, v in metrics(calls).items()), 'Accounting mismatch')
        if retryable(result):
            require(any(c.get('transportCode') == result['code'] for c in calls), 'Missing retry evidence')
        if recover and result['status'] == 'graded':
            verdict = verify_evidence(recover, tasks_by_id[slot['task']], folder, b'')
            require(result['resolved'] == verdict['resolved'], 'Verdict drift')
        previous.append(result)
    return rows


def run(cfg, root, protocol, pins, data, resume):
    seal = sealed(data)
    marker = root / 'paid.json'
    identity = dict(run_id=protocol['run_id'], seal=seal)
    require(marker.exists() == resume, 'Use run only once. For the same run, use resume.')
    if resume:
        require(load(marker) == identity, 'Paid run seal drift')
    rows = history(root, protocol, seal, recover=cfg)
    require(resume or not rows, 'Existing attempts')
    slots = protocol['slots']
    by_id = {t['id']: t for t in tasks()}
    def pending(i):
        attempts = rows.get(i, {}).get('attempts', [])
        return not attempts or (len(attempts) == 1 and retryable(attempts[0]))
    feed = Feed(root, protocol, rows)
    if not any(map(pending, range(len(slots)))):
        feed.refresh('complete')
        report(protocol, rows.values(), root / 'public')
        print('No open slots')
        return
    key = cfg.prompt_key()
    if not resume:
        save(marker, identity)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def group(first):
        for i in range(first, first+len(ARMS)):
            slot = slots[i]
            task = by_id[slot['task']]
            while not stop.is_set() and pending(i):
                attempts = rows.setdefault(i, dict(**slot, attempts=[]))['attempts']
                n = len(attempts)+1
                if n == 2 and stop.wait(60 if attempts[0]['code'] == 429 else 30):
                    return
                folder = root / 'claims' / f'{i:03d}-{n}'
                claim = claim_info(protocol['run_id'], seal, i, slot, n)
                staged = root / ('staged-' + uuid.uuid4().hex)
                staged.mkdir()
                save(staged / 'claim.json', claim)
                staged.rename(folder)
                started = time.monotonic()
                def progress(calls):
                    current = dict(**metrics(calls), seconds=time.monotonic()-started)
                    feed.refresh('running', i, attempts, current)
                progress([])
                result = attempt(cfg, folder, slot, task, key, pins['images'][slot['task']],
                                 data['probes'][slot['arm']], progress)
                finish(folder, claim, result)
                attempts.append(result)
                feed.refresh('running', i, attempts)
                print(i, n, slot['arm'], slot['task'], result['status'], result['resolved'], flush=True)
                if result['status'] == 'error' or (result['status'] == 'infra' and not pending(i)):
                    stop.set()

    # Adjacent groups use distinct tasks. Wait for both before the next pair, including at pass boundaries.
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            for start in range(0, len(slots), 2*len(ARMS)):
                if stop.is_set():
                    break
                list(pool.map(group, (start, start + len(ARMS))))
    finally:
        key = None
    rows = history(root, protocol, seal, recover=cfg)
    feed.refresh('drained' if stop.is_set() else 'complete')
    report(protocol, rows.values(), root / 'public')
    if stop.is_set():
        raise SystemExit('Drained. Inspect private evidence before resume.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'probe', 'new', 'qualify', 'check', 'run', 'resume', 'report'])
    parser.add_argument('id', nargs='?')
    parser.add_argument('--pay', action='store_true', help='allow paid requests after masked desktop confirmation')
    parser.add_argument('--out', type=Path, help='report only: sanitized output folder within the results root')
    args = parser.parse_args()
    require(args.pay == (args.action in ('run', 'resume')), 'Only run/resume require --pay')
    if args.action == 'plan':
        display(plan(os.environ['S42_COMMIT']))
        return
    os.umask(0o077)
    results = Path(os.environ['S42_RESULTS']).resolve()
    results.mkdir(parents=True, exist_ok=True)
    with (results / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == 'report':
            require(re.fullmatch('[a-f0-9]{32}', args.id or ''), 'Specify the run ID')
            root = results / args.id
            protocol = load(root / 'protocol.json')
            data = load(root / 'seal.json')
            require(load(root / 'paid.json') == dict(run_id=args.id, seal=sealed(data)) and
                    protocol == plan(protocol['commit'], args.id) and sealed(load(root / 'inputs.json')) == data['inputs']
                    and load(root / 'inputs.json')['protocol'] == sealed(protocol), 'Wrong run or protocol')
            out = args.out.resolve() if args.out else root / 'public'
            require(out.is_relative_to(results) and out != results, 'Use a results subdirectory')
            rows = history(root, protocol, sealed(data))
            report(protocol, rows.values(), out)
            print('Exported', len(rows), 'unique slots to', out)
            return
        cfg = Config()
        cfg.isolate()
        if args.action in ('new', 'probe'):
            require(not args.id, 'A fresh run cannot have a supplied ID')
            run_id = secrets.token_hex(16) if args.action == 'new' else None
            protocol = plan(cfg.commit, run_id)
            display(protocol)
            if args.action == 'new':
                root = results / run_id
                root.mkdir()
                (root / 'claims').mkdir()
                save(root / 'protocol.json', protocol)
                Feed(root, protocol, {}).refresh('planned')
            else:
                with cfg.runtime():
                    pins = cfg.pins()
                    probes(cfg, results, pins)
            return
        require(re.fullmatch('[a-f0-9]{32}', args.id or ''), 'Specify the run ID')
        root = results / args.id
        protocol = plan(cfg.commit, args.id)
        require(protocol == load(root / 'protocol.json'), 'Run ID or protocol drift')
        display(protocol)
        with cfg.runtime():
            pins, data = qualify(cfg, root, protocol, prepare=args.action == 'qualify')
            if not (root / 'paid.json').exists():
                Feed(root, protocol, {}).refresh('qualified')
            if args.pay:
                run(cfg, root, protocol, pins, data, args.action == 'resume')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f'Suite42: {exc}')
