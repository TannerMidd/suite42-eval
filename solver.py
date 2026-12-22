"""Disposable solver for a single attempt."""
import asyncio
import contextlib
import json
import re
import subprocess
import time

from grade import BASE_CHECK
from protocol import LIMITS, MODEL, digest, require
from wire import Broker, Budget, Captured, ProtocolError, TransportFailure, confirmed

MAX_PACKET = 32 * 1024 * 1024
INIT = '''
    test "$PWD" = /testbed
    test ! -e /tests/config.json && test ! -e /solution/solve.sh && test ! -e /parser.py
    test ! -e /opt/eval && test ! -e /root/.cache/uv && test ! -e /tmp/profile
    git ls-files -z > /tmp/paths
    test -d .git
    rm -rf -- .git
    git init -q
    git update-index --add -z --stdin < /tmp/paths
    git -c user.name=Benchmark -c user.email=benchmark@example.invalid commit -qm baseline
    git rev-parse HEAD
'''
BOOT = '''
    mkdir -m 700 /tmp/profile
    mkdir -m 700 /tmp/profile/tmp
    libpath=''
    if ! test -e /usr/lib/x86_64-linux-gnu/libatomic.so.1; then libpath=/opt/pp/bin; fi
    exec /usr/bin/env -i HOME=/tmp/profile TMPDIR=/tmp/profile/tmp LANG=C.UTF-8 TZ=UTC \\
      PATH=/opt/pp/bin:/opt/miniconda3/envs/testbed/bin:/opt/miniconda3/bin:/usr/local/bin:/usr/bin:/bin \\
      SHELL=/bin/bash LD_LIBRARY_PATH="$libpath" /opt/pp/bin/node --no-warnings /opt/pp/adapter/session.mjs
'''
DIFF = '''
    git add -A
    git diff --cached --binary --no-ext-diff --no-textconv "$1" -- > /tmp/change
    test "$(wc -c < /tmp/change)" -le 4194304
    head -c 4194304 /tmp/change
'''


class ApprovalRequired(Exception):
    pass


async def exchange(process, config, broker):
    in_flight, seen = {}, set()
    mailbox = asyncio.Queue()

    async def read():
        while True:
            raw = await process.stdout.readline()
            if not raw:
                raise RuntimeError('Supervisor exited before completion')
            packet = json.loads(raw)
            await mailbox.put(packet)
            if packet['type'] in ('done', 'error'):
                return

    async def send(data):
        process.stdin.write(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode() + b'\n')
        await process.stdin.drain()

    async def serve(packet):
        key = packet['id']
        try:
            await broker.request(packet, send)
        finally:
            in_flight.pop(key, None)

    async def guarded(fn, *args):
        try:
            await fn(*args)
        except Exception as exc:
            if not isinstance(exc, (TransportFailure, Captured)):
                try:
                    broker.fault('readerError' if fn is read else 'requestError')
                except Exception as journal_error:
                    exc = journal_error
            await mailbox.put(exc)

    try:
        await send(config)
    except Exception:
        broker.fault('startupError')
        raise
    reader = asyncio.create_task(guarded(read))
    failed = None
    try:
        while True:
            packet = await mailbox.get()
            if isinstance(packet, Exception):
                raise packet
            kind = packet['type']
            if kind == 'profile':
                broker.profile_packet(packet)
                continue
            if kind == 'done':
                require(not in_flight and mailbox.empty(), 'Unsettled provider requests')
                process.stdin.close()
                require(await asyncio.wait_for(process.wait(), 15) == 0, 'Supervisor failed at shutdown')
                return packet
            if kind == 'error':
                name = packet.get('name')
                if name == 'ApprovalRequired':
                    raise ApprovalRequired('Native approval required')
                safe = re.fullmatch(r'(LauncherFailed|OwnerNotComplete|startup|profile|create|configure|submit|settle)(_[0-9]{3})?', name or '')
                raise RuntimeError('Supervisor failed: ' + (name if safe else 'unknown'))
            key = packet['id']
            require(isinstance(key, str) and 0 < len(key) <= 128, 'Invalid request ID')
            if kind == 'abort':
                if key in in_flight:
                    in_flight[key].cancel()
                continue
            require(kind == 'request' and key not in seen, 'Unexpected packet or duplicate request')
            if len(seen) >= config['maxRequests']:
                raise Budget('Aggregate request limit')
            seen.add(key)
            in_flight[key] = asyncio.create_task(guarded(serve, packet))
    except TransportFailure as exc:
        failed = exc
    except (Captured, ApprovalRequired, Budget):
        raise
    except Exception:
        broker.fault('supervisorError')
        raise
    finally:
        jobs = [reader, *in_flight.values()]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    # Concurrent calls can settle in either order. Never let a transient failure mask a second fault.
    while not mailbox.empty():
        other = mailbox.get_nowait()
        if not isinstance(other, TransportFailure) or not other.transient:
            broker.fault('concurrentError')
    if len(seen) != len(broker.calls):
        broker.fault('unsettledRequest')
    if failed.transient and not confirmed(broker.calls, failed.code, broker.faults):
        raise ProtocolError('Unconfirmed or concurrent provider failure')
    raise failed


