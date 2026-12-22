// Loaded by the release launcher and server. Do not preload into tools or background jobs.
if (process.argv[1] === '/opt/pp/app/src/server/main.ts') {
    delete process.env.NODE_OPTIONS;
    await import('./owner.mjs');
}
