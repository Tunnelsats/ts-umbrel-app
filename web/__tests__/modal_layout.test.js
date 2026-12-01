/**
 * @jest-environment node
 */
const http = require('http');
const fs = require('fs');
const path = require('path');
const net = require('net');
const os = require('os');
const { spawn } = require('child_process');

const WEB_DIR = path.join(__dirname, '..');
const CHROME_CANDIDATES = [
    process.env.CHROME_BIN,
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
].filter(Boolean);

const CHROME_BIN = CHROME_CANDIDATES.find((bin) => fs.existsSync(bin)) || null;

const MIME_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.ico': 'image/x-icon',
};

function getFreePort() {
    return new Promise((resolve, reject) => {
        const srv = net.createServer();
        srv.unref();
        srv.on('error', reject);
        srv.listen(0, '127.0.0.1', () => {
            const { port } = srv.address();
            srv.close(() => resolve(port));
        });
    });
}

function startStaticServer() {
    return new Promise((resolve, reject) => {
        const server = http.createServer((req, res) => {
            const urlPath = (req.url || '/').split('?')[0];
            if (urlPath.startsWith('/api/')) {
                res.writeHead(200, { 'Content-Type': 'application/json' });
                res.end(JSON.stringify({ ok: true, rules_synced: false, secure_mode: true }));
                return;
            }
            const rel = urlPath === '/' ? 'index.html' : urlPath.replace(/^\/+/, '');
            const full = path.resolve(WEB_DIR, rel);
            if (!full.startsWith(WEB_DIR) || !fs.existsSync(full) || !fs.statSync(full).isFile()) {
                res.writeHead(404);
                res.end('Not found');
                return;
            }
            res.writeHead(200, { 'Content-Type': MIME_TYPES[path.extname(full)] || 'application/octet-stream' });
            fs.createReadStream(full).pipe(res);
        });
        server.on('error', reject);
        server.listen(0, '127.0.0.1', () => {
            resolve({ server, port: server.address().port });
        });
    });
}

async function waitForDebuggerWs(cdpPort) {
    for (let attempt = 0; attempt < 50; attempt += 1) {
        try {
            const res = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
            const targets = await res.json();
            const page = targets.find((t) => t.type === 'page' && t.webSocketDebuggerUrl);
            if (page) return page.webSocketDebuggerUrl;
        } catch {
            // Chrome still starting up
        }
        await new Promise((r) => setTimeout(r, 150));
    }
    throw new Error('Timed out waiting for headless Chrome CDP endpoint');
}

