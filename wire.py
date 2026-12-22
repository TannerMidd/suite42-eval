"""Only chat bodies cross the solver boundary. The host owns the destination and every header."""
import asyncio
import errno
import http.client
import json
import re
import socket
import ssl
import uuid

from protocol import LIMITS, MODEL, RATES, digest, encode, require, save

class Budget(Exception):
    pass

class Captured(Exception):
    pass

class ProtocolError(Exception):
    pass

class ProviderStreamError(ProtocolError):
    pass

HOST = 'opencode.ai'
PATH = '/inference/go/openai/v1/chat/completions'
URL = 'https://' + HOST + PATH
ROLES = ('owner', 'title', 'team', 'subagent', 'auxiliary', 'unknown')


class TransportFailure(Exception):
    def __init__(self, code):
        super().__init__('Provider transport failure')
        self.code = code
        self.transient = (code in ('timeout', 'connection_reset', 'connection_refused', 'temporary_dns',
                                   'remote_disconnect', 'incomplete_response') or
                          type(code) is int and (code in (408, 429) or 500 <= code <= 599))


def provider_code(exc):
    # TLS failures can carry numbers in the same range as socket errnos. Never retry them.
    if isinstance(exc, ssl.SSLError):
        return 'tls_error'
    if isinstance(exc, socket.gaierror):
        return 'temporary_dns' if exc.errno == socket.EAI_AGAIN else 'dns_error'
    if isinstance(exc, http.client.RemoteDisconnected):
        return 'remote_disconnect'
    if isinstance(exc, http.client.IncompleteRead):
        return 'incomplete_response'
    if isinstance(exc, http.client.HTTPException):
        return 'http_protocol'
    if exc.errno is not None:
        return {errno.ECONNRESET: 'connection_reset', errno.ECONNREFUSED: 'connection_refused',
                errno.ETIMEDOUT: 'timeout'}.get(exc.errno, 'io_error')
    return {TimeoutError: 'timeout', ConnectionResetError: 'connection_reset',
            ConnectionRefusedError: 'connection_refused'}.get(type(exc), 'io_error')


async def provider_io(fn, *args):
    # Only an operation on the provider connection can authorize a paid retry.
    try:
        return await asyncio.to_thread(fn, *args)
    except (OSError, http.client.HTTPException) as exc:
        raise TransportFailure(provider_code(exc)) from None


class SolverPipeError(Exception):
    pass


def count_tokens(usage):
    details = usage.get('prompt_tokens_details') or {}
    cached = details.get('cached_tokens', usage.get('prompt_cache_hit_tokens', usage.get('cached_tokens', 0))) or 0
    writes = details.get('cache_write_tokens') or 0
    require(type(usage['prompt_tokens']) is int, 'Invalid prompt usage')
    result = dict(input=usage['prompt_tokens'] - cached - writes, cache_read=cached, cache_write=writes,
                  output=usage['completion_tokens'])
    require(all(type(v) is int and v >= 0 for v in result.values()), 'Invalid usage')
    return result


def synthetic(index, body):
    # Deterministic SSE through the real OpenAI-completions serializer and parser.
    actions = [('write', {'path': 'probe.txt', 'content': 'alpha\n'}),
               ('read', {'path': 'probe.txt'}),
               ('edit', {'path': 'probe.txt', 'edits': [{'oldText': 'alpha', 'newText': 'omega'}]}),
               ('bash', {'command': 'printf "probe:"; head -1 probe.txt'})]
    if 0 < index <= 4 and body['messages'][-1]['role'] != 'tool':
        raise ProtocolError('Missing tool result')
    if index in (2, 4) and ('alpha' if index == 2 else 'probe:omega') not in str(body['messages'][-1]):
        raise ProtocolError('Synthetic file tool did not round-trip')
    if index < len(actions):
        name, args = actions[index]
        delta = {'tool_calls': [{'index': 0, 'id': f'call_{index}', 'type': 'function',
                                 'function': {'name': name, 'arguments': json.dumps(args)}}]}
        reason = 'tool_calls'
    else:
        delta, reason = {'content': 'Finished.'}, 'stop'
    base = {'object': 'chat.completion.chunk', 'id': f'test-{index}', 'model': body['model'], 'created': 1720000000}
    for d, finish in [({'role': 'assistant'}, None), (delta, None), ({}, reason)]:
        yield 'data: ' + encode({**base, 'choices': [{'index': 0, 'delta': d, 'finish_reason': finish}]}).decode() + '\n\n'
    usage = {'prompt_tokens': 100, 'completion_tokens': 12, 'prompt_cache_hit_tokens': 20, 'total_tokens': 112}
    yield 'data: ' + encode({**base, 'choices': [], 'usage': usage}).decode() + '\n\n'
    yield 'data: [DONE]\n\n'


