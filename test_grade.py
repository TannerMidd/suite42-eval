"""Synthetic inputs only. All Docker calls are simulated."""

import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import grade


TEMPLATE = '''set -uo pipefail
python -m pip install -e .
echo 'diff --git broken' > /tmp/test_patch.diff
run-tests || true
test_spec   = make_test_spec(datum)
with f:
    content = f.read()
    f.seek(0)
    f.write(content)
    f.truncate()
eval_status_map, found = get_logs_eval(test_spec, test_log_path)
'''
IMAGE = 'sha256:' + 'a' * 64
CID = 'b' * 64


class ParserTests(unittest.TestCase):
    def normalize(self, content, repo='django/django'):
        spec = SimpleNamespace(repo=repo, FAIL_TO_PASS=['test_x'], PASS_TO_PASS=['test_y'])
        text = grade._script(TEMPLATE, dict(repo=repo, test_patch='diff'))
        block = text[text.index('with f:'):text.index(grade.PARSE)]
        namespace = dict(f=io.StringIO(content), test_spec=spec)
        exec(block, namespace)
        return namespace['content']

    def test_joined_result_requires_expected_names_and_failure_trace(self):
        line = 'test_x ... test_y ... ok\n'
        trace = 'FAIL: test_x (case=1)\n'
        self.assertEqual(self.normalize(line + trace), 'test_x ... FAIL\ntest_y ... ok\n' + trace)
        for text in (line, line.replace('test_y', 'other') + trace):
            self.assertEqual(self.normalize(text), text)
        self.assertEqual(self.normalize(line + trace, 'other'), line + trace)

    def test_subtest_requires_unique_parent_child_and_trace(self):
        parent = 'test_x ... \n'
        child = '  test_x (arg=1) ... ERROR\n'
        trace = ('=' * 70 + '\nERROR: test_x (arg=1)\n' + '-' * 70 + '\n'
                 'Traceback (most recent call last):\n  File "/testbed/file.py", line 3, in test_x\n')
        log = parent + child + trace
        self.assertEqual(self.normalize(log), 'test_x ... ERROR\n' + child + trace)
        for part in (parent, child, trace):
            for replacement in ('', part * 2, part.replace('test_x', 'other')):
                text = log.replace(part, replacement)
                self.assertEqual(self.normalize(text), text)
        for text in (log.replace(parent, 'test_x ... ok\n'), log.replace('ERROR:', 'FAIL:'),
                     log.replace('ERROR\n', 'ok\n'), log.replace('arg=1', 'arg=2', 1),
                     log.replace('in test_x', 'in other')):
            self.assertEqual(self.normalize(text), text)

    def test_missing_ids_recorded_before_scoring(self):
        text = grade._script(TEMPLATE, dict(repo='other', test_patch='diff'))
        spec = SimpleNamespace(FAIL_TO_PASS=['x'], PASS_TO_PASS=['y'])
        report = {'item': {}}
        exec(text[text.index(grade.PARSE):], dict(test_spec=spec, report_map=report,
             instance_id='item', test_log_path='log', get_logs_eval=lambda *_: ({'y': 'ok'}, True)))
        self.assertEqual(report['item']['missing_tests'], ['x'])


class GradingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        self.dataset = Path(tmp.name)
        self.work = self.dataset / 'evidence'
        self.tests = self.dataset / 'item' / 'tests'
        self.tests.mkdir(parents=True)
        self.task = dict(id='item', base_commit='c' * 40, version='1', failToPass=1, passToPass=1,
                         sha256={})
        self.config = dict(repo='example', instance_id='item', base_commit='c' * 40, version='1',
                           patch='private-reference', hints_text='private-hint',
                           test_patch="first\n\n'quoted' $value\n", FAIL_TO_PASS='["x"]',
                           PASS_TO_PASS='["y"]')
        self.source('test.sh', TEMPLATE)
        self.source('config.json', json.dumps(self.config))
        self.groups = dict(FAIL_TO_PASS=dict(success=['x'], failure=[]),
                           PASS_TO_PASS=dict(success=['y'], failure=[]))
        self.row = dict(tests_status=self.groups, patch_successfully_applied=True,
                        missing_tests=[], resolved=True)
        self.reward = b'1\n'
        self.code = 0
        self.timeout = False
        self.apply_code = 0
        self.applied = []
        mock = patch('grade.subprocess.run', side_effect=self.docker)
        self.run_mock = mock.start()
        self.addCleanup(mock.stop)

    def source(self, name, content):
        (self.tests / name).write_bytes(content.encode())
        self.task['sha256']['tests/' + name] = hashlib.sha256(content.encode()).hexdigest()

    def docker(self, args, **options):
        self.assertEqual(args[0], 'docker-cli')
        output, code = b'', 0
        if args[1] == 'run':
            for flag in ('--pull=never', '--network=none', '--cap-drop=ALL', IMAGE):
                self.assertIn(flag, args)
            self.assertEqual(args.count('--mount'), 1)
            kind, src, dst, mode = args[args.index('--mount') + 1].split(',')
            self.assertEqual((kind, dst, mode), ('type=bind', 'dst=/tests', 'readonly'))
            tests = Path(src.removeprefix('src='))
            self.assertTrue(tests.is_relative_to(self.work))
            config = json.loads((tests / 'config.json').read_bytes())
            self.assertEqual(config, dict(self.config, patch='', hints_text=''))
            script = (tests / 'test.sh').read_text()
            self.assertIn(shlex.quote(self.config['test_patch']), script)
            self.assertIn('--no-build-isolation --no-deps', script)
            self.assertIn('set -euo pipefail', script)
            self.assertIn('exit 70', script)
            self.assertNotIn('make_test_spec(datum)', script)
            output = CID.encode()
        elif args[1] == 'rm':
            self.assertEqual(args[2:], ['-fv', CID])
        else:
            self.assertEqual(args[1:4], ['exec', '-i', CID])
            if args[4] == 'bash':
                self.assertEqual(args[-1], self.task['base_commit'])
            elif args[4] == 'git':
                self.assertEqual(args[5:], ['apply', '--index', '-'])
                self.applied.append(options['input'])
                code = self.apply_code
            elif args[4] == 'env':
                self.assertIn('UV_OFFLINE=1', args)
                self.assertIn('PIP_NO_INDEX=1', args)
                self.assertEqual(options['timeout'], 3000)
                if self.timeout:
                    raise subprocess.TimeoutExpired(args, 3000)
                output, code = b'private-log', self.code
            else:
                self.assertEqual(args[4], 'head')
                output = self.reward if args[-1].endswith('reward.txt') else json.dumps({'item': self.row}).encode()
        return subprocess.CompletedProcess(args, code, output)

    def outcome(self, candidate=b'candidate'):
        result = grade.grade(self.task, self.dataset, IMAGE, 'docker-cli', candidate, self.work)
        self.assertNotIn('private', json.dumps(result))
        self.assertNotIn(str(self.dataset), json.dumps(result))
        if self.run_mock.called:
            self.assertEqual(self.run_mock.call_args.args[0][1:], ['rm', '-fv', CID])
        if result['status'] != 'graded':
            self.assertIsNone(result['resolved'])
        return result

    def failed(self):
        self.groups['FAIL_TO_PASS'] = dict(success=[], failure=['x'])
        self.row['resolved'], self.reward, self.code = False, b'0', 1

    def test_candidate_and_private_evidence(self):
        result = self.outcome()
        self.assertEqual(result['status'], 'graded')
        self.assertIs(result['resolved'], True)
        self.assertEqual(self.applied, [b'candidate'])
        self.assertEqual({p.name for p in self.work.iterdir()}, {'report.json', 'verdict.json', 'verifier.log'})
        self.assertEqual((self.work / 'verifier.log').read_bytes(), b'private-log')

    def test_empty_control(self):
        self.failed()
        self.assertIs(self.outcome(None)['resolved'], False)
        self.assertFalse(self.applied)

    def test_gold_control(self):
        self.assertIs(self.outcome('gold')['resolved'], True)
        self.assertEqual(self.applied, [self.config['patch'].encode()])

    def test_gold_control_failure_is_not_a_score(self):
        self.failed()
        self.assertEqual(self.outcome('gold')['status'], 'infra')

    def test_empty_control_requires_preserved_tests(self):
        self.failed()
        self.groups['PASS_TO_PASS'] = dict(success=[], failure=['y'])
        self.assertEqual(self.outcome(None)['status'], 'infra')

    def test_zero_byte_candidate_is_not_a_control(self):
        self.failed()
        self.groups['PASS_TO_PASS'] = dict(success=[], failure=['y'])
        self.assertIs(self.outcome(b'')['resolved'], False)

    def test_missing_id_is_not_a_failure_score(self):
        self.failed()
        self.row['missing_tests'] = ['x']
        self.assertEqual(self.outcome()['status'], 'infra')

    def test_wrong_identity_same_count(self):
        self.groups['PASS_TO_PASS']['success'] = ['x']
        self.assertEqual(self.outcome()['status'], 'infra')

    def test_changed_source_stops_before_launch(self):
        (self.tests / 'config.json').write_text('{}')
        self.assertEqual(self.outcome()['status'], 'infra')
        self.run_mock.assert_not_called()

    def test_duplicate_ids_stop_before_launch(self):
        self.source('config.json', json.dumps(dict(self.config, PASS_TO_PASS='["x"]')))
        self.assertEqual(self.outcome()['status'], 'infra')
        self.run_mock.assert_not_called()

    def test_exit_disagrees(self):
        self.code = 1
        self.assertEqual(self.outcome()['status'], 'infra')

    def test_reward_disagrees(self):
        self.reward = b'0'
        self.assertEqual(self.outcome()['status'], 'infra')

    def test_report_disagrees(self):
        self.row['resolved'] = False
        self.assertEqual(self.outcome()['status'], 'infra')

    def test_timeout_cleans_up(self):
        self.timeout = True
        self.assertEqual(self.outcome()['status'], 'budget')

    def test_bad_candidate_cleans_up(self):
        self.apply_code = 1
        self.assertEqual(self.outcome()['status'], 'error')


if __name__ == '__main__':
    unittest.main()