describe('Rendered Modal Viewport & Scroll Layout (#209)', () => {
    test('compiled tailwind.css includes modal layout and scroll utilities', () => {
        const tailwindPath = path.join(WEB_DIR, 'dist', 'tailwind.css');
        if (!fs.existsSync(tailwindPath)) {
            return;
        }
        const css = fs.readFileSync(tailwindPath, 'utf8');
        expect(css).toContain('overflow-y-auto');
        expect(css).toContain('overflow-hidden');
        expect(css).toContain('min-h-0');
        expect(css).toContain('shrink-0');
        expect(css).toContain('flex-col');
        expect(css).toContain('my-auto');
    });

    const browserTest = CHROME_BIN && typeof WebSocket === 'function' ? test : test.skip;

    browserTest('Secure Mode manual setup and restore modals fit short viewports, scroll body, and keep Close/Done visible', async () => {
        const { server, port } = await startStaticServer();
        const cdpPort = await getFreePort();
        const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ts-modal-layout-'));
        const chrome = spawn(
            CHROME_BIN,
            [
                '--headless=new',
                '--no-sandbox',
                '--disable-gpu',
                '--disable-dev-shm-usage',
                `--user-data-dir=${userDataDir}`,
                `--remote-debugging-port=${cdpPort}`,
                `http://127.0.0.1:${port}/`,
            ],
            { stdio: 'ignore' }
        );

        let ws = null;
        try {
            const wsUrl = await waitForDebuggerWs(cdpPort);
            ws = new WebSocket(wsUrl);
            await new Promise((resolve, reject) => {
                ws.addEventListener('open', resolve, { once: true });
                ws.addEventListener('error', reject, { once: true });
            });

            let seq = 0;
            const pending = new Map();
            ws.addEventListener('message', (event) => {
                const msg = JSON.parse(event.data);
                if (msg.id && pending.has(msg.id)) {
                    const { resolve, reject } = pending.get(msg.id);
                    pending.delete(msg.id);
                    if (msg.error) reject(new Error(msg.error.message));
                    else resolve(msg.result);
                }
            });

            const send = (method, params = {}) => new Promise((resolve, reject) => {
                const id = ++seq;
                pending.set(id, { resolve, reject });
                ws.send(JSON.stringify({ id, method, params }));
            });

            await send('Page.enable');
            await send('Runtime.enable');

            for (const viewport of [
                { width: 375, height: 667, mobile: true },
                { width: 1280, height: 720, mobile: false },
            ]) {
                await send('Emulation.setDeviceMetricsOverride', {
                    width: viewport.width,
                    height: viewport.height,
                    deviceScaleFactor: 1,
                    mobile: viewport.mobile,
                });

                const loadPromise = new Promise((resolve) => {
                    const onMsg = (event) => {
                        const msg = JSON.parse(event.data);
                        if (msg.method === 'Page.loadEventFired') {
                            ws.removeEventListener('message', onMsg);
                            resolve();
                        }
                    };
                    ws.addEventListener('message', onMsg);
                });
                await send('Page.navigate', { url: `http://127.0.0.1:${port}/` });
                await loadPromise;

                const setupMetrics = await send('Runtime.evaluate', {
                    returnByValue: true,
                    expression: `(() => {
                        showManualConfigModal(
                            'lnd',
                            '/home/umbrel/umbrel/app-data/lightning/data/lnd/lnd.conf',
                            ['externalhosts=ch1.tunnelsats.com:24556', 'nat=false'],
                            ['externalip=', 'nat=true', 'nat=1'],
                            'sudo docker exec lightning_lnd_1 lncli peers updatenodeannouncement --address_remove=<your-old-ip>:9735',
                            'Withdrawing an address updates live Lightning gossip, but third-party explorers and historical collectors may retain addresses published earlier.',
                            true
                        );
                        const overlay = document.getElementById('manual-config-modal');
                        const panel = overlay.firstElementChild;
                        const header = panel.querySelector('[data-modal-header]');
                        const body = panel.querySelector('[data-modal-body]');
                        const footer = panel.querySelector('[data-modal-footer]');
                        const closeBtn = header.querySelector('button[aria-label]');
                        const doneBtn = Array.from(footer.querySelectorAll('button')).find((b) => b.textContent === 'Done');
                        const pRect = panel.getBoundingClientRect();
                        const cRect = closeBtn.getBoundingClientRect();
                        const dRect = doneBtn.getBoundingClientRect();
                        const before = body.scrollTop;
                        body.scrollTop = 250;
                        const after = body.scrollTop;
                        const result = {
                            panelFitsViewport: pRect.top >= 0 && pRect.bottom <= window.innerHeight + 1,
                            bodyOverflows: body.scrollHeight > body.clientHeight,
                            bodyScrolled: after > before,
                            closeVisible: cRect.top >= 0 && cRect.bottom <= window.innerHeight + 1 && cRect.height > 0,
                            doneVisible: dRect.top >= 0 && dRect.bottom <= window.innerHeight + 1 && dRect.height > 0,
                            panelOverscroll: getComputedStyle(panel).overscrollBehavior,
                            bodyOverscroll: getComputedStyle(body).overscrollBehavior,
                        };
                        overlay.remove();
                        return result;
                    })()`,
                });

                expect(setupMetrics.result.value).toEqual({
                    panelFitsViewport: true,
                    bodyOverflows: true,
                    bodyScrolled: true,
                    closeVisible: true,
                    doneVisible: true,
                    panelOverscroll: 'contain',
                    bodyOverscroll: 'contain',
                });

                const restoreMetrics = await send('Runtime.evaluate', {
                    returnByValue: true,
                    expression: `(() => {
                        showManualRestoreModal([
                            {
                                node_type: 'lnd',
                                config_path: '/home/umbrel/umbrel/app-data/lightning/data/lnd/lnd.conf',
                                config_lines: ['externalhosts=', 'nat=false'],
                                restore_notes: ['Only re-enable old externalip or nat settings you deliberately want to publish.']
                            },
                            {
                                node_type: 'cln',
                                config_path: '/home/umbrel/umbrel/app-data/core-lightning/data/lightningd/config',
                                config_lines: ['bind-addr=', 'announce-addr=', 'ip-discovery=false', 'always-use-proxy='],
                                restore_notes: ['Only re-enable old announce-addr or ip-discovery settings you deliberately want to publish.']
                            }
                        ], true);
                        const overlay = document.getElementById('manual-restore-modal');
                        const panel = overlay.firstElementChild;
                        const header = panel.querySelector('[data-modal-header]');
                        const body = panel.querySelector('[data-modal-body]');
                        const footer = panel.querySelector('[data-modal-footer]');
                        const closeBtn = header.querySelector('button[aria-label]');
                        const doneBtn = Array.from(footer.querySelectorAll('button')).find((b) => b.textContent === 'Done');
                        const pRect = panel.getBoundingClientRect();
                        const cRect = closeBtn.getBoundingClientRect();
                        const dRect = doneBtn.getBoundingClientRect();
                        const before = body.scrollTop;
                        body.scrollTop = 250;
                        const after = body.scrollTop;
                        const result = {
                            panelFitsViewport: pRect.top >= 0 && pRect.bottom <= window.innerHeight + 1,
                            bodyOverflows: body.scrollHeight > body.clientHeight,
                            bodyScrolled: after > before,
                            closeVisible: cRect.top >= 0 && cRect.bottom <= window.innerHeight + 1 && cRect.height > 0,
                            doneVisible: dRect.top >= 0 && dRect.bottom <= window.innerHeight + 1 && dRect.height > 0,
                        };
                        overlay.remove();
                        return result;
                    })()`,
                });

                expect(restoreMetrics.result.value).toEqual({
                    panelFitsViewport: true,
                    bodyOverflows: true,
                    bodyScrolled: true,
                    closeVisible: true,
                    doneVisible: true,
                });
            }
        } finally {
            if (ws) ws.close();
            chrome.kill('SIGKILL');
            server.close();
            fs.rmSync(userDataDir, { recursive: true, force: true });
        }
    }, 30000);
});
