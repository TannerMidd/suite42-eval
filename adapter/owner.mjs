import { connect } from 'node:net';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { createRequire } from 'node:module';
import { randomUUID, createHash } from 'node:crypto';

const wire = connect('/tmp/profile/tmp/model.sock');
const send = packet => wire.write(JSON.stringify(packet) + '\n');
const lines = createInterface({ input: wire, terminal: false });
const config = await new Promise(resolve => lines.once('line', line => resolve(JSON.parse(line))));
const pending = new Map();
let stage = 'startup';
let ownerRequests = 0;
let lastActivity = Date.now();
const fail = name => send({ type: 'error', name });

function roleOf(body) {
    const system = body.messages.filter(m => ['system', 'developer'].includes(m.role))
        .map(m => typeof m.content === 'string' ? m.content : m.content.map(c => c.text).join('\n')).join('\n');
    if (system.includes('You are the subagent "')) return 'subagent';
    const user = body.messages.find(m => m.role === 'user')?.content;
    const text = typeof user === 'string' ? user : user?.[0]?.text;
    if (!system && !body.tools && text?.startsWith('You name chat sessions.')) return 'title';
    if (text?.startsWith('[via linked session ')) return 'team';
    if (text?.trim().replaceAll('\r\n', '\n') === config.prompt.trim().replaceAll('\r\n', '\n')) return 'owner';
    return 'unknown';
}

// Pocket calls undici.install() during normal startup. Intercept chat only, not local app HTTP.
const undici = createRequire(import.meta.url)('undici');
const original = undici.fetch;
undici.fetch = async function (input, init) {
    const url = new URL(input.url ?? input);
    if (url.href !== 'https://opencode.ai/inference/go/openai/v1/chat/completions') return original(input, init);
    const request = new undici.Request(input, init);
    const body = await request.json();
    const role = roleOf(body);
    const id = randomUUID();
    const source = request.headers.get('x-opencode-session');
    const session = source ? createHash('sha256').update(source).digest('hex') : null;
    request.signal.throwIfAborted();
    if (role === 'owner') ownerRequests++;
    lastActivity = Date.now();
    return new Promise((resolve, reject) => {
        const abort = () => {
            if (!pending.delete(id)) return;
            send({ type: 'abort', id });
            controller.error(request.signal.reason);
            reject(request.signal.reason);
        };
        let controller;
        const stream = new ReadableStream({ start(c) { controller = c; }, cancel: abort });
        pending.set(id, packet => {
            if (packet.type === 'response') {
                const type = body.stream && packet.status === 200 ? 'text/event-stream' : 'application/json';
                resolve(new undici.Response(stream, { status: packet.status, headers: { 'content-type': type } }));
            } else if (packet.type === 'chunk') controller.enqueue(Buffer.from(packet.data));
            else if (packet.type === 'end') {
                pending.delete(id);
                request.signal.removeEventListener('abort', abort);
                controller.close();
            } else abort();
        });
        request.signal.addEventListener('abort', abort, { once: true });
        send({ type: 'request', id, session, role, url: url.href, body });
    });
};
lines.on('line', line => {
    lastActivity = Date.now();
    const packet = JSON.parse(line);
    pending.get(packet.id)?.(packet);
});

function counts(sessions) {
    const team = { started: 0, completed: 0, failed: 0 };
    const subagent = { started: 0, completed: 0, failed: 0 };
    for (const row of sessions) {
        if (row.linkedFrom || row.linkedOrigin) {
            team.started++;
            if (row.failed || row.stopped) team.failed++;
            else if (row.endedAt && !row.busy) team.completed++;
        }
        const s = row.subagents ?? {};
        subagent.completed += s.done ?? 0;
        subagent.failed += (s.failed ?? 0) + (s.stopped ?? 0);
        subagent.started += (s.waiting ?? 0) + (s.working ?? 0);
    }
    subagent.started += subagent.completed + subagent.failed;
    return { team, subagent };
}

