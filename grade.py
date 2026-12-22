"""Native Suite42 grading in a fresh offline verifier. No solver state is reused."""

import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile


GROUPS = ('FAIL_TO_PASS', 'PASS_TO_PASS')
BASE_CHECK = '''
        # Some official images finish with a repository-setup commit, not the task commit.
        git diff --quiet HEAD --
        git checkout --quiet --detach "$1"
        test "$(git rev-parse HEAD)" = "$1"
        git diff --quiet HEAD --
        test -z "$(git ls-files --others --exclude-standard)"
        test -x /opt/miniconda3/envs/testbed/bin/python
'''

# Construct the parser's TestSpec without generating online setup scripts.
OFFLINE_SPEC = '''from swebench.harness.test_spec.test_spec import TestSpec, MAP_REPO_TO_EXT, MAP_REPO_VERSION_TO_SPECS
repo = datum["repo"]
version = datum["version"]
test_spec = TestSpec(
    instance_id=datum[KEY_INSTANCE_ID], repo=repo, version=version, arch="x86_64",
    FAIL_TO_PASS=json.loads(datum[FAIL_TO_PASS]), PASS_TO_PASS=json.loads(datum[PASS_TO_PASS]),
    language=MAP_REPO_TO_EXT[repo], docker_specs=MAP_REPO_VERSION_TO_SPECS[repo][version].get("docker_specs", {}),
    repo_script_list=[], env_script_list=[], eval_script_list=[], namespace=None,
)'''

# Only split a joined Django result when the first test also has a failure traceback.
NORMALIZE = r'''
if test_spec.repo == 'django/django':
    import re
    expected = set(test_spec.FAIL_TO_PASS + test_spec.PASS_TO_PASS)
    failed = {}
    for name in expected:
        match = re.search(r'^(FAIL|ERROR): ' + re.escape(name) + r' \([^\n]+\)$', content, re.M)
        if match:
            failed[name] = match[1]
    normalized = []
    for line in content.splitlines(keepends=True):
        while ' ... ' in line:
            first, rest = line.split(' ... ', 1)
            if first not in failed or rest.split(' ... ', 1)[0] not in expected:
                break
            normalized.append(first + ' ... ' + failed[first] + '\n')
            line = rest
        normalized.append(line)
    content = ''.join(normalized)
'''

# Django may print an empty parent status, then an indented subtest error.
# Recover only a unique failure with the identical subtest and a real traceback.
SUBTEST = r'''
if test_spec.repo == 'django/django':
    lines = content.splitlines(keepends=True)
    for i, line in enumerate(lines[:-1]):
        if not line.endswith(' ... \n'):
            continue
        name = line[:-6]
        if name not in expected:
            continue
        child, sep, status = lines[i + 1].rstrip('\n').rpartition(' ... ')
        if not sep or status not in ('ERROR', 'FAIL') or not child.startswith('  ' + name + ' (') or not child.endswith(')'):
            continue
        parents = [s for s in lines if s.startswith(name + ' ... ')]
        children = [s for s in lines if s.startswith('  ' + name + ' (')]
        traces = [j for j, s in enumerate(lines) if s.startswith(('ERROR: ' + name, 'FAIL: ' + name))]
        if len(parents) != 1 or len(children) != 1 or len(traces) != 1:
            continue
        j = traces[0]
        if j <= i + 2 or j + 3 >= len(lines) or lines[j - 1] != '=' * 70 + '\n':
            continue
        if lines[j:j+3] != [status + ': ' + child[2:] + '\n', '-' * 70 + '\n', 'Traceback (most recent call last):\n']:
            continue
        if not lines[j + 3].startswith('  File "/testbed/') or not lines[j + 3].endswith(', in ' + name.split(' ', 1)[0] + '\n'):
            continue
        lines[i] = name + ' ... ' + status + '\n'
    content = ''.join(lines)
'''

PARSE = 'eval_status_map, found = get_logs_eval(test_spec, test_log_path)'
CHECK_IDS = '''
required_ids = set(test_spec.FAIL_TO_PASS + test_spec.PASS_TO_PASS)
report_map[instance_id]['missing_tests'] = sorted(required_ids.difference(eval_status_map))
'''


