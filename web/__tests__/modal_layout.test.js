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

async function waitForDebuggerWs(cdpPort, getProcessFailure, getStderr) {
    for (let attempt = 0; attempt < 150; attempt += 1) {
        const procFailure = getProcessFailure();
        if (procFailure) {
            const stderr = getStderr().trim();
            throw new Error(
                stderr ? `${procFailure}\nChrome stderr:\n${stderr}` : procFailure
            );
        }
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
    const stderr = getStderr().trim();
    throw new Error(
        stderr
            ? `Timed out waiting for headless Chrome CDP endpoint\nChrome stderr:\n${stderr}`
            : 'Timed out waiting for headless Chrome CDP endpoint'
    );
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
                '--disable-setuid-sandbox',
                '--disable-gpu',
                '--disable-dev-shm-usage',
                '--no-first-run',
                '--no-default-browser-check',
                '--disable-extensions',
                '--disable-background-networking',
                '--disable-crash-reporter',
                '--remote-debugging-address=127.0.0.1',
                `--user-data-dir=${userDataDir}`,
                `--remote-debugging-port=${cdpPort}`,
                `http://127.0.0.1:${port}/`,
            ],
            {
                stdio: ['ignore', 'ignore', 'pipe'],
                detached: process.platform !== 'win32',
            }
        );

        let stderrBuf = '';
        let processFailure = null;
        if (chrome.stderr) {
            chrome.stderr.setEncoding('utf8');
            chrome.stderr.on('data', (chunk) => {
                stderrBuf = (stderrBuf + chunk).slice(-4096);
            });
        }
        chrome.once('error', (err) => {
            processFailure = `Headless Chrome failed to start: ${err.message}`;
        });
        chrome.once('exit', (code, signal) => {
            if (!processFailure) {
                processFailure = `Headless Chrome exited before CDP became ready (code=${code}, signal=${signal})`;
            }
        });

        let ws = null;
        let failPending = () => {};
        try {
            const wsUrl = await waitForDebuggerWs(
                cdpPort,
                () => processFailure,
                () => stderrBuf
            );
            ws = new WebSocket(wsUrl);
            await new Promise((resolve, reject) => {
                const openTimer = setTimeout(() => reject(new Error('Timed out opening Chrome CDP WebSocket')), 10000);
                ws.addEventListener('open', () => {
                    clearTimeout(openTimer);
                    resolve();
                }, { once: true });
                ws.addEventListener('error', (err) => {
                    clearTimeout(openTimer);
                    reject(err instanceof Error ? err : new Error('Chrome CDP WebSocket error'));
                }, { once: true });
            });

            let seq = 0;
            const pending = new Map();
            const abortHandlers = new Set();
            let connectionFailure = null;

            failPending = (reason) => {
                if (connectionFailure) return;
                connectionFailure = reason instanceof Error ? reason : new Error(String(reason));
                for (const { timer, reject } of pending.values()) {
                    clearTimeout(timer);
                    reject(connectionFailure);
                }
                pending.clear();
                for (const abort of Array.from(abortHandlers)) {
                    abort(connectionFailure);
                }
                abortHandlers.clear();
            };

            chrome.once('exit', (code, signal) => {
                failPending(new Error(`Headless Chrome exited unexpectedly (code=${code}, signal=${signal})`));
            });
            chrome.once('error', (err) => failPending(err));
            ws.addEventListener('close', () => failPending(new Error('Chrome CDP WebSocket closed unexpectedly')));
            ws.addEventListener('error', () => failPending(new Error('Chrome CDP WebSocket errored')));

            ws.addEventListener('message', (event) => {
                const msg = JSON.parse(event.data);
                if (msg.id && pending.has(msg.id)) {
                    const { timer, resolve, reject } = pending.get(msg.id);
                    clearTimeout(timer);
                    pending.delete(msg.id);
                    if (msg.error) reject(new Error(msg.error.message));
                    else resolve(msg.result);
                }
            });

            const send = (method, params = {}, timeoutMs = 10000) => new Promise((resolve, reject) => {
                if (connectionFailure) {
                    reject(connectionFailure);
                    return;
                }
                const id = ++seq;
                const timer = setTimeout(() => {
                    pending.delete(id);
                    reject(new Error(`CDP command ${method} timed out after ${timeoutMs}ms`));
                }, timeoutMs);
                pending.set(id, { timer, resolve, reject });
                ws.send(JSON.stringify({ id, method, params }));
            });

            const waitForPageLoad = (timeoutMs = 10000) => new Promise((resolve, reject) => {
                if (connectionFailure) {
                    reject(connectionFailure);
                    return;
                }
                let settled = false;
                const cleanup = () => {
                    clearTimeout(timer);
                    ws.removeEventListener('message', onMsg);
                    abortHandlers.delete(onAbort);
                };
                const onAbort = (err) => {
                    if (settled) return;
                    settled = true;
                    cleanup();
                    reject(err);
                };
                const onMsg = (event) => {
                    if (settled) return;
                    const msg = JSON.parse(event.data);
                    if (msg.method === 'Page.loadEventFired') {
                        settled = true;
                        cleanup();
                        resolve();
                    }
                };
                const timer = setTimeout(() => {
                    if (settled) return;
                    settled = true;
                    cleanup();
                    reject(new Error(`Page.loadEventFired timed out after ${timeoutMs}ms`));
                }, timeoutMs);
                abortHandlers.add(onAbort);
                ws.addEventListener('message', onMsg);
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

                const loadPromise = waitForPageLoad(10000);
                loadPromise.catch(() => {});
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
                                config_lines: ['bind-addr=', 'announce-addr=', 'announce-addr-discovered=false', 'ip-discovery=', 'always-use-proxy='],
                                restore_notes: ['Only re-enable old announce-addr or announce-addr-discovered settings you deliberately want to publish.']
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
            failPending(new Error('Test teardown'));
            if (ws) {
                try { ws.close(); } catch {}
            }
            if (chrome.stderr) {
                chrome.stderr.destroy();
            }
            const killChromeTree = () => {
                if (chrome.pid && process.platform !== 'win32') {
                    try { process.kill(-chrome.pid, 'SIGKILL'); } catch {}
                }
                try { chrome.kill('SIGKILL'); } catch {}
            };
            killChromeTree();
            if (chrome.exitCode === null && chrome.signalCode === null) {
                await new Promise((resolve) => {
                    const exitTimer = setTimeout(resolve, 2000);
                    chrome.once('close', () => {
                        clearTimeout(exitTimer);
                        resolve();
                    });
                });
            }
            killChromeTree();
            if (typeof server.closeAllConnections === 'function') {
                server.closeAllConnections();
            }
            server.close();
            for (let attempt = 0; attempt < 10; attempt += 1) {
                try {
                    fs.rmSync(userDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
                    break;
                } catch (err) {
                    if (attempt === 9 || (err && err.code !== 'ENOTEMPTY' && err.code !== 'EBUSY')) {
                        throw err;
                    }
                    killChromeTree();
                    await new Promise((resolve) => setTimeout(resolve, 100));
                }
            }
        }
    }, 45000);
});