async function drive(ready) {
    const origin = 'http://127.0.0.1:8787';
    const login = await fetch(origin + ready.loginPath, { redirect: 'manual' });
    const cookie = login.headers.getSetCookie().map(value => value.split(';')[0]).join('; ');
    if (!cookie) throw new Error();
    async function api(path, body, method = body ? 'POST' : 'GET') {
        const response = await fetch(origin + '/api/' + path, {
            method, redirect: 'error',
            headers: { cookie, 'X-Pocket': '1', 'content-type': 'application/json', origin },
            body: JSON.stringify(body), signal: AbortSignal.timeout(30000),
        });
        if (!response.ok) { stage += `_${response.status}`; throw new Error(); }
        return response.json();
    }
    send({ type: 'ready' });
    stage = 'profile';
    const { modules } = await api('extensions');
    if (!modules.length || modules.some(m => m.error || typeof m.enabled !== 'boolean')) throw new Error();
    const enabled = modules.filter(m => m.enabled).map(m => m.file).sort();
    const disabled = modules.filter(m => !m.enabled).map(m => m.file).sort();
    if (config.arm === 'pocket-bare' ? enabled.join() !== 'prompt.ts' : !enabled.includes('prompt.ts')) throw new Error();
    send({ type: 'profile', enabled, disabled });
    stage = 'create';
    const cwd = process.cwd();
    if (cwd !== '/testbed') throw new Error();
    const message = { text: config.prompt, mode: 'followUp', requestId: randomUUID() };
    const model = { provider: config.provider, modelId: config.model };
    let id;
    if (config.arm === 'roam') {
        const prefix = 'roam/v1/';
        const machines = await api(prefix + 'machines');
        const device = machines.items.find(m => m.kind === 'this_device');
        const location = { machineId: device.id, folder: cwd, scratch: false };
        const { session, conversation } = await api(prefix + 'sessions', { location });
        id = conversation.pocketId;
        const local = target => target.machineId === device.id && target.folder === cwd && !target.scratch;
        if (!/^\d+$/.test(id) || session.pocketIds.session !== id || !local(session.location)) throw new Error();
        const path = `${prefix}sessions/${session.id}`;
        stage = 'configure';
        const configured = await api(path + '/config', { model: { ...model, thinkingLevel: config.thinking } }, 'PATCH');
        if (configured.session.pocketIds.session !== id || !local(configured.session.location)) throw new Error();
        stage = 'submit';
        const sent = await api(path + '/messages', { ...message, conversationId: conversation.id });
        if (!local(sent.target) || sent.conversationId !== conversation.id || sent.pocket.conversationId !== id) throw new Error();
    } else {
        ({ id } = await api('sessions', { cwd }));
        stage = 'configure';
        await api(`c/${id}/configure`, { model, thinkingLevel: config.thinking });
        stage = 'submit';
        await api(`c/${id}/submit`, { ...message, attachments: [] });
    }
    stage = 'settle';
    let idle = 0;
    for (;;) {
        await delay(350);
        const sessions = await api('sessions');
        const running = await api('running');
        if (sessions.some(s => s.waiting || s.approval || s.subagents?.waiting) || running.some(r => r.approvals)) {
            return fail('ApprovalRequired');
        }
        const owner = sessions.find(s => String(s.id) === String(id));
        const active = sessions.some(s => s.busy || s.queued || s.background || s.subagents?.working);
        const inProgress = running.some(r => r.busy || r.tasks.some(t =>
            t.kind.startsWith('pi.') || ['pocket.background', 'pocket.subagent-reporter', 'pocket.subagent-courier'].includes(t.kind)));
        if (active || pending.size || inProgress || Date.now() - lastActivity < 1000) { idle = 0; continue; }
        if (++idle < 4) continue;
        if (!owner || owner.failed || owner.stopped || !owner.endedAt || !ownerRequests) return fail('OwnerNotComplete');
        send({ type: 'done', api: config.arm, delegation: counts(sessions) });
        return;
    }
}

// The launcher's native ready event contains the fresh profile's local owner link.
const forward = process.send.bind(process);
process.send = (message, ...args) => {
    const result = forward(message, ...args);
    if (message?.type === 'ready') drive(message).catch(() => fail(stage));
    return result;
};