class _Invalid(Exception):
    """Only fixed, public reason codes may reach the caller."""


def _require(condition, reason):
    if not condition:
        raise _Invalid(reason)


def _source(task, dataset, name):
    path = dataset / task['id'] / name
    _require(path.resolve(strict=True) == path and path.is_file(), 'invalid_source')
    raw = path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == task['sha256'][name], 'source_mismatch')
    return raw.decode().replace('\r\n', '\n')


def _expected(task, config):
    _require(config['instance_id'] == task['id'] and config['base_commit'] == task['base_commit']
             and config['version'] == task['version'], 'task_mismatch')
    expected = {key: json.loads(config[key]) for key in GROUPS}
    for key, count in zip(GROUPS, ('failToPass', 'passToPass')):
        ids = expected[key]
        _require(isinstance(ids, list) and len(ids) == task[count] > 0
                 and all(isinstance(i, str) and i for i in ids), 'invalid_inventory')
    ids = expected['FAIL_TO_PASS'] + expected['PASS_TO_PASS']
    _require(len(ids) == len(set(ids)), 'duplicate_test')
    return expected


def _script(text, config):
    # The generated shell diff can lack blank context lines. Use the intact patch.
    start = "echo 'diff --git"
    end = ' > /tmp/test_patch.diff'
    before = '    content = f.read()\n'
    seek = '    f.seek(0)\n'
    spec = 'test_spec   = make_test_spec(datum)'
    markers = (start, end, before, seek, spec, PARSE, 'set -uo pipefail', ' || true')
    _require(all(text.count(m) == 1 for m in markers), 'unknown_template')
    text = text.replace('set -uo pipefail', 'set -euo pipefail')
    text = text.replace('python -m pip install -e .',
                        'python -m pip install --no-build-isolation --no-deps -e .')
    text = text.replace(' || true', ' || { rc=$?; test "$rc" = 1 || exit 70; }')
    text = text.replace(spec, OFFLINE_SPEC)
    first = text.index(start)
    last = text.index(end, first)
    text = text[:first] + "printf '%s' " + shlex.quote(config['test_patch']) + text[last:]
    block = ''.join('    ' + line + '\n' for line in NORMALIZE.splitlines())
    text = text.replace(before, before + block)
    text = text.replace(PARSE, PARSE + CHECK_IDS)
    if config['repo'] == 'django/django':
        extra = ''.join('    ' + line + '\n' for line in SUBTEST.splitlines())
        text = text.replace(seek, extra + seek)
    return text


def _score(name, expected, report, reward, code, control):
    row = report[name]
    _require(row['patch_successfully_applied'] is True and row['missing_tests'] == [],
             'incomplete_log')
    groups = row['tests_status']
    failures = 0
    for key in GROUPS:
        passed = groups[key]['success']
        failed = groups[key]['failure']
        _require(isinstance(passed, list) and isinstance(failed, list)
                 and sorted(passed + failed) == sorted(expected[key]), 'unexpected_tests')
        failures += len(failed)
    resolved = failures == 0
    _require(row['resolved'] is resolved and reward == str(int(resolved))
             and code == int(not resolved), 'inconsistent_verdict')
    if control is None:
        _require(not groups['FAIL_TO_PASS']['success'] and not groups['PASS_TO_PASS']['failure'],
                 'empty_control_mismatch')
    elif control == 'gold':
        _require(resolved, 'gold_control_mismatch')
    return dict(status='graded', resolved=resolved, reason='passed' if resolved else 'failed',
                failed_tests=failures)


def _run(docker, *args, data=b'', check=True, timeout=90):
    return subprocess.run([docker, *args], input=data, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=check, timeout=timeout)


def _evidence(path, data):
    with path.open('xb') as f:
        path.chmod(0o600)
        f.write(data)


