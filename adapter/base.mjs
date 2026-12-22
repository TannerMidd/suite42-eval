import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { existsSync, readFileSync } from 'node:fs';

const input = createInterface({ input: process.stdin, terminal: false })[Symbol.asyncIterator]();
const send = packet => process.stdout.write(JSON.stringify(packet) + '\n');
const app = '/opt/pp/node_modules/@earendil-works/pi-coding-agent';
const model = 'deepseek-v4.1-flash';
const provider = 'opencode-go';
let child;
try {
    const config = JSON.parse((await input.next()).value);
    const pkg = JSON.parse(readFileSync(`${app}/package.json`, 'utf8'));
    if (config.type !== 'start' || config.arm !== 'base' || config.provider !== provider ||
        config.model !== model || config.thinking !== 'high' || typeof config.prompt !== 'string' ||
        !config.prompt.trim() || pkg.version !== '1.10.0' || pkg.bin.pi !== 'dist/bundle/cli.js' ||
        process.cwd() !== '/testbed' || process.env.HOME !== '/tmp/profile' ||
        existsSync('/tmp/profile/.pi') || process.env.PI_CODING_AGENT_DIR || process.env.OPENCODE_API_KEY) {
        throw new Error('Invalid native Pi configuration');
    }
    child = spawn(process.execPath, ['--import=/opt/pp/adapter/transport.mjs', `${app}/${pkg.bin.pi}`,
        '--mode', 'json', '--model', `${provider}/${model}`, '--thinking', 'high'], {
        stdio: ['pipe', 'pipe', 'ignore', 'ipc'], env: { ...process.env, OPENCODE_API_KEY: 'offline-transport' },
    });
    const closed = once(child, 'close');
    child.stdin.on('error', () => child.kill());
    child.stdin.end(config.prompt);
    const pending = new Set();
    let requests = 0;
    child.on('message', packet => {
        if (packet.type === 'request') {
            pending.add(packet.id);
            requests++;
        } else if (packet.type !== 'abort' || !pending.delete(packet.id)) return;
        send(packet);
    });
    void (async () => {
        for await (const line of input) {
            const packet = JSON.parse(line);
            if (!pending.has(packet.id)) continue;
            if (packet.type === 'end') pending.delete(packet.id);
            child.send(packet);
        }
        if (child.connected) child.kill();
    })().catch(() => child.kill());
    const nativeUsage = { input: 0, output: 0, reasoning: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0, usd: 0 };
    let final = false;
    for await (const line of createInterface({ input: child.stdout, terminal: false })) {
        const event = JSON.parse(line);
        if (event.type !== 'message_end' || event.message.role !== 'assistant') continue;
        const { usage, stopReason, model: actualModel, provider: actualProvider } = event.message;
        if (actualModel !== model || actualProvider !== provider) throw new Error('Model drift');
        for (const key of Object.keys(nativeUsage)) {
            const value = key === 'usd' ? usage?.cost?.total : usage?.[key];
            if (Number.isFinite(value)) nativeUsage[key] += value;
        }
        final = stopReason === 'stop';
    }
    const [code] = await closed;
    if (code !== 0 || !requests || pending.size || !final) throw new Error('Unfinished CLI turn');
    const none = { started: 0, completed: 0, failed: 0 };
    send({ type: 'done', delegation: { team: none, subagent: none }, nativeUsage });
} catch {
    child?.kill();
    send({ type: 'error', name: 'OwnerNotComplete' });
    process.exitCode = 1;
} finally {
    process.stdin.destroy();
}