CORE = ['read', 'bash', 'edit', 'write']
PI_SCHEMA = '2cf564c1a1db440e7e2f96fc8979cfce312ad24528b169231aa42d1400b80d64'


def event_object(pairs):
    # JSON's usual last-key-wins behavior could hide an error in any nested object.
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'Duplicate provider event field')
    return obj


def invalid_number(_):
    raise ProtocolError('Non-JSON provider numeric constant')


def known_finish(reason):
    # Match pi-ai 1.10.0 mapStopReason: filtered and provider network stops are model errors.
    return isinstance(reason, str) and reason in ('stop', 'end', 'length', 'tool_calls', 'function_call')


def confirmed(calls, code, faults=()):
    failures = [c.get('transportCode') for c in calls if c.get('status') == 'transportError']
    return (not faults and code in failures and
            all(c.get('status') == 'transportError' or
                (c.get('status') == 'complete' and known_finish(c.get('finish'))) for c in calls) and
            all(TransportFailure(value).transient for value in failures))


def metrics(calls):
    values = {k: sum(c.get('tokens', {}).get(k, 0) for c in calls) for k in RATES}
    cost = sum(RATES[k] * v for k, v in values.items()) / 1e6
    return dict(requests=len(calls), missing_usage=sum('tokens' not in c for c in calls), cost=cost, **values)


