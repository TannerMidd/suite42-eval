import { createHash, randomUUID } from 'node:crypto';

const endpoint = 'https://opencode.ai/inference/go/openai/v1/chat/completions';
const active = new Map();
process.on('message', packet => active.get(packet.id)?.(packet));
process.channel.unref();

async function broker(input, init) {
    const request = new Request(input, init);
    if (request.method !== 'POST' || request.url !== endpoint) throw new Error('Offline solver');
    const body = await request.json();
    if (body.model !== 'deepseek-v4.1-flash' || body.stream !== true) throw new Error('Unexpected model transport');
    const source = request.headers.get('x-opencode-session');
    const session = source ? createHash('sha256').update(source).digest('hex') : null;
    const id = randomUUID();
    request.signal.throwIfAborted();
    return new Promise((resolve, reject) => {
        let controller, terminal;
        const finish = () => {
            if (!active.delete(id)) return false;
            request.signal.removeEventListener('abort', abort);
            if (!active.size) process.channel.unref();
            return true;
        };
        const abort = () => {
            if (!finish()) return;
            const reason = request.signal.reason ?? new Error('Stream cancelled');
            process.send({ type: 'abort', id });
            controller.error(reason);
            reject(reason);
        };
        const stream = new ReadableStream({ start(c) { controller = c; }, cancel: abort });
        active.set(id, packet => {
            if (packet.type === 'response') {
                const type = packet.status === 200 ? 'text/event-stream' : 'application/json';
                resolve(new Response(stream, { status: packet.status, headers: { 'content-type': type } }));
            } else if (packet.type === 'chunk') {
                // The SDK cancels its reader on [DONE]. Wait for the host to settle usage before releasing that line.
                if (/^data:\s*\[DONE\]\s*$/.test(packet.data)) terminal = Buffer.from(packet.data);
                else controller.enqueue(Buffer.from(packet.data));
            } else if (packet.type === 'end') {
                if (!finish()) return;
                if (terminal) controller.enqueue(terminal);
                controller.close();
            } else abort();
        });
        process.channel.ref();
        request.signal.addEventListener('abort', abort, { once: true });
        process.send({ type: 'request', id, session, role: 'owner', url: endpoint, body });
    });
}

// The bundled CLI installs undici's globals more than once. Keep the offline transport through those installs.
Object.defineProperty(globalThis, 'fetch', { get: () => broker, set() {}, configurable: true });