async def interact(docker, cid, broker):
    cfg = dict(type='start', provider='opencode-go', model=MODEL, thinking='high',
               prompt=broker.issue, arm=broker.arm, maxRequests=LIMITS['requests'])
    boot = BOOT.replace('session.mjs', 'base.mjs') if broker.arm == 'base' else BOOT
    process = await asyncio.create_subprocess_exec(docker, 'exec', '-i', cid, '/bin/bash', '-ec', boot,
             stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
             stderr=asyncio.subprocess.DEVNULL, limit=MAX_PACKET)
    try:
        async with asyncio.timeout(LIMITS['solver']) as deadline:
            return await exchange(process, cfg, broker)
    except TimeoutError as exc:
        if deadline.expired():
            raise Budget('Solver timeout') from exc
        raise
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@contextlib.contextmanager
def container(cfg, image, arm):
    args = [cfg.docker, 'run', '-d', '--pull=never', '--network=none', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--pids-limit=512', '--memory=6g', '--memory-swap=6g',
            '--cpus=2', '--log-driver=none', '--entrypoint=/bin/bash', '-w', '/testbed']
    mounts = list(cfg.binds)
    if arm != 'base':
        mounts.append((cfg.snapshot, '/opt/pp/app'))
    for src, dest in mounts:
        require(',' not in str(src), 'Unsafe mount source')
        args += ['--mount', f'type=bind,src={src},dst={dest},readonly']
    require(re.fullmatch('sha256:[0-9a-f]{64}', image), 'Unpinned solver image')
    proc = subprocess.run([*args, image, '-c', 'exec sleep infinity'], capture_output=True, check=True, timeout=90)
    cid = proc.stdout.decode().strip()
    require(re.fullmatch('[0-9a-f]{64}', cid), 'Container ID')
    try:
        yield cid
    finally:
        subprocess.run([cfg.docker, 'rm', '-fv', cid], capture_output=True, check=True, timeout=90)


def solve(cfg, task, image, broker):
    if broker.arm == 'pocket-bare':
        # Fresh CLI, same task/image. Capture its first system content before any synthetic or paid response.
        reference = Broker('base', broker.issue, None, broker.work, capture=True)
        try:
            solve(cfg, task, image, reference)
        except Captured:
            broker.stock_system = reference.stock_system
        require(broker.stock_system, 'Missing native CLI prompt')
    with container(cfg, image, broker.arm) as cid:
        def shell(script, *args):
            return subprocess.run([cfg.docker, 'exec', '-i', cid, 'bash', '-ec', script, 's42', *args],
                                  input=b'', capture_output=True, timeout=90, check=True).stdout
        shell(BASE_CHECK, task['base_commit'])
        base = shell(INIT).decode().strip()
        require(re.fullmatch('[a-f0-9]{40}', base), 'Invalid baseline')
        start = time.monotonic()
        try:
            done = asyncio.run(interact(cfg.docker, cid, broker))
            proof = broker.complete(done)
            if broker.arm == 'pocket-bare':
                require(proof['opening']['system_sha256'] == reference.opening['system_sha256'], 'Bare prompt drift')
                proof['reference'] = reference.opening
        finally:
            broker.seconds = round(time.monotonic() - start, 3)
        patch = shell(DIFF, base)
        require(len(patch) <= 4194304, 'Oversize candidate')
        return proof, patch


def probe(cfg, arm, task, image, work):
    work.mkdir(mode=0o700)
    issue = (cfg.dataset / task['id'] / 'instruction.md').read_bytes().decode()
    broker = Broker(arm, issue, None, work)
    proof, patch = solve(cfg, task, image, broker)
    require(b'+omega' in patch and sum(c['role'] == 'owner' for c in broker.calls) == 5,
            'Synthetic tool round trip failed')
    return proof | {'patch_sha256': digest(patch), 'requests': len(broker.calls)}
