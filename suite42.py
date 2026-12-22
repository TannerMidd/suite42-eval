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
from wire import Broker, Budget, SolverPipeError, TransportFailure, confirmed, metrics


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
    return path.name


def probe_evidence(root, probe_id):
    require(re.fullmatch('[0-9a-f]{32}', probe_id), 'Invalid probe ID')
    directory = root / 'probes' / probe_id
    paths = ['proofs.json'] + [f'{arm}/wire.json' for arm in ARMS]
    hashes = {}
    for name in paths:
        path = directory / name
        require(path.resolve(strict=True) == path, 'Redirected probe file')
        hashes[name] = digest(path.read_bytes())
    proof = load(directory / 'proofs.json')
    require(set(proof) == set(ARMS), 'Missing arm proof')
    for arm in ARMS:
        wire = load(directory / arm / 'wire.json')
        require(wire['profile'] == proof[arm]['profile'] and wire['opening'] == proof[arm]['opening'] and
                len(wire['calls']) == proof[arm]['requests'], 'Probe evidence mismatch')
    return dict(probe_id=probe_id, probe_hashes=hashes, probes=proof)


def expected_tests(dataset, task):
    # A changed source is not an invalid candidate verdict. Never downgrade it to an ungraded slot.
    try:
        conf = json.loads(_source(task, dataset, 'tests/config.json'))
        return _expected(task, conf)
    except (_Invalid, KeyError, ValueError, TypeError) as exc:
        raise ValueError('Invalid pinned source or test inventory') from exc


def verify_evidence(expected, task, folder, control):
    verdict = load(folder / 'verdict.json')
    return _score(task['id'], expected, load(folder / 'report.json'),
                  verdict['reward'], verdict['exit'], control)


