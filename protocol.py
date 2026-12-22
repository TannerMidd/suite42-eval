"""Portable inputs and fixed parameters. All host paths stay outside the protocol."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / 'manifest.json'
DIGEST = '518ddad2e1ac120aa680c17399ce3145c40b31df3859fa3c52a87213d4b66d90'
ARMS = ('base', 'pocket', 'roam', 'pocket-bare')
MODEL = 'deepseek-v4.1-flash'
RATES = {'input': 0.15, 'output': 0.6, 'cache_read': 0.003, 'cache_write': 0}
LIMITS = dict(requests=80, output=384000, solver=2700, verifier=3000, broker=600,
              lanes=2, cpus=2, memory_gib=6, pids=512, retries=1)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(encode(data) + b'\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load(path):
    return json.loads(path.read_bytes())


def tasks():
    require(digest(MANIFEST.read_bytes()) == DIGEST, 'Manifest drift')
    data = load(MANIFEST)
    require(len(data) == len({t['id'] for t in data}) == 42, 'Task inventory')
    return data


def plan(commit, run_id=None):
    require(re.fullmatch('[0-9a-f]{40}', commit), 'S42_COMMIT must be a full git commit ID')
    labels = {'base': 'Base Pi CLI 1.10.0', 'pocket': 'Pi Pocket 0.36.12 @ ' + commit,
              'roam': 'Pi Roam · Pi Pocket 0.36.12 @ ' + commit,
              'pocket-bare': 'Pi Pocket bare · 0.36.12 @ ' + commit}
    slots = []
    for p in range(3):
        for i, task in enumerate(tasks()):
            for j in range(len(ARMS)):
                slots.append({'arm': ARMS[(p+i+j) % len(ARMS)], 'pass': p+1, 'task': task['id']})
    return dict(run_id=run_id, version=1, labels=labels, slots=slots, commit=commit,
                model='opencode-go/' + MODEL, thinking='high', limits=LIMITS, rates=RATES,
                manifest=DIGEST, extensions='native desktop defaults; pocket-bare retains only mandatory prompt.ts and substitutes CLI system text')


def inventory(root):
    tree = hashlib.sha256()
    for f in sorted(root.rglob('*')):
        name = f.relative_to(root).as_posix()
        if f.is_symlink():
            require(f.resolve(strict=True).is_relative_to(root), 'External runtime symlink')
            item = ['link', name, os.readlink(f)]
        elif f.is_file():
            with f.open('rb') as fp:
                item = ['file', name, f.stat().st_mode, hashlib.file_digest(fp, 'sha256').hexdigest()]
        else:
            require(f.is_dir(), 'Unexpected runtime entry')
            continue
        tree.update(encode(item))
    return tree.hexdigest()


class Config:
    def __init__(self):
        self.commit = os.environ['S42_COMMIT']
        self.results = Path(os.environ['S42_RESULTS']).resolve()
        self.dataset = Path(os.environ['S42_DATASET']).resolve(strict=True)
        self.app = Path(os.environ['S42_POCKET']).resolve(strict=True)
        self.modules = Path(os.getenv('S42_MODULES', self.app / 'node_modules')).resolve(strict=True)
        self.node = Path(os.environ['S42_NODE']).resolve(strict=True)
        self.atomic = os.getenv('S42_LIBATOMIC')
        self.docker = str(Path(shutil.which(os.getenv('S42_DOCKER', 'docker'))).resolve(strict=True))
        self.grader_tag = os.getenv('S42_GRADER', 'pocket-swe-grader:{id}')
        self.desktop = {k: os.environ[k] for k in ('WAYLAND_DISPLAY', 'DISPLAY', 'XDG_RUNTIME_DIR',
                        'XAUTHORITY', 'LANG', 'PATH', 'DBUS_SESSION_BUS_ADDRESS') if k in os.environ}

    def isolate(self):
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.environ.clear()
        os.environ.update(PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8', TZ='UTC')
        self.results.mkdir(exist_ok=True, mode=0o700, parents=True)
        require(self.results.stat().st_uid == os.getuid() and not self.results.stat().st_mode & 0o077,
                'Use a private output directory (mode 700)')
        home = self.results / 'scratch'
        home.mkdir(exist_ok=True)
        os.environ.update(HOME=str(home), TMPDIR=str(home))
        tempfile.tempdir = str(home)

    def prompt_key(self):
        require(self.desktop.keys() & {'WAYLAND_DISPLAY', 'DISPLAY'}, 'No desktop display')
        answer = subprocess.run(['zenity', '--password', '--title=Suite42 · paid OpenCode Go key', '--timeout=300'],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=self.desktop, timeout=300)
        raw = answer.stdout.rstrip(b'\r\n')
        require(answer.returncode == 0 and len(raw) >= 12 and all(33 <= c <= 126 for c in raw),
                'No valid desktop credential received')
        return raw.decode('ascii')

    def inspect(self, ref):
        result = subprocess.run([self.docker, 'image', 'inspect', ref, '--format', '{{.Id}}'],
                                capture_output=True, timeout=30)
        image = result.stdout.decode().strip()
        require(not result.returncode and re.fullmatch('sha256:[a-f0-9]{64}', image), 'Image missing: ' + ref)
        return image

    def images(self, task):
        return {'base': self.inspect(task['image']), 'grader': self.inspect(self.grader_tag.format(id=task['environment']))}

    def check_data(self, task):
        for name, expected in task['sha256'].items():
            path = self.dataset / task['id'] / name
            require(path.resolve(strict=True) == path and digest(path.read_bytes()) == expected,
                    f"Dataset drift: {task['id']}/{name}")

    @contextlib.contextmanager
    def runtime(self):
        # Only committed app files enter the container. Never mount the developer checkout or its .git.
        with tempfile.TemporaryDirectory() as scratch:
            self.snapshot = Path(scratch) / 'app'
            cmd = ['git', '-C', str(self.app), 'archive', self.commit, 'bin', 'src', 'web', 'docs',
                   'package.json', 'package-lock.json', 'LICENSE']
            with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
                with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                    archive.extractall(self.snapshot, filter='data')
                require(proc.wait() == 0, 'Git archive failed')
            require(load(self.snapshot / 'package.json')['version'] == '0.36.12', 'Pocket version drift')
            pi = self.modules / '@earendil-works'
            for name in ('pi-coding-agent', 'pi-ai', 'pi-durable'):
                require(load(pi / name / 'package.json')['version'] == '1.10.0', 'Pi version drift')
            catalog = load(pi / 'pi-ai/dist/providers/data/opencode-go.json')['openai-completions']['chat:' + MODEL]
            require(catalog['maxTokens'] == LIMITS['output'] and catalog['cost'] == dict(input=0.15, output=0.6,
                    cacheRead=0.003, cacheWrite=0), 'Catalog drift')
            adapter = Path(scratch) / 'adapter'
            adapter.mkdir()
            for name in ('base', 'driver', 'owner', 'session', 'transport'):
                shutil.copyfile(ROOT / 'adapter' / (name + '.mjs'), adapter / (name + '.mjs'))
            for entry in Path(scratch).rglob('*'):
                if not entry.is_symlink():
                    entry.chmod(0o755 if entry.is_dir() or entry.stat().st_mode & 0o100 else 0o644)
            self.binds = [(self.node, '/opt/pp/bin/node'), (self.modules, '/opt/pp/node_modules'),
                          (adapter, '/opt/pp/adapter')]
            if self.atomic:
                self.binds.append((Path(self.atomic).resolve(strict=True), '/opt/pp/bin/libatomic.so.1'))
            yield self

    def pins(self):
        files = {p.name: digest(p.read_bytes()) for p in sorted(ROOT.glob('*.py')) if not p.name.startswith('test_')}
        files['app'] = inventory(self.snapshot)
        for path, target in self.binds:
            files[target] = inventory(path) if path.is_dir() else digest(path.read_bytes())
        images, envs = {}, {}
        for task in tasks():
            self.check_data(task)
            if task['image'] not in envs:
                envs[task['image']] = self.images(task)
            images[task['id']] = envs[task['image']]
        return dict(files=files, images=images)
