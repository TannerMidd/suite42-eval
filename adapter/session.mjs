// The launcher owns the server. Only its private model channel reaches host stdio.
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { createInterface } from 'node:readline';
import { once } from 'node:events';

const input = createInterface({ input: process.stdin, terminal: false })[Symbol.asyncIterator]();
const first = await input.next();
const config = JSON.parse(first.value);
if (config.type !== 'start' || !['pocket', 'roam', 'pocket-bare'].includes(config.arm) || config.provider !== 'opencode-go') {
    throw new Error('Invalid startup options');
}
if (config.arm === 'pocket-bare') {
    const { readdirSync } = await import('node:fs');
    const { ConfigStore } = await import('/opt/pp/app/src/server/config.ts');
    const profile = new ConfigStore('/tmp/profile/.pi-pocket');
    for (const file of readdirSync('/opt/pp/app/src/server/extensions')) {
        if (file.endsWith('.ts')) profile.setExtensionEnabled(file, false);
    }
}
const socket = '/tmp/profile/tmp/model.sock';
const server = createServer();
server.listen(socket);
await once(server, 'listening');
const launcher = spawn(process.execPath, ['/opt/pp/app/bin/pi-pocket.js', '--desktop'], {
    stdio: ['pipe', 'ignore', 'ignore'],
    env: { ...process.env, NODE_OPTIONS: '--import=/opt/pp/adapter/driver.mjs', OPENCODE_API_KEY: 'offline-transport' },
});
let finished = false;
function finish(packet) {
    if (finished) return;
    finished = true;
    launcher.stdin.end();
    const limit = setTimeout(() => process.exit(1), 15000);
    const exit = () => {
        clearTimeout(limit);
        process.stdout.write(JSON.stringify(packet) + '\n', () => process.exit(packet.type === 'done' ? 0 : 1));
    };
    if (launcher.exitCode !== null || launcher.signalCode !== null) exit();
    else launcher.once('exit', exit);
}
const fail = () => finish({ type: 'error', name: 'LauncherFailed' });
launcher.once('exit', fail);
launcher.stdin.on('error', fail);
const startup = setTimeout(fail, 60000);
server.once('connection', async channel => {
    server.close();
    channel.on('error', fail);
    channel.on('close', fail);
    channel.write(first.value + '\n');
    createInterface({ input: channel, terminal: false }).on('line', line => {
        const packet = JSON.parse(line);
        if (packet.type === 'ready') clearTimeout(startup);
        else if (['request', 'abort', 'profile'].includes(packet.type)) process.stdout.write(line + '\n');
        else if (['done', 'error'].includes(packet.type)) finish(packet);
        else fail();
    });
    for await (const line of input) {
        if (finished) return;
        if (!channel.write(line + '\n')) await once(channel, 'drain');
    }
    fail();
});