def controls(cfg, root, pins, prepare):
    def pair(task):
        receipts = []
        tid = task['id']
        expected = expected_tests(cfg.dataset, task)
        for name, patch in (('empty', None), ('reference', 'gold')):
            folder = root / 'controls' / tid / name
            image = pins['images'][tid]['grader']
            if prepare and not folder.exists():
                folder.mkdir(parents=True)
                result = grade(task, cfg.dataset, image, cfg.docker, patch, folder)
                save(folder / 'result.json', result)
                print(tid, name, result['reason'], flush=True)
            result = load(folder / 'result.json')
            require(result['status'] == 'graded' and result == verify_evidence(expected, task, folder, patch),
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
    fresh = prepare and not seal.exists()
    probe_id = probes(cfg, root, pins) if fresh else load(seal)['probe_id']
    original = probe_evidence(root, probe_id)
    receipts = controls(cfg, root, pins, fresh)
    data = dict(inputs=sealed(inputs), **original, controls=receipts)
    if fresh:
        save(seal, data)
    require(data == load(seal), 'Bad preflight seal')
    print('Verified 84 fresh controls. Seal:', sealed(data), flush=True)
    return pins, data


def interruption(dataset, task, folder):
    # A claim is spent, even when a process dies. Recover a complete private verdict, never infer a failure.
    calls = load(folder / 'wire.json')['calls'] if (folder / 'wire.json').exists() else []
    stats = metrics(calls)
    outcome = dict(status='error', resolved=None, reason='interrupted')
    solved = folder / 'solved.json'
    seconds = 0
    if solved.exists():
        seconds = load(solved)['seconds']
        if (folder / 'verdict.json').exists() and (folder / 'report.json').exists():
            expected = expected_tests(dataset, task)
            try:
                outcome = verify_evidence(expected, task, folder, b'')
            except (_Invalid, KeyError, ValueError, TypeError):
                outcome = dict(status='error', resolved=None, reason='interrupted_invalid_verdict')
    return dict(**outcome, **stats, seconds=seconds)


def retryable(attempt):
    return (attempt.get('status') == 'infra' and attempt.get('resolved') is None and
            attempt.get('reason') == 'provider' and TransportFailure(attempt.get('code')).transient)


def retry_delay(folder, attempt):
    wire = load(folder / 'wire.json')
    require(retryable(attempt) and confirmed(wire['calls'], attempt['code'], wire['faults']),
            'Missing retry evidence')
    return 60 if any(c.get('transportCode') == 429 for c in wire['calls']) else 30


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
    except SolverPipeError:
        outcome = dict(status='error', resolved=None, reason='solver_pipe')
    except TransportFailure as exc:
        transient = exc.transient and confirmed(broker.calls, exc.code, broker.faults)
        outcome = dict(status='infra' if transient else 'error', resolved=None, reason='provider', code=exc.code)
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


def record_claim(root, claim):
    # Write intent before dispatch. A missing or extra claim after a crash requires inspection, never a fresh run.
    name = f"{claim['index']:03d}-{claim['number']}"
    ledger = root / 'ledger.json'
    entries = load(ledger)
    folder = root / 'claims' / name
    require(name not in entries and not folder.exists(), 'Existing claim')
    staged = root / ('staged-' + uuid.uuid4().hex)
    staged.mkdir()
    save(staged / 'claim.json', claim)
    entries[name] = sealed(claim)
    save(ledger, entries)
    staged.rename(folder)
    return folder


def history(root, protocol, seal, dataset, *, recover=False):
    planned = protocol['slots']
    tasks_by_id = {t['id']: t for t in tasks()}
    rows = {}
    ledger = load(root / 'ledger.json')
    folders = sorted((root / 'claims').iterdir())
    require(isinstance(ledger, dict) and set(ledger) == {f.name for f in folders}, 'Missing or unrecorded claim')
    for folder in folders:
        require(re.fullmatch('[0-9]{3}-[12]', folder.name) and not folder.is_symlink(), 'Unknown claim')
        idx, n = map(int, folder.name.split('-'))
        slot = planned[idx]
        claim = claim_info(protocol['run_id'], seal, idx, slot, n)
        require(load(folder / 'claim.json') == claim and ledger[folder.name] == sealed(claim), 'Claim mismatch')
        previous = rows.setdefault(idx, dict(**slot, attempts=[]))['attempts']
        require(n == len(previous)+1 and (n == 1 or retryable(previous[0])), 'Forbidden replacement')
        path = folder / 'outcome.json'
        if recover and not path.exists():
            finish(folder, claim, interruption(dataset, tasks_by_id[slot['task']], folder))
        saved = load(path)
        require(saved['claim'] == claim and saved['evidence'] == evidence(folder), 'Attempt drift')
        result = saved['attempt']
        require((result['status'] == 'graded') == (type(result['resolved']) is bool), 'Bad grade state')
        wire = load(folder / 'wire.json') if (folder / 'wire.json').is_file() else {'calls':[]}
        calls = wire['calls']
        require(all(result[k] == v for k, v in metrics(calls).items()), 'Accounting mismatch')
        if retryable(result):
            require(wire.get('faults') == [] and confirmed(calls, result['code']), 'Missing retry evidence')
        if result['status'] == 'graded' or {'report.json','verdict.json'} <= saved['evidence'].keys():
            task = tasks_by_id[slot['task']]
            expected = expected_tests(dataset, task)
            try:
                verdict = verify_evidence(expected, task, folder, b'')
            except (_Invalid, KeyError, ValueError, TypeError):
                require(result['status'] in ('infra', 'error') and not retryable(result),
                        'Invalid grading evidence')
            else:
                require(all(result.get(k) == v for k, v in verdict.items()), 'Verdict drift')
        previous.append(result)
    return rows


def run(cfg, root, protocol, pins, data, resume):
    seal = sealed(data)
    marker = root / 'paid.json'
    identity = dict(run_id=protocol['run_id'], seal=seal)
    require(marker.exists() == resume, 'Use run only once. For the same run, use resume.')
    if resume:
        require(load(marker) == identity, 'Paid run seal drift')
    rows = history(root, protocol, seal, cfg.dataset, recover=True)
    require(resume or not rows, 'Existing attempts')
    slots = protocol['slots']
    by_id = {t['id']: t for t in tasks()}
    def pending(i):
        attempts = rows.get(i, {}).get('attempts', [])
        return not attempts or (len(attempts) == 1 and retryable(attempts[0]))
    feed = Feed(root, protocol, rows)
    if not any(map(pending, range(len(slots)))):
        feed.finish()
        report(protocol, rows.values(), root / 'public')
        print('No open slots')
        return
    key = cfg.prompt_key()
    if not resume:
        save(marker, identity)
    stop = threading.Event()
    dispatch = threading.Lock()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def group(first):
        for i in range(first, first+len(ARMS)):
            slot = slots[i]
            task = by_id[slot['task']]
            while not stop.is_set() and pending(i):
                attempts = rows.setdefault(i, dict(**slot, attempts=[]))['attempts']
                n = len(attempts)+1
                if n == 2:
                    delay = retry_delay(root / 'claims' / f'{i:03d}-1', attempts[0])
                    if stop.wait(delay):
                        return
                claim = claim_info(protocol['run_id'], seal, i, slot, n)
                with dispatch:
                    if stop.is_set():
                        return
                    folder = record_claim(root, claim)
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
    rows = history(root, protocol, seal, cfg.dataset, recover=True)
    feed.finish()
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
            original = probe_evidence(root, data['probe_id'])
            require(all(data[k] == v for k,v in original.items()), 'Probe drift')
            dataset = Path(os.environ['S42_DATASET']).resolve(strict=True)
            rows = history(root, protocol, sealed(data), dataset)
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
                save(root / 'ledger.json', {})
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
