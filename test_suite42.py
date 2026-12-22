import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from protocol import ARMS, Config, plan, tasks, save, load, encode
from suite42 import claim_info, finish, history, retryable, run
from status import Feed
from wire import Broker, TransportFailure, count_tokens, metrics


class SuiteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir='.')))
        (self.root / 'claims').mkdir()
        self.protocol = plan('a'*40, 'b'*32)

    def test_balanced_schedule(self):
        slots = self.protocol['slots']
        self.assertEqual(len(slots), 504)
        self.assertEqual(len({(s['arm'], s['pass'], s['task']) for s in slots}), 504)
        for arm in ARMS:
            self.assertEqual(sum(s['arm']==arm for s in slots), 126)
        for i in range(42):
            first = [slots[i*4+p*168]['arm'] for p in range(3)]
            self.assertEqual(len(set(first)), 3)
        self.assertEqual(sum(t['failToPass'] for t in tasks()), 79)
        self.assertEqual(sum(t['passToPass'] for t in tasks()), 5341)
        with self.assertRaises(ValueError):
            plan('HEAD')

    def test_feed_and_lower_bound(self):
        feed = Feed(self.root, self.protocol, {})
        feed.refresh('planned')
        before = load(feed.path)
        self.assertEqual(len(before['slots']), 504)
        self.assertIsNone(before['started_at'])
        save(self.root / 'paid.json', {})
        info = count_tokens({'prompt_tokens': 100, 'completion_tokens': 10,
                             'prompt_tokens_details': {'cached_tokens': 20}})
        stats = dict(**metrics([{'tokens':info}, {}]), seconds=1.5)
        self.assertEqual(stats['input'],80)
        self.assertAlmostEqual(stats['cost'],(80*.15+20*.003+10*.6)/1e6)
        feed.refresh('running',0,[],stats)
        self.assertEqual(load(feed.path)['slots'][0]['status'],'running')
        feed.refresh('running',0,[dict(**stats,status='graded',resolved=True,proof='PRIVATE')])
        data = load(feed.path)
        self.assertIsInstance(data['started_at'],float)
        self.assertEqual(data['slots'][0]['status'],'passed')
        self.assertTrue(data['summary']['base']['lower_bound'])
        self.assertNotIn('PRIVATE',feed.path.read_text())
        self.assertNotIn(tasks()[0]['id'],feed.path.read_text())

    def test_missing_usage_is_not_a_solver_error(self):
        async def check():
            broker = Broker('base','offline',None,self.root)
            record = {}
            lines = iter([b'data: ' + encode({'usage': {'completion_tokens':1},
                          'choices':[{'finish_reason':'stop'}]}), b'data: [DONE]'])
            async def read():
                return next(lines)
            async def send(_):
                pass
            await broker.forward(read, 'id', send, record)
            self.assertEqual(record['status'], 'complete')
            self.assertEqual(metrics([record])['missing_usage'],1)
        asyncio.run(check())

    def test_retry_eligibility(self):
        for code in ['network','timeout',408,429,503]:
            self.assertTrue(retryable(dict(status='infra',resolved=None,reason='provider',code=code)))
        for status in ['budget','human-block','error','graded']:
            self.assertFalse(retryable(dict(status=status,resolved=False,reason='provider',code=429)))
        for code in [401,403,400]:
            self.assertFalse(TransportFailure(code).transient)

    def test_cross_run_and_selective_replacement_rejected(self):
        for n in [1,2]:
            folder=self.root/'claims'/f'000-{n}'
            folder.mkdir()
            claim=claim_info('b'*32,'seal',0,self.protocol['slots'][0],n)
            save(folder/'claim.json',claim)
            finish(folder, claim, dict(status='graded',resolved=False,seconds=1,**metrics([])))
            if n==1:
                self.assertEqual(len(history(self.root,self.protocol,'seal')),1)
                with self.assertRaises(ValueError):
                    history(self.root,self.protocol,'different')
        with self.assertRaises(ValueError):
            history(self.root,self.protocol,'seal')

    def test_resume_spends_interrupted_claim(self):
        folder=self.root/'claims'/'000-1'
        folder.mkdir()
        claim=claim_info('b'*32,'seal',0,self.protocol['slots'][0],1)
        save(folder/'claim.json',claim)
        save(folder/'wire.json',dict(calls=[{}]))
        result=history(self.root,self.protocol,'seal',recover=object())[0]['attempts'][0]
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['missing_usage'],1)
        self.assertFalse(retryable(result))

    def test_no_network_coordinator_and_resume(self):
        # Tiny synthetic batch exercises the real two-lane coordinator, journal, feed and exporter.
        from types import SimpleNamespace
        proto = dict(self.protocol, slots=self.protocol['slots'][:8])
        cfg = SimpleNamespace(prompt_key=lambda: 'offline')
        pins = dict(images={t['id']: {} for t in tasks()[:2]})
        data = dict(probes=dict.fromkeys(ARMS))
        def fake(cfg, folder, slot, task, key, image, expected, progress):
            progress([])
            return dict(status='budget', resolved=None, seconds=2, **metrics([]))
        with patch('suite42.attempt', side_effect=fake) as solve, patch('suite42.signal.signal'):
            run(cfg,self.root,proto,pins,data,False)
            run(cfg,self.root,proto,pins,data,True)
            self.assertEqual(solve.call_count,8)
            with self.assertRaises(ValueError):
                run(cfg,self.root,proto,pins,data,False)
        self.assertEqual(load(self.root/'status.json')['phase'],'complete')
        public = self.root/'public'
        self.assertEqual(len((public/'trials.csv').read_text().splitlines()),9)
        self.assertEqual(load(public/'summary.json')['overall']['final']['statuses']['budget'],8)
        for name in ('chart', 'cost'):
            self.assertIn('<svg', (public/(name+'.svg')).read_text())
        self.assertNotIn(tasks()[0]['id'],(public/'trials.json').read_text())

    def test_zenity_is_masked_and_time_limited(self):
        cfg = object.__new__(Config)
        cfg.desktop={'WAYLAND_DISPLAY':'test'}
        with patch('protocol.subprocess.run') as prompt:
            prompt.return_value.returncode=1
            prompt.return_value.stdout=b''
            with self.assertRaises(ValueError):
                cfg.prompt_key()
            self.assertEqual(prompt.call_args.kwargs['timeout'],300)
            self.assertIn('--password',prompt.call_args.args[0])
            self.assertEqual(prompt.call_args.kwargs['env'],cfg.desktop)


if __name__ == '__main__':
    unittest.main()
