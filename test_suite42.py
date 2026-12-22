import asyncio
import errno
import http.client
import socket
import ssl
from pathlib import Path
import os
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from protocol import ARMS, Config, digest, plan, tasks, save, load, encode
from suite42 import (attempt, claim_info, confirmed, finish, history, main, probe_evidence,
                     qualify, record_claim, retry_delay, retryable, run, sealed)
from solver import exchange
from status import Feed
from wire import Broker, CORE, MODEL, URL, TransportFailure, count_tokens, metrics


class SuiteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir='.'))).resolve()
        (self.root / 'claims').mkdir()
        save(self.root / 'ledger.json', {})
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
                          'choices':[{'finish_reason':'stop'}]}) + b'\n', b'\n', b'data: [DONE]\n',b'\n'])
            async def read():
                return next(lines)
            async def send(_):
                pass
            await broker.forward(read, 'id', send, record)
            self.assertEqual(record['status'], 'complete')
            self.assertEqual(metrics([record])['missing_usage'],1)
        asyncio.run(check())

    def test_retry_eligibility(self):
        for code in ['connection_reset','connection_refused','temporary_dns','remote_disconnect',
                     'incomplete_response','timeout',408,429,503]:
            self.assertTrue(retryable(dict(status='infra',resolved=None,reason='provider',code=code)))
        for status in ['budget','human-block','error','graded']:
            self.assertFalse(retryable(dict(status=status,resolved=False,reason='provider',code=429)))
        for code in ['network','io_error','tls_error','http_protocol','dns_error',401,403,400]:
            self.assertFalse(TransportFailure(code).transient)

    def test_cross_run_and_selective_replacement_rejected(self):
        for n in [1,2]:
            claim=claim_info('b'*32,'seal',0,self.protocol['slots'][0],n)
            folder=record_claim(self.root, claim)
            finish(folder, claim, dict(status='budget',resolved=None,seconds=1,**metrics([])))
            if n==1:
                self.assertEqual(len(history(self.root,self.protocol,'seal',self.root)),1)
                with self.assertRaises(ValueError):
                    history(self.root,self.protocol,'different',self.root)
        with self.assertRaises(ValueError):
            history(self.root,self.protocol,'seal',self.root)

    def test_resume_spends_interrupted_claim(self):
        claim=claim_info('b'*32,'seal',0,self.protocol['slots'][0],1)
        folder=record_claim(self.root, claim)
        save(folder/'wire.json',dict(calls=[{}]))
        result=history(self.root,self.protocol,'seal',self.root,recover=True)[0]['attempts'][0]
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['missing_usage'],1)
        self.assertFalse(retryable(result))

    def test_no_network_coordinator_and_resume(self):
        # Tiny synthetic batch exercises the real two-lane coordinator, journal, feed and exporter.
        proto = dict(self.protocol, slots=self.protocol['slots'][:8])
        cfg = SimpleNamespace(prompt_key=lambda: 'offline', dataset=self.root)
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
        self.assertEqual(load(self.root/'status.json')['phase'],'drained')
        public = self.root/'public'
        self.assertEqual(len((public/'trials.csv').read_text().splitlines()),9)
        self.assertEqual(load(public/'summary.json')['overall']['final']['statuses']['budget'],8)
        for name in ('chart', 'cost'):
            self.assertIn('<svg', (public/(name+'.svg')).read_text())
        self.assertNotIn(tasks()[0]['id'],(public/'trials.json').read_text())

    def test_complete_phase_requires_all_grades(self):
        grade = dict(status='graded', resolved=False, seconds=1, **metrics([]))
        rows = {i:dict(attempts=[grade]) for i in range(504)}
        for expected in ('complete', 'drained'):
            feed = Feed(self.root, self.protocol, rows)
            feed.finish()
            self.assertEqual(load(feed.path)['phase'],expected)
            rows.popitem()

    def test_local_failure_overrides_concurrent_transient_provider_error(self):
        transient = dict(status='transportError',transportCode=429)
        local = dict(status='localError')
        self.assertTrue(confirmed([transient],429))
        self.assertFalse(confirmed([transient,local],429))
        self.assertFalse(confirmed([local,transient],429))
        self.assertFalse(confirmed([transient,dict(status='transportError',transportCode='tls_error')],429))

    def test_only_remote_io_can_trigger_retry(self):
        task = tasks()[0]
        case = self.root / task['id']
        case.mkdir()
        (case / 'instruction.md').write_text('offline')
        cfg = SimpleNamespace(dataset=self.root, check_data=lambda _: None)
        packet = dict(id='1', role='owner', session=None, body={'max_tokens':384000})
        for failure in ('response', 'chunk', 'end', 'remote-read', 'remote-request', 'remote-http'):
            with self.subTest(failure=failure), patch('wire.http.client.HTTPSConnection') as http:
                conn = http.return_value
                response = conn.getresponse.return_value
                response.status = 429 if failure == 'remote-http' else 200
                response.readline.side_effect = [b'data: {"choices":[{"finish_reason":"stop"}]}\n',
                                                 b'\n', b'data: [DONE]\n', b'\n']
                if failure == 'remote-read':
                    response.readline.side_effect = ConnectionResetError()
                elif failure == 'remote-request':
                    conn.request.side_effect = TimeoutError()
                async def send(msg):
                    if msg['type'] == failure:
                        raise BrokenPipeError()
                def exchange(cfg, task, image, broker):
                    asyncio.run(broker.request(packet, send))
                    self.fail('Expected an I/O failure')
                with patch.object(Broker, 'validate', return_value=b'{}'), patch('suite42.solve', exchange):
                    result = attempt(cfg, self.root, {'arm':'base'}, task, 'dummy', {'base':'mock'}, None, None)
                call = load(self.root/'wire.json')['calls'][0]
                remote = failure.startswith('remote-')
                self.assertEqual(retryable(result), remote)
                self.assertEqual(call['status'], 'transportError' if remote else 'localError')
                if not remote:
                    self.assertEqual((result['status'], result['reason']), ('error','solver_pipe'))
                    self.assertNotIn('transportCode',call)

    def test_retry_delay_uses_all_confirmed_responses(self):
        for codes, delay in [([503,429],60), ([429,503],60), ([502,503],30)]:
            calls=[dict(status='transportError',transportCode=c) for c in codes]
            save(self.root/'wire.json',dict(calls=calls,faults=[]))
            outcome=dict(status='infra',resolved=None,reason='provider',code=codes[0])
            self.assertEqual(retry_delay(self.root,outcome),delay)

    def test_unsettled_calls_and_rejected_packets_veto_retry(self):
        transient = dict(status='transportError',transportCode=429)
        for status in ('pending','aborted','protocolError','providerError','unknown'):
            self.assertFalse(confirmed([transient,dict(status=status)],429))
        self.assertFalse(confirmed([transient],429,['validationError']))
        self.assertFalse(confirmed([transient],429,['readerError']))
        for invalid in (None, {}, {'error':'private'}, 'unknown', False, 'content_filter', 'network_error'):
            self.assertFalse(confirmed([transient,dict(status='complete',finish=invalid)],429))
        self.assertTrue(confirmed([transient,dict(status='complete',finish='stop')],429))

    def test_concurrent_transport_and_nontransient_faults(self):
        # Enqueue both failures before the supervisor resumes. The first failure must not win a paid retry.
        async def exercise(order):
            stream=asyncio.StreamReader()
            broker=Broker('base','offline','dummy',self.root)
            connections=[]
            for kind in order:
                stream.feed_data(encode(dict(type='request',id=kind,role='owner',session=None,
                                             body=dict(max_tokens=384000)))+b'\n')
                if kind == 'validation':
                    continue
                conn=Mock()
                response=conn.getresponse.return_value
                response.status=429 if kind=='rate' else 200
                chunk = {
                    'malformed': b'data: not JSON',
                    'explicit': b'data: {"error":"private"}',
                    'invalid': b'not SSE',
                    'object_finish': b'data: {"choices":[{"finish_reason":{"error":"private"}}]}',
                    'unknown_finish': b'data: {"choices":[{"finish_reason":"private"}]}',
                    'filtered': b'data: {"choices":[{"finish_reason":"content_filter"}]}',
                    'network_stop': b'data: {"choices":[{"finish_reason":"network_error"}]}',
                    'choice_error': b'data: {"choices":[{"error":"private","finish_reason":"stop"}]}',
                    'delta_error': b'data: {"choices":[{"delta":{"error":"private"},"finish_reason":"stop"}]}',
                    'duplicate_finish': (b'data: {"choices":[{"finish_reason":{"error":"private"},'
                                         b'"finish_reason":"stop"}]}'),
                    'duplicate_delta': (b'data: {"choices":[{"delta":{"error":"private"},'
                                        b'"delta":{},"finish_reason":"stop"}]}'),
                    'duplicate_choices': (b'data: {"choices":[{"error":"private"}],'
                                          b'"choices":[{"finish_reason":"stop"}]}'),
                    'invalid_constant': b'data: {"choices":[{"finish_reason":"stop","index":NaN}]}',
                    'hidden_cr': (b':x\r\rdata: {"choices":[{"finish_reason":{"error":"private"},'
                                  b'"finish_reason":null}]}\r\r\n'),
                }.get(kind,b'')
                stop = b'data: {"choices":[{"finish_reason":"stop"}]}\n'
                done = b'data: [DONE]\n'
                if kind == 'joined':
                    lines = [stop,done,b'\n']
                elif kind in ('extra_before', 'extra_after'):
                    invalid = b'data:  [DONE]\n' if kind=='extra_before' else b'data: [DONE] \n'
                    lines = [stop,b'\n',invalid,b'\n']
                elif kind == 'hidden_cr':
                    lines = [chunk,b'\n',stop,b'\n',done,b'\n']
                else:
                    lines = [chunk+b'\n',b'\n',done,b'\n']
                response.readline.side_effect=lines
                connections.append(conn)
            async def drain():
                pass
            process=SimpleNamespace(stdout=stream,stdin=SimpleNamespace(write=lambda _:None,drain=drain))
            async def immediate(fn,*args):
                return fn(*args)
            def validate(packet):
                if packet['id']=='validation':
                    raise ValueError('bad request')
                return b'{}'
            with patch('wire.http.client.HTTPSConnection',side_effect=connections), \
                 patch('wire.provider_io',immediate), patch.object(broker,'validate',validate):
                with self.assertRaises(Exception) as raised:
                    await exchange(process,{'maxRequests':80},broker)
            self.assertNotIsInstance(raised.exception, TransportFailure)
            wire=load(self.root/'wire.json')
            self.assertFalse(confirmed(wire['calls'],429,wire['faults']))
            self.assertIn('transportError',[c['status'] for c in wire['calls']])
            self.assertNotIn('pending',[c['status'] for c in wire['calls']])
            self.assertNotIn('private',(self.root/'wire.json').read_text())
            if 'validation' in order:
                self.assertIn('validationError', wire['faults'])
                self.assertEqual(len(wire['calls']),1)
            else:
                explicit = set(order).intersection({'explicit','choice_error','delta_error','filtered','network_stop'})
                status='providerError' if explicit else 'protocolError'
                self.assertIn(status,[c['status'] for c in wire['calls']])
                self.assertNotIn('complete',[c['status'] for c in wire['calls']])
        for kind in ('malformed','explicit','invalid','validation','object_finish','unknown_finish',
                     'choice_error','delta_error','duplicate_finish','duplicate_delta',
                     'duplicate_choices','invalid_constant','hidden_cr','filtered','network_stop',
                     'joined','extra_before','extra_after'):
            for order in [('rate',kind),(kind,'rate')]:
                with self.subTest(order=order):
                    asyncio.run(exercise(order))

    def test_sse_crlf_allowed_but_bare_cr_never_forwarded(self):
        async def exercise():
            broker=Broker('base','offline',None,self.root)
            lines=iter([b':keepalive\r\n',b'\r\n',b'data: {"choices":[{"finish_reason":"stop"}]}\r\n',
                        b'\r\n',b'data: [DONE]\r\n',b'\r\n',b':hidden\r'])
            sent=[]
            async def read():
                return next(lines)
            async def send(packet):
                sent.append(packet)
            record={}
            await broker.forward(read,'ok',send,record)
            self.assertEqual(record['status'],'complete')
            with self.assertRaisesRegex(ValueError,'Embedded CR'):
                await broker.forward(read,'bad',send,{})
            self.assertFalse(any('hidden' in p.get('data','') for p in sent))
        asyncio.run(exercise())

    def test_multiline_provider_json_waits_for_event_boundary(self):
        async def exercise():
            broker = Broker('base','offline',None,self.root)
            lines = iter([b'event: message\n',b'data: {"choices":\n',b':interleaved comment\n',
                          b'data:[{"finish_reason":"stop"}]}\n',b'\n',b'data:[DONE]\n',b'\n'])
            sent=[]
            async def read():
                return next(lines)
            async def send(packet):
                if packet['type']=='chunk':
                    sent.append(packet['data'])
            record={}
            await broker.forward(read,'ok',send,record)
            self.assertEqual(record['status'],'complete')
            self.assertEqual(sent,['data: {"choices":\ndata: [{"finish_reason":"stop"}]}\n\n',
                                   'data: [DONE]\n\n'])
        asyncio.run(exercise())

    def test_reader_failure_has_separate_journal_evidence(self):
        async def exercise():
            stream=asyncio.StreamReader()
            stream.feed_data(b'bad packet\n')
            async def drain():
                pass
            process=SimpleNamespace(stdout=stream,stdin=SimpleNamespace(write=lambda _:None,drain=drain))
            broker=Broker('base','offline',None,self.root)
            with self.assertRaises(ValueError):
                await exchange(process,{'maxRequests':80},broker)
            wire=load(self.root/'wire.json')
            self.assertIn('readerError',wire['faults'])
            self.assertEqual(wire['calls'],[])
        asyncio.run(exercise())

    def test_provider_exception_allowlist_and_journal(self):
        packet = dict(id='1', role='owner', session=None, body={'max_tokens':384000})
        async def send(_):
            self.fail('No solver data expected')
        for failure, code, transient in [
                (OSError(errno.EMFILE, 'no descriptors'), 'io_error', False),
                (OSError(errno.ENFILE, 'system descriptor limit'), 'io_error', False),
                (OSError(errno.EACCES, 'access'), 'io_error', False),
                (BrokenPipeError(), 'io_error', False),
                (ssl.SSLCertVerificationError(), 'tls_error', False),
                (ssl.SSLError(errno.ECONNRESET, 'invalid TLS'), 'tls_error', False),
                (socket.gaierror(socket.EAI_NONAME, 'unknown host'), 'dns_error', False),
                (http.client.BadStatusLine('invalid'), 'http_protocol', False),
                (http.client.HTTPException(), 'http_protocol', False),
                (socket.gaierror(socket.EAI_AGAIN, 'temporary'), 'temporary_dns', True),
                (OSError(errno.ECONNREFUSED, 'refused'), 'connection_refused', True),
                (OSError(errno.ECONNRESET, 'reset'), 'connection_reset', True),
                (OSError(errno.ETIMEDOUT, 'timeout'), 'timeout', True),
                (http.client.RemoteDisconnected(), 'remote_disconnect', True),
                (http.client.IncompleteRead(b''), 'incomplete_response', True)]:
            with self.subTest(failure=failure), patch('wire.http.client.HTTPSConnection') as client:
                broker=Broker('base','offline','dummy',self.root)
                client.return_value.request.side_effect=failure
                with patch.object(Broker,'validate',return_value=b'{}'), self.assertRaises(TransportFailure) as caught:
                    asyncio.run(broker.request(packet,send))
                self.assertEqual(caught.exception.transient,transient)
                call=load(self.root/'wire.json')['calls'][0]
                self.assertEqual(call['transportCode'],code)
                self.assertEqual(retryable(dict(status='infra',reason='provider',resolved=None,code=code)),transient)

    def test_standalone_export_rechecks_grade(self):
        rid = self.protocol['run_id']
        root = self.root / rid
        (root/'claims').mkdir(parents=True)
        save(root/'ledger.json', {})
        inputs = dict(protocol=sealed(self.protocol))
        data = dict(inputs=sealed(inputs), **probe_evidence(root,self.fake_probes(root)))
        save(root/'protocol.json',self.protocol)
        save(root/'inputs.json',inputs)
        save(root/'seal.json',data)
        save(root/'paid.json',dict(run_id=rid,seal=sealed(data)))
        task = tasks()[0]
        name = task['id']
        source = self.root/name/'tests'/'config.json'
        source.parent.mkdir(parents=True)
        ids = {'FAIL_TO_PASS':['x'], 'PASS_TO_PASS':[str(i) for i in range(task['passToPass'])]}
        save(source,dict(instance_id=name,base_commit=task['base_commit'],version=task['version'],
                         **{k:encode(v).decode() for k,v in ids.items()}))
        task['sha256']['tests/config.json'] = digest(source.read_bytes())
        claim=claim_info(rid,sealed(data),0,self.protocol['slots'][0],1)
        folder=record_claim(root,claim)
        save(folder/'verdict.json',dict(reward='1',exit=0))
        groups={k:dict(success=v,failure=[]) for k,v in ids.items()}
        row=dict(patch_successfully_applied=True,missing_tests=[],tests_status=groups,resolved=True)
        save(folder/'report.json',{name:row})
        finish(folder,claim,dict(status='graded',resolved=True,reason='passed',failed_tests=0,seconds=1,**metrics([])))
        original = load(folder/'outcome.json')
        with patch.dict(os.environ, S42_RESULTS=str(self.root), S42_DATASET=str(self.root)), \
             patch.object(sys,'argv',['suite42.py','report',rid]), patch('suite42.tasks',return_value=[task]), \
             patch('suite42.report') as export:
            main()
            export.assert_called_once()
            export.reset_mock()
            for case in ('grade','hide','reward','exit','expected','parser','source_mismatch'):
                with self.subTest(case=case):
                    outcome = dict(original, attempt=original['attempt'].copy(), evidence=original['evidence'].copy())
                    if case == 'grade':
                        outcome['attempt'].update(resolved=False,reason='failed',failed_tests=1)
                    if case in ('hide', 'source_mismatch'):
                        outcome['attempt'].update(status='error',resolved=None)
                    if case == 'source_mismatch':
                        source.write_bytes(source.read_bytes()+b' ')
                    save(folder/'verdict.json',dict(reward='0' if case=='reward' else '1',exit=int(case=='exit')))
                    groups['FAIL_TO_PASS']['success'] = ['unknown'] if case=='expected' else ['x']
                    row['patch_successfully_applied']=case!='parser'
                    save(folder/'report.json',{name:row})
                    # Even a matching file digest must not bypass the independent semantic checks.
                    for f in ('report.json','verdict.json'):
                        outcome['evidence'][f]=digest((folder/f).read_bytes())
                    save(folder/'outcome.json',outcome)
                    with self.assertRaises(ValueError):
                        main()
                    export.assert_not_called()

    def test_missing_claim_refuses_resume_and_export(self):
        claim=claim_info('b'*32,'seal',0,self.protocol['slots'][0],1)
        folder=record_claim(self.root,claim)
        folder.rename(self.root/'hidden')
        for recover in (False,True):
            with self.assertRaisesRegex(ValueError,'Missing or unrecorded claim'):
                history(self.root,self.protocol,'seal',self.root,recover=recover)
        with self.assertRaisesRegex(ValueError,'Existing claim'):
            record_claim(self.root,claim)

    def fake_probes(self, root):
        probe_id = 'c'*32
        folder = root/'probes'/probe_id
        proofs = {}
        for arm in ARMS:
            (folder/arm).mkdir(parents=True)
            proofs[arm] = dict(profile={}, opening={}, requests=1)
            save(folder/arm/'wire.json',dict(profile={},opening={},calls=[{'status':'complete'}]))
        save(folder/'proofs.json',proofs)
        return probe_id

    def test_seal_rechecks_original_probe_files(self):
        cfg = SimpleNamespace(pins=lambda:{})
        pid = self.fake_probes(self.root)
        with patch('suite42.probes',return_value=pid), patch('suite42.controls',return_value=[]), patch('builtins.print'):
            qualify(cfg,self.root,self.protocol,prepare=True)
            folder = self.root/'probes'/pid
            for f in [folder/'proofs.json',folder/'pocket'/'wire.json']:
                with self.subTest(f=f):
                    raw=f.read_bytes()
                    f.write_bytes(raw+b' ')
                    with self.assertRaisesRegex(ValueError,'Bad preflight seal'):
                        qualify(cfg,self.root,self.protocol)
                    f.write_bytes(raw)
            (folder/'base'/'wire.json').rename(folder/'missing')
            with self.assertRaises(FileNotFoundError):
                qualify(cfg,self.root,self.protocol)

    def test_schema_hash_drift_rejected_without_name_drift(self):
        for arm in ('pocket','roam'):
            tools=[{'function':{'name':name,'description':'original'}} for name in CORE]
            expected=dict(opening=dict(tools=CORE,schema=digest(encode(tools))))
            tools[1]['function']['description']='changed'
            packet=dict(role='owner',url=URL,session=None,body=dict(model=MODEL,stream=True,
                        max_tokens=384000,tools=tools,reasoning_effort='high',thinking={'type':'enabled'},
                        messages=[{'role':'system','content':'You are Pi, a coding agent in Pi Pocket'},
                                  {'role':'user','content':'offline'}]))
            broker=Broker(arm,'offline',None,self.root,expected)
            broker.profile={}
            with self.assertRaisesRegex(ValueError,'Opening schema drift'):
                broker.validate(packet)

    def test_license_scope_and_provider(self):
        self.assertEqual(self.protocol['model'],'opencode-go/deepseek-v4.1-flash')
        license_text = Path('LICENSE').read_text(encoding='utf-8')
        notices = Path('NOTICES.md').read_text(encoding='utf-8')
        self.assertTrue(license_text.startswith('MIT License\n\nCopyright (c) 2026 Tanner Middleton\n'))
        self.assertIn('Permission is hereby granted, free of charge', license_text)
        self.assertIn('pocket-swe-eval', notices)
        self.assertIn('### Pi Pocket notice\n\n```text\n' + license_text + '```', notices)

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