def _verify(task, image, docker, tests, patch, work):
    _require(',' not in str(tests), 'invalid_mount')
    result = _run(docker, 'run', '-d', '--pull=never', '--network=none', '--cap-drop=ALL',
                  '--security-opt=no-new-privileges', '--pids-limit=512', '--memory=6g',
                  '--cpus=2', '--log-driver=none', '--entrypoint=/bin/bash', '-w', '/testbed',
                  '--mount', f'type=bind,src={tests},dst=/tests,readonly',
                  image, '-c', 'exec sleep infinity')
    cid = result.stdout.decode().strip()
    _require(re.fullmatch(r'[0-9a-f]{64}', cid), 'invalid_container')

    def execute(*args, **kwargs):
        return _run(docker, 'exec', '-i', cid, *args, **kwargs)

    try:
        execute('bash', '-ec', BASE_CHECK, 'check', task['base_commit'])
        if patch:
            applied = execute('git', 'apply', '--index', '-', data=patch, check=False)
            _require(not applied.returncode, 'patch_rejected')
        result = execute('env', 'UV_OFFLINE=1', 'PIP_NO_INDEX=1', 'PIP_DISABLE_PIP_VERSION_CHECK=1',
                         'bash', '-o', 'pipefail', '-c',
                         'mkdir -p /logs/verifier && bash /tests/test.sh 2>&1 | tail -c 4000000',
                         check=False, timeout=3000)
        _evidence(work / 'verifier.log', result.stdout[-4_000_000:])
        _require(result.returncode in (0, 1), 'verifier_exit')
        raw = execute('head', '-c', '2000001', '/logs/verifier/report.json').stdout
        reward = execute('head', '-c', '51', '/logs/verifier/reward.txt').stdout
        _require(len(raw) <= 2_000_000 and len(reward) <= 50, 'oversized_verdict')
        _evidence(work / 'report.json', raw)
        reward = reward.decode().strip()
        verdict = dict(reward=reward, exit=result.returncode)
        _evidence(work / 'verdict.json', json.dumps(verdict).encode())
        return json.loads(raw), reward, result.returncode
    finally:
        _run(docker, 'rm', '-fv', cid)


def grade(task, dataset, image, docker, patch, work):
    """Grade bytes, None (strict empty control) or 'gold' (strict reference control).

    Supply the Harbor dataset root, a local offline grader image ID and a fresh
    private evidence directory. Never expose the dataset or evidence to a solver.
    """
    if not isinstance(patch, bytes) and patch not in (None, 'gold'):
        return dict(status='error', resolved=None, reason='invalid_patch')
    try:
        _require(re.fullmatch(r'sha256:[0-9a-f]{64}', image), 'unpinned_image')
        _require(re.fullmatch(r'[\w-][\w.-]*', task['id'])
                 and re.fullmatch(r'[a-f0-9]{40}', task['base_commit']), 'invalid_task')
        root = dataset.resolve(strict=True)
        config = json.loads(_source(task, root, 'tests/config.json'))
        expected = _expected(task, config)
        script = _script(_source(task, root, 'tests/test.sh'), config)
        candidate = config['patch'].encode() if patch == 'gold' else patch
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work.resolve()) as scratch:
            # The parent stays private. The bind itself must work without DAC_OVERRIDE.
            tests = Path(scratch) / 'tests'
            tests.mkdir()
            (tests / 'test.sh').write_text(script, encoding='utf-8')
            public = dict(config, patch='', hints_text='')
            (tests / 'config.json').write_text(json.dumps(public), encoding='utf-8')
            tests.chmod(0o755)
            for path in tests.iterdir():
                path.chmod(0o644)
            report, reward, code = _verify(task, image, docker, tests, candidate, work)
        return _score(task['id'], expected, report, reward, code, patch)
    except _Invalid as error:
        reason = str(error)
        if reason == 'patch_rejected' and isinstance(patch, bytes):
            return dict(status='error', resolved=None, reason=reason)
    except subprocess.TimeoutExpired as error:
        if error.timeout == 3000:
            return dict(status='budget', resolved=None, reason='verifier_timeout')
        reason = 'docker_timeout'
    except subprocess.SubprocessError:
        reason = 'docker_error'
    except OSError:
        reason = 'io_error'
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        reason = 'invalid_grading_data'
    return dict(status='infra', resolved=None, reason=reason)