class Broker:
    def __init__(self, arm, prompt, key, work, expected=None, capture=False):
        self.arm, self.issue, self.key = arm, prompt, key
        self.calls, self.sessions, self.work = [], {}, work
        self.expected, self.profile, self.opening = expected, None, None
        self.capture, self.stock_system = capture, None
        self.seconds = 0
        self.on_stats = None
        self.faults = []

    def fault(self, kind):
        # Faults before a provider request must veto retries without counting an unsent request.
        if kind not in self.faults:
            self.faults.append(kind)
            self.journal()

    def journal(self):
        save(self.work / 'wire.json', dict(calls=self.calls, profile=self.profile, opening=self.opening,
                                          faults=self.faults))
        if self.on_stats:
            self.on_stats(self.calls)

    def profile_packet(self, packet):
        require(self.arm != 'base' and self.profile is None, 'Unexpected profile packet')
        profile = {k: packet[k] for k in ('enabled','disabled')}
        require(all(re.fullmatch(r'[a-z0-9-]+\.ts', n) for v in profile.values() for n in v), 'Invalid extension names')
        if self.arm == 'pocket-bare':
            require(profile['enabled'] == ['prompt.ts'] and 'tool-search.ts' in profile['disabled'],
                    'Unexpected bare extensions')
        else:
            require('prompt.ts' in profile['enabled'], 'Missing prompt module')
        if self.expected:
            require(self.expected['profile'] == profile, 'Extension profile drift')
        self.profile = profile
        self.journal()

    def validate(self, packet):
        body, role = packet['body'], packet['role']
        require(packet['url'] == URL and role in ROLES, 'Unexpected endpoint or role')
        require(packet['session'] is None or re.fullmatch('[0-9a-f]{64}', packet['session']), 'Session ID')
        require(body['model'] == MODEL and body.get('stream') is True and body.get('n', 1) == 1 and
                'max_completion_tokens' not in body, 'Unexpected model or format')
        cap = body.get('max_tokens')
        require(type(cap) is int and 0 < cap <= LIMITS['output'], 'Wrong output ceiling')
        tools = body.get('tools', [])
        names = [t['function']['name'] for t in tools]
        schema = digest(encode(tools))
        if self.arm == 'base':
            require(role == 'owner' and names == CORE and schema == PI_SCHEMA, 'Unexpected Base Pi tools')
        else:
            require(self.profile is not None, 'Missing profile proof')
        if role == 'title':
            require(cap <= 1024 and not names, 'Unexpected title request')
        if self.arm == 'pocket-bare' and role != 'title':
            require(role == 'owner' and sorted(names) == sorted(CORE), 'Unexpected bare tools or helpers')
            systems = [m for m in body['messages'] if m['role'] in ('system', 'developer')]
            require(len(systems) == 1 and self.stock_system, 'Unexpected bare system message count')
            before = digest(encode([systems[0]['content']]))
            systems[0]['content'] = self.stock_system
        if role == 'owner':
            require(cap == LIMITS['output'] and body.get('reasoning_effort') == 'high' and
                    body.get('thinking', {}).get('type') == 'enabled', 'Unexpected owner reasoning or ceiling')
            if self.opening is None:
                users = [m['content'] for m in body['messages'] if m['role'] == 'user']
                require(users in ([self.issue.strip()], [[dict(type='text', text=self.issue.strip())]]), 'Prompt drift')
                system = [m['content'] for m in body['messages'] if m['role'] in ('system', 'developer')]
                text = str(system)
                stock = 'You are a coding assistant running inside pi' in text
                pocket = 'You are Pi, a coding agent in Pi Pocket' in text
                if self.arm == 'base':
                    require(stock and not pocket, 'Base prompt mismatch')
                elif self.arm == 'pocket-bare':
                    require(stock and not pocket and '<deferred_tools>' not in text, 'Bare prompt mismatch')
                else:
                    require(pocket and set(CORE) <= set(names), 'Missing Pocket defaults')
                self.opening = dict(tools=names, schema=schema, system_sha256=digest(encode(system)),
                                    system_bytes=sum(len(encode(m)) for m in system), stock=stock, pocket=pocket)
                self.opening['by_tool'] = {n: digest(encode(t)) for n,t in zip(names, tools)}
                if self.capture:
                    require(self.arm == 'base' and self.key is None and len(system) == 1, 'Invalid capture')
                    self.stock_system = system[0]
                    raise Captured()
                if self.arm == 'pocket-bare':
                    self.opening['before_adaptation'] = before
                if self.expected:
                    require(names == self.expected['opening']['tools'], 'Opening tool drift')
                    require(schema == self.expected['opening']['schema'], 'Opening schema drift')
        return encode(body)

    async def request(self, packet, send):
        try:
            require(len(self.calls) < LIMITS['requests'], 'Request budget')
            payload = self.validate(packet)
            body = packet['body']
            role = packet['role']
        except Captured:
            raise
        except Exception:
            self.fault('validationError')
            raise
        index = sum(c['role'] == role for c in self.calls)
        record = dict(role=role, model=MODEL, max_tokens=body['max_tokens'], thinking=body.get('reasoning_effort'),
                      sha256=digest(payload), status='pending')
        self.calls.append(record)
        self.journal()
        connection = None
        try:
            if self.key is None:
                stream = (line for event in synthetic(index if role == 'owner' else 5, body)
                          for line in event.encode().splitlines(keepends=True))
                async def read():
                    return next(stream, b'')
            else:
                connection = http.client.HTTPSConnection(HOST, timeout=LIMITS['broker'])
                headers = {'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json',
                           'Accept': 'text/event-stream'}
                if packet['session']:
                    headers['x-opencode-session'] = self.sessions.setdefault(packet['session'], str(uuid.uuid4()))
                await provider_io(connection.request, 'POST', PATH, payload, headers)
                response = await provider_io(connection.getresponse)
                if response.status != 200:
                    raise TransportFailure(response.status)
                async def read():
                    line = await provider_io(response.readline, 4 * 1024 * 1024)
                    if not line:
                        raise TransportFailure('incomplete_response')
                    return line
            await self.forward(read, packet['id'], send, record)
        except TransportFailure as exc:
            record.update(status='transportError', transportCode=exc.code)
            raise
        except OSError as exc:
            record['status'] = 'localError'
            raise SolverPipeError() from exc
        except ProviderStreamError:
            record['status'] = 'providerError'
            raise
        except Exception:
            record['status'] = 'protocolError'
            raise
        except asyncio.CancelledError:
            record['status'] = 'aborted'
            if connection and connection.sock:
                try:
                    connection.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            raise
        finally:
            if connection:
                connection.close()
            self.journal()

    async def event(self, read):
        # Match the SDK: only an empty physical line dispatches an event. Join data fields with LF.
        fields = []
        event = ''
        size = 0
        while True:
            try:
                line = await read()
            except TransportFailure:
                if fields or event:
                    raise ProtocolError('Unterminated provider event') from None
                raise
            size += len(line)
            require(line and size < 4 * 1024 * 1024, 'Missing or oversized event')
            require(b'\r' not in line.removesuffix(b'\r\n'), 'Embedded CR in provider stream')
            require(line.endswith(b'\n') and b'\n' not in line[:-1], 'Invalid SSE line framing')
            text = line[:-1].removesuffix(b'\r').decode()
            require(not self.key or self.key not in text, 'Rejected unsafe response')
            if text == '':
                if not fields and not event:
                    size = 0
                    continue
                require(fields and event in ('', 'message'), 'Unsupported provider event')
                return '\n'.join(fields), ''.join('data: ' + field + '\n' for field in fields) + '\n'
            if text.startswith(':'):
                continue
            field, _, value = text.partition(':')
            value = value.removeprefix(' ')
            require(field in ('data', 'event', 'id', 'retry'), 'Malformed provider event')
            if field == 'event':
                if value == 'error':
                    raise ProviderStreamError()
                event = value
            elif field == 'data':
                fields.append(value)

    async def forward(self, read, key, send, record):
        await send(dict(type='response', id=key, status=200))
        names = {}
        finish = None
        while True:
            raw, text = await self.event(read)
            if raw == '[DONE]':
                require(known_finish(finish), 'No recognized finish marker')
                await send(dict(type='chunk', id=key, data=text))
                break
            else:
                chunk = json.loads(raw, object_pairs_hook=event_object, parse_constant=invalid_number)
                require(isinstance(chunk, dict), 'Invalid provider event')
                if 'error' in chunk:
                    raise ProviderStreamError()
                choices = chunk.get('choices', [])
                usage = chunk.get('usage')
                require(isinstance(choices, list) and len(choices) <= 1 and
                        ('choices' in chunk or isinstance(usage, dict)), 'Invalid provider choices')
                for choice in choices:
                    require(isinstance(choice, dict), 'Invalid provider choice')
                    reason = choice.get('finish_reason')
                    delta = choice.get('delta', {})
                    if ('error' in choice or reason in ('error', 'content_filter', 'network_error') or
                            (isinstance(delta, dict) and 'error' in delta)):
                        raise ProviderStreamError()
                    require(isinstance(delta, dict), 'Invalid provider delta')
                    if reason is not None:
                        require(known_finish(reason) and finish is None, 'Invalid finish reason')
                        finish = reason
                    usage = choice.get('usage') or usage
                    for call in delta.get('tool_calls') or []:
                        name = (call.get('function') or {}).get('name')
                        if name and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', name):
                            names[call['index']] = name
                if isinstance(usage, dict) and 'completion_tokens' in usage:
                    try:
                        record['tokens'] = count_tokens(usage)
                    except (ValueError, KeyError, AttributeError, TypeError):
                        record.pop('tokens', None)
            await send(dict(type='chunk', id=key, data=text))
        record.update(status='complete', finish=finish, tools=list(names.values()))
        await send(dict(type='end', id=key))

    def complete(self, done):
        require(self.opening and any(c['role'] == 'owner' and c['status'] == 'complete' for c in self.calls),
                'No complete owner request')
        require(done.get('api', 'base') == self.arm, 'Wrong API')
        return dict(profile=self.profile, opening=self.opening, delegation=done.get('delegation'))
