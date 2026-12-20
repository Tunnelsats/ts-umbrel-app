const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

const html = fs.readFileSync(path.resolve(__dirname, '../index.html'), 'utf8');
const script = fs.readFileSync(path.resolve(__dirname, '../js/app.js'), 'utf8');

describe('Favicon Optimization Contracts', () => {
    test('index.html includes SVG favicon link and cropped SVG asset', () => {
        expect(html).toContain('<link rel="icon" type="image/svg+xml" href="img/brand/favicon.svg">');
        const svgPath = path.resolve(__dirname, '../img/brand/favicon.svg');
        expect(fs.existsSync(svgPath)).toBe(true);
        const svgContent = fs.readFileSync(svgPath, 'utf8');
        expect(svgContent).toContain('viewBox="109 119 806 806"');
    });
});

function ensureCompiledTailwindCss(repoRoot, distCssPath) {
    if (fs.existsSync(distCssPath)) {
        return;
    }
    const binName = process.platform === 'win32' ? 'tailwindcss.cmd' : 'tailwindcss';
    const tailwindBin = path.join(repoRoot, 'node_modules', '.bin', binName);
    if (!fs.existsSync(tailwindBin)) {
        throw new Error(
            'Missing web/dist/tailwind.css and root Tailwind CLI. ' +
            'Run "npm ci && npm run build:css" from the repository root before running frontend tests.'
        );
    }
    execFileSync('npm', ['run', 'build:css'], {
        cwd: repoRoot,
        stdio: 'pipe',
    });
}

function assertTailwindPackageParity(pkg, pkgLock) {
    const tailwindRange = pkg?.devDependencies?.['tailwindcss'];
    const cliRange = pkg?.devDependencies?.['@tailwindcss/cli'];
    expect(tailwindRange).toMatch(/^[\^~]?4\./);
    expect(cliRange).toMatch(/^[\^~]?4\./);

    const tailwindLocked = pkgLock?.packages?.['node_modules/tailwindcss']?.version;
    const cliLocked = pkgLock?.packages?.['node_modules/@tailwindcss/cli']?.version;
    expect(tailwindLocked).toMatch(/^4\./);
    expect(cliLocked).toBe(tailwindLocked);
}

describe('Tailwind CSS v4 Build Contracts', () => {
    test('package.json, input.css, and compiled dist/tailwind.css satisfy Tailwind v4 contract', () => {
        const repoRoot = path.resolve(__dirname, '../..');
        const pkgPath = path.join(repoRoot, 'package.json');
        const pkgLockPath = path.join(repoRoot, 'package-lock.json');
        const pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf8'));
        const pkgLock = JSON.parse(fs.readFileSync(pkgLockPath, 'utf8'));
        expect(pkg.scripts['build:css']).toBe(
            'tailwindcss -i web/css/input.css -o web/dist/tailwind.css --minify'
        );
        assertTailwindPackageParity(pkg, pkgLock);

        const inputCssPath = path.resolve(__dirname, '../css/input.css');
        const inputCss = fs.readFileSync(inputCssPath, 'utf8');
        expect(inputCss).toContain('@import "tailwindcss";');
        expect(inputCss).toContain('@config "../../tailwind.config.js";');
        expect(inputCss).not.toContain('@tailwind base');
        expect(inputCss).toContain('.pulse-green');
        expect(inputCss).toContain('.pulse-yellow');
        expect(inputCss).toContain('@keyframes pulse-green');
        expect(inputCss).toContain('@keyframes pulse-yellow');

        const distCssPath = path.resolve(__dirname, '../dist/tailwind.css');
        ensureCompiledTailwindCss(repoRoot, distCssPath);
        const distCss = fs.readFileSync(distCssPath, 'utf8');
        expect(distCss).toContain('tailwindcss v4.');
        expect(distCss).toContain('.bg-tsgreen');
        expect(distCss).toContain('.text-tsgreen');
        expect(distCss).toContain('.bg-tsyellow');
        expect(distCss).toContain('.text-tsyellow');
        expect(distCss).toContain('.pulse-green');
        expect(distCss).toContain('.pulse-yellow');
        expect(distCss).toContain('@keyframes pulse-green');
        expect(distCss).toContain('@keyframes pulse-yellow');
        expect(distCss).toContain('.bg-red-950\\/40');
        expect(distCss).toContain('.text-red-300');
        expect(distCss).toContain('.border-red-800\\/70');
    });

    test('ensureCompiledTailwindCss surfaces clear root npm ci prerequisite when Tailwind CLI is absent', () => {
        const os = require('os');
        const emptyRepoRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'ts-tailwind-prereq-'));
        try {
            const missingDist = path.join(emptyRepoRoot, 'web', 'dist', 'tailwind.css');
            expect(() => ensureCompiledTailwindCss(emptyRepoRoot, missingDist)).toThrow(
                /npm ci && npm run build:css/
            );
        } finally {
            fs.rmSync(emptyRepoRoot, { recursive: true, force: true });
        }
    });

    test('assertTailwindPackageParity accepts compatible caret ranges when lockfile versions match and rejects lockfile drift', () => {
        expect(() =>
            assertTailwindPackageParity(
                { devDependencies: { '@tailwindcss/cli': '^4.3.5', tailwindcss: '^4.3.3' } },
                {
                    packages: {
                        'node_modules/@tailwindcss/cli': { version: '4.3.5' },
                        'node_modules/tailwindcss': { version: '4.3.5' },
                    },
                }
            )
        ).not.toThrow();

        expect(() =>
            assertTailwindPackageParity(
                { devDependencies: { '@tailwindcss/cli': '^4.3.5', tailwindcss: '^4.3.3' } },
                {
                    packages: {
                        'node_modules/@tailwindcss/cli': { version: '4.3.5' },
                        'node_modules/tailwindcss': { version: '4.3.3' },
                    },
                }
            )
        ).toThrow();
    });
});

function parseSemverParts(version) {
    const match = String(version || '').match(/^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?/);
    if (!match) {
        throw new Error(`Invalid semver version: ${version}`);
    }
    return {
        major: Number(match[1]),
        minor: Number(match[2]),
        patch: Number(match[3]),
        prerelease: match[4] || null,
    };
}

function isSemverAtLeast(actual, minimum) {
    const a = parseSemverParts(actual);
    const m = parseSemverParts(minimum);
    if (a.major !== m.major) return a.major > m.major;
    if (a.minor !== m.minor) return a.minor > m.minor;
    if (a.patch !== m.patch) return a.patch > m.patch;
    if (a.prerelease && !m.prerelease) return false;
    return true;
}

function assertLockfilePatchedTransitives(pkgLock, label) {
    const packages = pkgLock?.packages || {};
    const minimumPatchedVersions = {
        minimatch: '11.0.1',    // GHSA-g3hv-75wg-m249
        glob: '14.0.2',         // GHSA-3g3m-2fjr-6pw4
        'cross-spawn': '7.1.0', // GHSA-ghv9-86vm-4v8m, GHSA-m6qr-m48x-3xhh
        ws: '8.23.0',           // GHSA-37g9-w4hg-h9qr
    };

    for (const [pkgName, minVersion] of Object.entries(minimumPatchedVersions)) {
        const suffix = `node_modules/${pkgName}`;
        const matchingEntries = Object.entries(packages).filter(
            ([pkgKey, meta]) =>
                (pkgKey === suffix || pkgKey.endsWith(`/${suffix}`)) &&
                meta &&
                typeof meta.version === 'string'
        );
        expect(matchingEntries.length).toBeGreaterThan(0);
        for (const [pkgKey, meta] of matchingEntries) {
            expect({
                lockfile: label,
                pkgKey,
                version: meta.version,
                atLeastMin: isSemverAtLeast(meta.version, minVersion),
            }).toEqual({
                lockfile: label,
                pkgKey,
                version: meta.version,
                atLeastMin: true,
            });
        }
    }

    for (const [pkgKey, meta] of Object.entries(packages)) {
        if (meta && typeof meta.resolved === 'string') {
            expect({
                lockfile: label,
                pkgKey,
                canonicalRegistry: meta.resolved.startsWith('https://registry.npmjs.org/'),
            }).toEqual({
                lockfile: label,
                pkgKey,
                canonicalRegistry: true,
            });
        }
    }
}

describe('NPM Lockfile Security & Registry Hygiene Contracts', () => {
    test('root and web package-lock.json resolve patched minimatch/glob/cross-spawn/ws versions and public npm registry URLs', () => {
        const repoRoot = path.resolve(__dirname, '../..');
        const rootLock = JSON.parse(fs.readFileSync(path.join(repoRoot, 'package-lock.json'), 'utf8'));
        const webLock = JSON.parse(fs.readFileSync(path.join(repoRoot, 'web', 'package-lock.json'), 'utf8'));

        assertLockfilePatchedTransitives(rootLock, 'package-lock.json');
        assertLockfilePatchedTransitives(webLock, 'web/package-lock.json');
    });

    test('assertLockfilePatchedTransitives rejects unpatched transitives and non-canonical registry URLs', () => {
        const validLock = {
            packages: {
                'node_modules/minimatch': {
                    version: '11.0.8',
                    resolved: 'https://registry.npmjs.org/minimatch/-/minimatch-11.0.8.tgz',
                },
                'node_modules/glob': {
                    version: '14.0.6',
                    resolved: 'https://registry.npmjs.org/glob/-/glob-14.0.6.tgz',
                },
                'node_modules/cross-spawn': {
                    version: '7.1.2',
                    resolved: 'https://registry.npmjs.org/cross-spawn/-/cross-spawn-7.1.2.tgz',
                },
                'node_modules/ws': {
                    version: '8.23.1',
                    resolved: 'https://registry.npmjs.org/ws/-/ws-8.23.1.tgz',
                },
            },
        };
        expect(() => assertLockfilePatchedTransitives(validLock, 'valid')).not.toThrow();

        expect(() =>
            assertLockfilePatchedTransitives(
                {
                    packages: {
                        ...validLock.packages,
                        'node_modules/test-exclude/node_modules/minimatch': {
                            version: '9.0.9',
                            resolved: 'https://registry.npmjs.org/minimatch/-/minimatch-9.0.9.tgz',
                        },
                    },
                },
                'unpatched-nested-minimatch'
            )
        ).toThrow();

        expect(() =>
            assertLockfilePatchedTransitives(
                {
                    packages: {
                        ...validLock.packages,
                        'node_modules/glob': {
                            version: '14.0.1',
                            resolved: 'https://registry.npmjs.org/glob/-/glob-14.0.1.tgz',
                        },
                    },
                },
                'unpatched-glob'
            )
        ).toThrow();

        expect(() =>
            assertLockfilePatchedTransitives(
                {
                    packages: {
                        ...validLock.packages,
                        'node_modules/cross-spawn': {
                            version: '7.0.6',
                            resolved: 'https://registry.npmjs.org/cross-spawn/-/cross-spawn-7.0.6.tgz',
                        },
                    },
                },
                'unpatched-cross-spawn'
            )
        ).toThrow();

        expect(() =>
            assertLockfilePatchedTransitives(
                {
                    packages: {
                        ...validLock.packages,
                        'node_modules/ws': {
                            version: '8.22.2',
                            resolved: 'https://registry.npmjs.org/ws/-/ws-8.22.2.tgz',
                        },
                    },
                },
                'unpatched-ws'
            )
        ).toThrow();

        expect(() =>
            assertLockfilePatchedTransitives(
                {
                    packages: {
                        ...validLock.packages,
                        'node_modules/minimatch': {
                            version: '11.0.1-alpha.1',
                            resolved: 'https://registry.npmjs.org/minimatch/-/minimatch-11.0.1-alpha.1.tgz',
                        },
                    },
                },
                'prerelease-below-patched'
            )
        ).toThrow();

        expect(() =>
            assertLockfilePatchedTransitives(
                {
                    packages: {
                        ...validLock.packages,
                        'node_modules/minimatch': {
                            version: '11.0.8',
                            resolved: 'http://internal-mirror.example/minimatch-11.0.8.tgz',
                        },
                    },
                },
                'private-registry'
            )
        ).toThrow();
    });
});

// --- Helpers ---

function createMockGlobeInstance() {
    const mockGlobe = {};
    [
        'backgroundColor', 'showAtmosphere', 'atmosphereColor', 'atmosphereAltitude',
        'globeImageUrl', 'bumpImageUrl', 'pointsData', 'pointAltitude', 'pointColor',
        'pointRadius', 'pointsTransitionDuration', 'ringsData', 'ringColor',
        'ringMaxRadius', 'ringPropagationSpeed', 'ringRepeatPeriod', 'labelsData',
        'labelLat', 'labelLng', 'labelText', 'labelSize', 'labelDotRadius',
        'labelColor', 'labelResolution', 'controls', 'autoRotate', 'autoRotateSpeed',
        'enableZoom', 'width', 'height', 'pointOfView'
    ].forEach(method => {
        mockGlobe[method] = jest.fn().mockReturnValue(mockGlobe);
    });
    mockGlobe.controls = jest.fn().mockReturnValue({
        autoRotate: true,
        autoRotateSpeed: 0.5,
        enableZoom: false
    });
    return mockGlobe;
}

function setupDOM() {
    document.documentElement.innerHTML = html.toString();
    // Mock QRCode globally (loaded via CDN in real app)
    global.QRCode = jest.fn().mockImplementation(() => ({
        makeCode: jest.fn()
    }));
    // Mock Globe.gl globally
    const mockGlobe = createMockGlobeInstance();
    // Globe() returns a function that returns mockGlobe
    global.Globe = jest.fn().mockReturnValue(jest.fn().mockReturnValue(mockGlobe));
    Object.defineProperty(document, 'hidden', { value: false, configurable: true });
}

function csrfFetchMock(implementation = () => Promise.resolve({
    ok: true,
    json: () => Promise.resolve({})
})) {
    return jest.fn((url, ...args) => {
        if (url === '/api/local/session') {
            return Promise.resolve({
                ok: true,
                json: () => Promise.resolve({
                    authenticated: true,
                    csrf_token: 'test-csrf-token'
                })
            });
        }
        return implementation(url, ...args);
    });
}

function evalScript() {
    // In jsdom, document.readyState is already "complete", so app.js eagerly runs initApp().
    window.eval(script);
}

describe('Globe initialization resilience', () => {
    afterEach(() => {
        jest.useRealTimers();
        jest.restoreAllMocks();
    });

    test('retries globe initialization after a transient failure', () => {
        jest.useFakeTimers();
        setupDOM();

        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({ servers: [], wg_status: 'Disconnected' }),
                ok: true
            })
        );

        const mockGlobe = createMockGlobeInstance();
        let attempts = 0;
        global.Globe = jest.fn().mockReturnValue(jest.fn().mockImplementation(() => {
            attempts += 1;
            if (attempts === 1) throw new Error('transient globe init error');
            return mockGlobe;
        }));
        jest.spyOn(console, 'error').mockImplementation(() => {});

        evalScript();
        expect(attempts).toBe(1);

        jest.advanceTimersByTime(1000);
        expect(attempts).toBe(2);
    });
});

describe('Management request browser security', () => {
    beforeEach(() => {
        setupDOM();
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    test('unsafe management requests bootstrap and send a CSRF token while safe requests do not', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/session') {
                return Promise.resolve({
                    ok: true,
                    json: () => Promise.resolve({ csrf_token: 'test-csrf-token' })
                });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({ success: true }) });
        });
        evalScript();
        global.fetch.mockClear();

        await window.managementFetch('/api/local/status');
        expect(global.fetch).toHaveBeenCalledTimes(1);
        expect(global.fetch).toHaveBeenCalledWith('/api/local/status', {
            credentials: 'same-origin'
        });

        global.fetch.mockClear();
        await window.managementFetch('/api/local/restart', { method: 'POST' });

        expect(global.fetch).toHaveBeenNthCalledWith(1, '/api/local/session', {
            credentials: 'same-origin'
        });
        expect(global.fetch).toHaveBeenNthCalledWith(
            2,
            '/api/local/restart',
            expect.objectContaining({
                method: 'POST',
                credentials: 'same-origin',
                headers: expect.objectContaining({
                    'X-TunnelSats-CSRF-Token': 'test-csrf-token'
                })
            })
        );
    });

    test('stale CSRF rejection refreshes the token and retries once', async () => {
        let sessionCalls = 0;
        let mutationCalls = 0;
        const sentTokens = [];
        global.fetch = jest.fn((url, options) => {
            if (url === '/api/local/session') {
                sessionCalls += 1;
                return Promise.resolve({
                    ok: true,
                    json: () => Promise.resolve({
                        authenticated: true,
                        csrf_token: sessionCalls === 1 ? 'old-csrf-token' : 'new-csrf-token'
                    })
                });
            }
            if (url === '/api/local/restart') {
                mutationCalls += 1;
                sentTokens.push(options.headers['X-TunnelSats-CSRF-Token']);
                if (mutationCalls === 1) {
                    return Promise.resolve({
                        ok: false,
                        status: 403,
                        headers: { get: (name) => name === 'X-TunnelSats-CSRF-Refresh' ? 'required' : null }
                    });
                }
                return Promise.resolve({ ok: true, status: 200 });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });
        evalScript();
        global.fetch.mockClear();

        const response = await window.managementFetch('/api/local/restart', { method: 'POST' });

        expect(response.ok).toBe(true);
        expect(sessionCalls).toBe(2);
        expect(mutationCalls).toBe(2);
        expect(sentTokens).toEqual(['old-csrf-token', 'new-csrf-token']);
    });

    test('management session state is encapsulated and all unsafe endpoints use managementFetch', () => {
        expect(script).toContain('class ManagementSession');
        expect(script).toContain('const managementSession = new ManagementSession()');
        expect(script).not.toContain('let managementCsrfToken');
        expect(script).not.toContain('let managementCsrfPromise');

        const requiredCalls = [
            "managementFetch('/api/subscription/claim'",
            "managementFetch('/api/local/configure-node'",
            "managementFetch('/api/local/restore-node'",
            "managementFetch('/api/local/upload-config'",
            "managementFetch('/api/local/restart'"
        ];

        requiredCalls.forEach((call) => expect(script).toContain(call));
        expect(script).toContain("endpoint === '/api/subscription/renew'");
        expect(script).toContain("managementFetch(`/api/subscription/${activePaymentHash}`");
        expect(script).not.toMatch(/fetch\(['"]\/api\/local\/(?:configure-node|restore-node|upload-config|restart)['"]/);
        expect(script).not.toMatch(/fetch\(['"]\/api\/subscription\/claim['"]/);
        expect(script).not.toContain("fetch(`/api/subscription/${activePaymentHash}`");
    });
});

// --- Test Suites ---

describe('UI Routing and Initialization', () => {
    beforeEach(() => {
        setupDOM();
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    lat: -33.8688,
                    lng: 151.2093,
                    label: 'SYDNEY, AU',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    target_container: 'lightning_lnd_1',
                    configs_found: [],
                    version: 'v3.0.0',
                    rules_synced: true,
                    last_error: null
                }),
                ok: true
            })
        );
        evalScript();
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    test('switchTab and footer FAQ link update view visibility and active state', () => {
        window.switchTab('buy');
        expect(document.getElementById('view-buy').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('view-dashboard').classList.contains('hidden')).toBe(true);
        expect(document.getElementById('nav-buy').classList.contains('nav-active')).toBe(true);
        expect(document.getElementById('nav-dashboard').classList.contains('nav-active')).toBe(false);

        window.switchTab('backup');
        expect(document.getElementById('view-backup').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('nav-backup').classList.contains('nav-active')).toBe(true);

        const faqView = document.getElementById('view-faq');
        const footerFaq = document.getElementById('btn-footer-faq');

        expect(faqView.classList.contains('hidden')).toBe(true);

        footerFaq.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));

        expect(faqView.classList.contains('hidden')).toBe(false);
        expect(document.getElementById('view-backup').classList.contains('hidden')).toBe(true);
        expect(footerFaq.classList.contains('text-blue-400')).toBe(true);

        window.switchTab('buy');
        expect(footerFaq.classList.contains('text-blue-400')).toBe(false);
        expect(footerFaq.classList.contains('text-gray-500')).toBe(true);
    });

    test('delegated data-scroll-to click handles existing, missing, and hidden-tab targets', () => {
        jest.useFakeTimers();
        const faqView = document.getElementById('view-faq');
        faqView.classList.remove('hidden');
        const faq3 = document.getElementById('faq-3');
        const tocLink = document.querySelector('[data-scroll-to="faq-3"]');
        faq3.scrollIntoView = jest.fn();

        const clickEvent = new MouseEvent('click', { bubbles: true, cancelable: true });
        tocLink.dispatchEvent(clickEvent);

        expect(clickEvent.defaultPrevented).toBe(true);
        jest.runAllTimers();
        expect(faq3.scrollIntoView).toHaveBeenCalledTimes(1);
        expect(faq3.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });

        const missingTargetLink = document.createElement('a');
        missingTargetLink.setAttribute('href', '#missing-faq-item');
        missingTargetLink.setAttribute('data-scroll-to', 'missing-faq-item');
        document.body.appendChild(missingTargetLink);

        try {
            const missingClickEvent = new MouseEvent('click', { bubbles: true, cancelable: true });
            expect(() => missingTargetLink.dispatchEvent(missingClickEvent)).not.toThrow();
            expect(missingClickEvent.defaultPrevented).toBe(false);
        } finally {
            missingTargetLink.remove();
        }

        faq3.scrollIntoView.mockClear();
        faqView.classList.add('hidden');
        window.switchTab = jest.fn();

        const hiddenClickEvent = new MouseEvent('click', { bubbles: true, cancelable: true });
        tocLink.dispatchEvent(hiddenClickEvent);

        expect(hiddenClickEvent.defaultPrevented).toBe(true);
        expect(window.switchTab).toHaveBeenCalledWith('faq');
        jest.runAllTimers();
        expect(faq3.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });

        faqView.classList.remove('hidden');
        delete window.switchTab;
        jest.useRealTimers();
    });

    test('hash routing switches to FAQ tab on load/hashchange', () => {
        jest.useFakeTimers();
        const faq6 = document.getElementById('faq-6');
        faq6.scrollIntoView = jest.fn();
        window.switchTab = jest.fn();

        window.location.hash = '#faq-6';
        window.__tsHashHandler();

        expect(window.switchTab).toHaveBeenCalledWith('faq');
        jest.advanceTimersByTime(150);
        expect(faq6.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' });

        window.location.hash = '';
        delete window.switchTab;
        jest.useRealTimers();
    });

    test('static DOM contracts for external links, FAQ ordering, and Install/Uninstall typography', () => {
        const links = Array.from(document.querySelectorAll('a[target="_blank"]'));
        expect(links.length).toBeGreaterThan(0);

        links.forEach((link) => {
            const rel = link.getAttribute('rel') || '';
            expect(rel).toContain('noopener');
            expect(rel).toContain('noreferrer');
        });

        const anchors = Array.from(document.querySelectorAll('#view-faq a[data-scroll-to]'));
        const index5 = anchors.findIndex(a => a.getAttribute('data-scroll-to') === 'faq-5');
        const index6 = anchors.findIndex(a => a.getAttribute('data-scroll-to') === 'faq-6');
        const index7 = anchors.findIndex(a => a.getAttribute('data-scroll-to') === 'faq-7');

        expect(index5).toBeLessThan(index6);
        expect(index6).toBeLessThan(index7);

        const faq5 = document.getElementById('faq-5');
        const faq6 = document.getElementById('faq-6');
        const faq7 = document.getElementById('faq-7');

        expect(faq5.compareDocumentPosition(faq6)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
        expect(faq6.compareDocumentPosition(faq7)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);

        const installDesc = document.getElementById('install-desc');
        const uninstallDesc = document.getElementById('uninstall-desc');
        const warningBox = document.getElementById('secure-mode-warning-box');
        const uninstallWarningBox = document.getElementById('secure-mode-uninstall-warning-box');

        expect(installDesc.className).toContain('text-base');
        expect(uninstallDesc.className).toContain('text-base');
        expect(warningBox.className).toContain('text-sm');
        expect(uninstallWarningBox.className).toContain('text-sm');
    });

    test('fetchStatus updates DOM elements', async () => {
        await window.fetchStatus();
        expect(document.getElementById('txt-wg-status').textContent).toBe('Connected');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Node Routing Secured');
        expect(document.getElementById('badge-routing').textContent).toBe('Active');
        expect(document.getElementById('btn-dash-disable-routing').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('btn-dash-enable-routing').classList.contains('hidden')).toBe(true);
        expect(document.getElementById('box-pubkey').textContent).toBe('testpubkey123');
        expect(document.getElementById('box-node').textContent).toBe('LND');
        expect(document.getElementById('box-server').textContent).toBe('au1.tunnelsats.com');
        expect(document.getElementById('box-port').textContent).toBe('39486');
        expect(document.getElementById('box-expiration').textContent).toBe('2027-03-10');
    });

    test('fetchStatus withholds Protected when no node is detected or dataplane rules are unsynced', async () => {
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: false,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: '',
                    configs_found: [],
                    version: 'v3.0.0'
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).toBe('Connected');
        expect(document.getElementById('txt-routing-status').textContent).toBe('No Nodes Detected');

        const error = 'k3s: Pod co-location required; TunnelSats node=worker-a, LND pod=lightning/lnd-0 node=worker-b';
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    target_impl: 'lnd',
                    rules_synced: false,
                    last_error: error
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).toBe('Connected');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Dataplane Blocked');
        expect(document.getElementById('badge-routing').textContent).toBe('Offline');
        expect(document.getElementById('txt-routing-error').textContent).toBe(error);
        expect(document.getElementById('txt-routing-error').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('dashboard-banner-title').textContent).toBe('Hybrid Lightning Connectivity');
        expect(document.getElementById('btn-dash-disable-routing').classList.contains('hidden')).toBe(true);

        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    target_impl: 'lnd',
                    rules_synced: false,
                    last_error: null
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).toBe('Connected');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Dataplane Blocked');
        expect(document.getElementById('txt-routing-error').textContent).toBe('Dataplane protection is not fully synced.');
    });

    test('fetchStatus adjusts UI between secure_mode true and false', async () => {
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    configs_found: [],
                    version: 'v3.0.0',
                    secure_mode: true
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('install-desc').textContent).toContain('Since TunnelSats is running in Secure Mode, the configuration cannot be applied automatically');
        expect(document.getElementById('uninstall-desc').textContent).toContain('Since TunnelSats is running in Secure Mode, the configuration cannot be modified automatically');
        expect(document.getElementById('faq-uninstall-steps').innerHTML).toContain('Follow the modal instructions to manually comment out or delete');

        const warningBox = document.getElementById('secure-mode-warning-box');
        const uninstallWarningBox = document.getElementById('secure-mode-uninstall-warning-box');
        expect(warningBox.classList.contains('hidden')).toBe(false);
        expect(warningBox.textContent).toContain('Files app');
        expect(uninstallWarningBox.classList.contains('hidden')).toBe(false);
        expect(uninstallWarningBox.textContent).toContain('manually revert configuration changes');

        expect(document.getElementById('faq-6')).toBeTruthy();
        expect(document.getElementById('faq-6').textContent).toContain('In Secure Mode, why must I edit my config manually');

        // Issue #170: the conflict troubleshooting guide is visible in Secure Mode too.
        expect(document.getElementById('faq-8').classList.contains('hidden')).toBe(false);
        expect(window.secureModeActive).toBe(true);

        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    configs_found: [],
                    version: 'v3.0.0',
                    secure_mode: false
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('install-desc').textContent).toContain('Choose your node implementation and inject the TunnelSats forwarding host');
        expect(document.getElementById('uninstall-desc').textContent).toContain('Revert TunnelSats node configuration changes before uninstalling');
        expect(document.getElementById('faq-uninstall-steps').innerHTML).toContain('Wait for the UI to confirm that your node configuration has been restored');

        expect(document.getElementById('secure-mode-warning-box').classList.contains('hidden')).toBe(true);
        expect(document.getElementById('secure-mode-uninstall-warning-box').classList.contains('hidden')).toBe(true);
        expect(document.getElementById('uninstall-backup-warning-box').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('faq-5-backup-warning').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('faq-5').textContent).not.toContain('Umbrel safely preserves');
        expect(document.getElementById('faq-5-backup-warning').textContent).toContain('we cannot recreate a lost');

        expect(window.secureModeActive).toBe(false);
    });

    test('fetchStatus updates Config Verified badge, CLN tooltip, and unverified state', async () => {
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    configs_found: [],
                    version: 'v3.0.0',
                    rules_synced: true,
                    last_error: null,
                    announcement_verified: true,
                    announcement_verification_source: 'config_file'
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).toBe('Protected');
        expect(document.getElementById('statusBadge').className).toContain('text-tsgreen');
        expect(document.getElementById('badge-routing').textContent).toBe('\u24d8 Config Verified');
        expect(document.getElementById('badge-routing').className).toContain('border-tsgreen');
        expect(document.getElementById('badge-routing').title).toBe('Gossip announcement verified via node lnd.conf');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Node Routing Secured');
        expect(document.getElementById('txt-routing-subtitle').textContent).toBe('Verified via node configuration');
        expect(document.getElementById('txt-routing-subtitle').classList.contains('hidden')).toBe(false);

        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: false,
                    cln_detected: true,
                    lnd_routing_active: false,
                    cln_routing_active: true,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'cln',
                    configs_found: [],
                    version: 'v3.0.0',
                    rules_synced: true,
                    last_error: null,
                    announcement_verified: true,
                    announcement_verification_source: 'config_file'
                }),
                ok: true
            })
        );

        await window.fetchStatus();
        expect(document.getElementById('badge-routing').title).toBe('Gossip announcement verified via node config.cln');

        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    configs_found: [],
                    version: 'v3.0.0',
                    rules_synced: false,
                    last_error: 'Announcement conflicts detected',
                    announcement_verified: false,
                    announcement_verification_source: 'config_file'
                }),
                ok: true
            })
        );

        await window.fetchStatus();
        expect(document.getElementById('badge-routing').hasAttribute('title')).toBe(false);
    });

    test('fetchStatus evaluates routingActive per target_impl and blocks Protected during pending target switch', async () => {
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: true,
                    lnd_routing_active: false,
                    cln_routing_active: true,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    configs_found: [],
                    version: 'v3.0.0',
                    rules_synced: true,
                    last_error: null,
                    announcement_verification_source: 'live_gossip'
                }),
                ok: true
            })
        );

        await window.fetchStatus();
        expect(document.getElementById('statusBadge').textContent).not.toBe('Protected');

        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: true,
                    lnd_routing_active: true,
                    cln_routing_active: true,
                    target_impl: 'lnd',
                    requested_target_impl: 'cln',
                    target_switch_pending: true,
                    rules_synced: true,
                    last_error: null,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    announcement_verified: true,
                    announcement_verification_source: 'live_gossip'
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).not.toBe('Protected');
        expect(document.getElementById('txt-routing-error').textContent).toContain('pending dataplane reconciliation');
    });

    test('fetchStatus shows green Active badge and hides subtitle when verification source is live_gossip or absent', async () => {
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    configs_found: [],
                    version: 'v3.0.0',
                    rules_synced: true,
                    last_error: null,
                    announcement_verification_source: 'live_gossip'
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).toBe('Protected');
        expect(document.getElementById('statusBadge').className).toContain('text-tsgreen');
        expect(document.getElementById('badge-routing').textContent).toBe('Active');
        expect(document.getElementById('badge-routing').className).toContain('border-tsgreen');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Node Routing Secured');
        expect(document.getElementById('txt-routing-subtitle').classList.contains('hidden')).toBe(true);

        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    vpn_active: true,
                    lnd_detected: true,
                    cln_detected: false,
                    lnd_routing_active: true,
                    cln_routing_active: false,
                    wg_status: 'Connected',
                    wg_pubkey: 'testpubkey123',
                    server_domain: 'au1.tunnelsats.com',
                    vpn_port: 39486,
                    expires_at: '2027-03-10T12:00:00Z',
                    target_impl: 'lnd',
                    configs_found: [],
                    version: 'v3.0.0',
                    rules_synced: true,
                    last_error: null
                }),
                ok: true
            })
        );

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).toBe('Protected');
        expect(document.getElementById('statusBadge').className).toContain('text-tsgreen');
        expect(document.getElementById('badge-routing').textContent).toBe('Active');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Node Routing Secured');
        expect(document.getElementById('txt-routing-subtitle').classList.contains('hidden')).toBe(true);
    });

    test('configureNode and restoreNode bypass confirmRestartModal in secure mode', async () => {
        window.secureModeActive = true;
        window.confirmRestartModal = jest.fn().mockResolvedValue(true);
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/configure-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        manual_mode: true,
                        node_type: 'lnd',
                        config_path: '/path/to/lnd.conf',
                        config_lines: ['line1', 'line2']
                    }),
                    ok: true
                });
            }
            if (url === '/api/local/restore-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        manual_mode: true,
                        restore: true,
                        targets: [
                            {
                                node_type: 'lnd',
                                config_path: '/path/to/lnd.conf',
                                config_lines: ['remove1']
                            }
                        ]
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });

        await window.configureNode();
        expect(window.confirmRestartModal).not.toHaveBeenCalled();
        expect(document.getElementById('manual-config-modal')).toBeTruthy();
        document.getElementById('manual-config-modal').remove();

        await window.restoreNode();
        expect(window.confirmRestartModal).not.toHaveBeenCalled();
        expect(document.getElementById('manual-restore-modal')).toBeTruthy();
        document.getElementById('manual-restore-modal').remove();
    });

    test('Manual configuration and restore modals have increased font sizes and correct typography styling', async () => {
        // Test manual config modal font sizes
        window.showManualConfigModal('lnd', '/path/to/lnd.conf', ['line1']);
        const configModal = document.getElementById('manual-config-modal');
        expect(configModal).toBeTruthy();
        expect(configModal.querySelector('p').className).toContain('text-sm'); // desc has text-sm
        expect(configModal.querySelector('ol').className).toContain('text-sm'); // instructions have text-sm
        expect(configModal.querySelector('pre').className).toContain('text-sm'); // pre code block has text-sm
        const configBtns = configModal.querySelectorAll('button');
        const configDoneBtn = Array.from(configBtns).find(btn => btn.textContent === 'Done');
        expect(configDoneBtn.className).toContain('text-base'); // Done btn has text-base
        configDoneBtn.click();
        await new Promise(resolve => setTimeout(resolve, 350));

        // Test manual restore modal font sizes and formatting
        window.showManualRestoreModal([{
            node_type: 'lnd',
            config_path: '/path/to/lnd.conf',
            config_lines: ['remove1']
        }]);
        const restoreModal = document.getElementById('manual-restore-modal');
        expect(restoreModal).toBeTruthy();
        expect(restoreModal.querySelector('p').className).toContain('text-sm'); // desc has text-sm
        const restoreDoneBtn = Array.from(restoreModal.querySelectorAll('button')).find(btn => btn.textContent === 'Done');
        expect(restoreDoneBtn.className).toContain('text-base'); // Done btn has text-base
        
        // Check formatting of the configuration lines list
        const ul = restoreModal.querySelector('ul');
        expect(ul.className).toContain('list-disc');
        expect(ul.className).toContain('text-sm');
        expect(ul.className).toContain('text-gray-300'); // normal sans-serif gray text for list item
        expect(ul.className).not.toContain('font-mono'); // ul shouldn't force monospace globally
        expect(ul.className).not.toContain('text-tsyellow'); // ul shouldn't force yellow globally

        const li = ul.querySelector('li');
        expect(li.className).toContain('text-sm');
        expect(li.innerHTML).toContain('Remove/comment out:');
        const code = li.querySelector('code');
        expect(code).toBeTruthy();
        expect(code.className).toContain('font-mono');
        expect(code.className).toContain('text-tsyellow');
        expect(code.textContent).toBe('remove1');

        restoreDoneBtn.click();
        await new Promise(resolve => setTimeout(resolve, 350));
    });

    test('manual configuration and restore modals close on clicking the overlay outside the panel but not inside', async () => {
        window.secureModeActive = true;
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/configure-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        manual_mode: true,
                        node_type: 'lnd',
                        config_path: '/path/to/lnd.conf',
                        config_lines: ['line1']
                    }),
                    ok: true
                });
            }
            if (url === '/api/local/restore-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        manual_mode: true,
                        restore: true,
                        targets: [{
                            node_type: 'lnd',
                            config_path: '/path/to/lnd.conf',
                            config_lines: ['remove1']
                        }]
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });

        await window.configureNode();

        const configOverlay = document.getElementById('manual-config-modal');
        expect(configOverlay).toBeTruthy();

        const configPanel = configOverlay.querySelector('div');
        configPanel.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        await new Promise(resolve => setTimeout(resolve, 50));
        expect(document.getElementById('manual-config-modal')).toBeTruthy();

        configOverlay.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        await new Promise(resolve => setTimeout(resolve, 350));
        expect(document.getElementById('manual-config-modal')).toBeNull();

        await window.restoreNode();

        const restoreOverlay = document.getElementById('manual-restore-modal');
        expect(restoreOverlay).toBeTruthy();

        const restorePanel = restoreOverlay.querySelector('div');
        restorePanel.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        await new Promise(resolve => setTimeout(resolve, 50));
        expect(document.getElementById('manual-restore-modal')).toBeTruthy();

        restoreOverlay.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        await new Promise(resolve => setTimeout(resolve, 350));
        expect(document.getElementById('manual-restore-modal')).toBeNull();
    });

    test('switchTab resumes polling and restores UI if activePaymentHash exists', () => {
        window.activePaymentHash = 'test-hash-123';
        window.purchaseMode = 'buy';
        
        // Navigate away, should clear polling
        window.switchTab('dashboard'); 
        expect(window.pollInterval).toBeFalsy();
        expect(document.getElementById('invoice-box-buy').classList.contains('hidden')).toBe(true);
        
        // Navigate back to buy tab
        window.switchTab('buy');
        
        // Polling should resume, UI should restore
        expect(window.pollInterval).not.toBeNull();
        expect(document.getElementById('invoice-box-buy').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('btn-create-buy').disabled).toBe(true);
        
        // Cleanup
        clearInterval(window.pollInterval);
        window.activePaymentHash = null;
    });
});


describe('Phase 1: fetchServers', () => {
    beforeEach(() => {
        setupDOM();
        // Default fetch mock: status endpoint returns disconnected
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/status') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        wg_status: 'Disconnected', wg_pubkey: '', configs_found: [], version: 'v3.0.0'
                    }),
                    ok: true
                });
            }
            // /api/servers mock
            if (url === '/api/servers') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        servers: [
                            { id: 'eu-de', country: 'Germany', city: 'Nuremberg', flag: '🇩🇪', status: 'online', lat: 49.4521, lng: 11.0767, label: 'NUREMBERG, DE' },
                            { id: 'us-east', country: 'USA', city: 'Ashburn', flag: '🇺🇸', status: 'online', lat: 40.7128, lng: -74.0060, label: 'NEW YORK, US' }
                        ]
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });
        evalScript();
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('renders server buttons with flag, country, and city and auto-selects first server', async () => {
        await window.fetchServers();
        const list = document.getElementById('buy-server-list');
        const buttons = list.querySelectorAll('button');

        expect(buttons.length).toBe(2);
        // Should use flag + country + city, NOT wireguardPort
        expect(buttons[0].textContent).toContain('Germany');
        expect(buttons[0].textContent).toContain('Nuremberg');
        expect(buttons[0].textContent).toContain('🇩🇪');
        expect(buttons[0].textContent).not.toContain('Port');
        expect(buttons[0].textContent).not.toContain('undefined');

        const selectEl = document.getElementById('buy-server-select');
        expect(selectEl.value).toBe('eu-de');

        const labelEl = document.getElementById('buy-server-label');
        expect(labelEl.textContent).toContain('Germany');
    });
});


describe('Phase 1: pollPayment detects lowercase paid', () => {
    beforeEach(() => {
        setupDOM();
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/status') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        wg_status: 'Disconnected', wg_pubkey: '', configs_found: [], version: 'v3.0.0'
                    }),
                    ok: true
                });
            }
            if (url === '/api/servers') {
                return Promise.resolve({
                    json: () => Promise.resolve({ servers: [] }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });
        evalScript();
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('recognizes "paid" (lowercase) status and clears poll', async () => {
        // Ensure the purchase mode view is visible so polling doesn't abort
        window.switchTab('buy');

        // Reset state explicitly
        window.activePaymentHash = 'test-hash-abc';
        window.purchaseMode = 'buy';
        // Ensure no lingering pollInterval
        if (window.pollInterval) clearInterval(window.pollInterval);

        // Show the invoice box so pollPayment can modify it
        const invoiceBox = document.getElementById('invoice-box-buy');
        invoiceBox.classList.remove('hidden');
        invoiceBox.innerHTML = '<p>Waiting...</p>';

        // Mock the status check to return paid (lowercase)
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({ status: 'paid' }),
                ok: true
            })
        );

        await window.pollPayment();

        // After detecting 'paid', the invoice box content should be updated
        // Check that old content is replaced (payment-received UI renders)
        expect(invoiceBox.innerHTML).not.toContain('Waiting...');
        expect(invoiceBox.textContent).toContain('Payment Received');
    });

    test('buy paid flow preserves paymentHash into import claim', async () => {
        window.switchTab('buy');
        window.activePaymentHash = 'buy-hash-123';
        window.purchaseMode = 'buy';
        if (window.pollInterval) clearInterval(window.pollInterval);

        const invoiceBox = document.getElementById('invoice-box-buy');
        invoiceBox.classList.remove('hidden');
        invoiceBox.innerHTML = '<p>Waiting...</p>';

        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/subscription/buy-hash-123') {
                return Promise.resolve({
                    json: () => Promise.resolve({ status: 'paid' }),
                    ok: true
                });
            }
            if (url === '/api/subscription/claim') {
                return Promise.resolve({
                    json: () => Promise.resolve({ success: true }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.pollPayment();

        const proceedBtn = Array.from(invoiceBox.querySelectorAll('button'))
            .find((btn) => btn.textContent.includes('Proceed to Installation'));
        expect(proceedBtn).toBeTruthy();
        proceedBtn.click();

        expect(window.activePaymentHash).toBe('buy-hash-123');
        expect(document.getElementById('view-import').classList.contains('hidden')).toBe(false);

        global.fetch.mockClear();
        await window.claimSubscription('import');

        expect(global.fetch).toHaveBeenCalledWith(
            '/api/subscription/claim',
            expect.objectContaining({
                method: 'POST',
                headers: expect.objectContaining({
                    'Content-Type': 'application/json',
                    'X-TunnelSats-CSRF-Token': 'test-csrf-token'
                }),
                body: JSON.stringify({ paymentHash: 'buy-hash-123', wgPublicKey: '', wgPresharedKey: '', referralCode: null })
            })
        );
    });

    test('claimSubscription treats success payload with informational error field as success', async () => {
        window.activePaymentHash = 'buy-hash-123';

        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/subscription/claim') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        error: 'Deprecation notice: this field is informational only'
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.claimSubscription('import');

        const invoiceBox = document.getElementById('invoice-box-import');
        expect(invoiceBox.textContent).toContain('Installation Complete!');
        expect(invoiceBox.textContent).not.toContain('Provisioning Error');
    });

    test('restart failure keeps install section visible for retry and preserves payment hash', async () => {
        window.activePaymentHash = 'buy-hash-123';
        document.getElementById('pending-install-section').classList.remove('hidden');

        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/subscription/claim') {
                return Promise.resolve({
                    json: () => Promise.resolve({ success: true }),
                    ok: true
                });
            }
            if (url === '/api/local/restart') {
                return Promise.resolve({
                    json: () => Promise.resolve({ error: 'restart failed' }),
                    ok: false
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.claimSubscription('import');

        const invoiceBox = document.getElementById('invoice-box-import');
        const restartBtn = Array.from(invoiceBox.querySelectorAll('button'))
            .find((btn) => btn.textContent.includes('Restart Apps & Tunnel'));
        expect(restartBtn).toBeTruthy();

        restartBtn.click();
        await new Promise(process.nextTick);

        expect(document.getElementById('pending-install-section').classList.contains('hidden')).toBe(false);
        expect(window.activePaymentHash).toBe('buy-hash-123');
    });
});


describe('Phase 1: createSub generates invoice', () => {
    beforeEach(() => {
        setupDOM();
        global.fetch = csrfFetchMock((url, opts) => {
            if (url === '/api/local/status') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        wg_status: 'Disconnected', wg_pubkey: '', configs_found: [], version: 'v3.0.0'
                    }),
                    ok: true
                });
            }
            if (url === '/api/servers') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        servers: [
                            { id: 'eu-de', country: 'Germany', city: 'Nuremberg', flag: '🇩🇪', status: 'online' }
                        ]
                    }),
                    ok: true
                });
            }
            if (url === '/api/subscription/create') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        paymentHash: 'hash-xyz-123',
                        invoice: 'lnbc10u1p3testinvoice',
                        amount_sats: 1000,
                        description: 'TunnelSats VPN - 1 month',
                        expiresAt: '2026-04-01T00:00:00.000Z'
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });
        evalScript();
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('displays invoice and QR after createSub', async () => {
        // Reset state to avoid contamination from other suites
        window.activePaymentHash = null;
        if (window.pollInterval) clearInterval(window.pollInterval);

        // Set server selection
        await window.fetchServers();

        await window.createSub('buy');

        // Invoice box should be visible
        const invoiceBox = document.getElementById('invoice-box-buy');
        expect(invoiceBox.classList.contains('hidden')).toBe(false);

        // Invoice bolt11 field should contain the invoice
        const bolt11 = document.getElementById('invoice-bolt11-buy');
        expect(bolt11.value).toBe('lnbc10u1p3testinvoice');

        // Payment hash should be stored
        expect(window.activePaymentHash).toBe('hash-xyz-123');

        // Button remains disabled while invoice is active to prevent duplicate invoices
        const createBtn = document.getElementById('btn-create-buy');
        expect(createBtn.disabled).toBe(true);
        expect(createBtn.textContent).toBe('Invoice Active...');
    });

    test('surfaces backend errors for createSub', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/status') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        wg_status: 'Disconnected', wg_pubkey: '', configs_found: [], version: 'v3.0.0'
                    }),
                    ok: true
                });
            }
            if (url === '/api/servers') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        servers: [
                            { id: 'eu-de', country: 'Germany', city: 'Nuremberg', flag: '🇩🇪', status: 'online' }
                        ]
                    }),
                    ok: true
                });
            }
            if (url === '/api/subscription/create') {
                return Promise.resolve({
                    json: () => Promise.resolve({ error: 'Upstream unavailable' }),
                    ok: false
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.fetchServers();
        await window.createSub('buy');

        const errEl = document.getElementById('purchase-error-buy');
        expect(errEl).toBeTruthy();
        expect(errEl.textContent).toContain('Upstream unavailable');

        const createBtn = document.getElementById('btn-create-buy');
        expect(createBtn.disabled).toBe(false);
        expect(createBtn.textContent).toBe('Generate Lightning Invoice');
    });

    test('resets active invoice state if post-fetch UI setup throws', async () => {
        if (window.pollInterval) clearInterval(window.pollInterval);
        window.pollInterval = null;
        window.activePaymentHash = null;
        await window.fetchServers();
        jest.spyOn(window, 'renderQR').mockImplementation(() => {
            throw new Error('QR render failed');
        });

        await window.createSub('buy');

        expect(window.activePaymentHash).toBeNull();
        expect(window.pollInterval).toBeFalsy();

        const errEl = document.getElementById('purchase-error-buy');
        expect(errEl).toBeTruthy();
        expect(errEl.textContent).toContain('QR render failed');

        const createBtn = document.getElementById('btn-create-buy');
        expect(createBtn.disabled).toBe(false);
        expect(createBtn.textContent).toBe('Generate Lightning Invoice');
    });

    test('does not clear pre-existing poll interval if setup fails before creating new interval', async () => {
        await window.fetchServers();
        const clearSpy = jest.spyOn(window, 'clearInterval');

        window.activePaymentHash = 'existing-hash';
        window.purchaseMode = 'renew';
        window.pollInterval = 98765;

        jest.spyOn(window, 'renderQR').mockImplementation(() => {
            throw new Error('QR render failed');
        });

        await window.createSub('buy');

        expect(clearSpy).not.toHaveBeenCalledWith(98765);
        expect(window.pollInterval).toBe(98765);
        expect(window.activePaymentHash).toBe('existing-hash');
        expect(window.purchaseMode).toBe('renew');
    });

    test('rolls back mode state when setup fails even if payment hash is reused', async () => {
        await window.fetchServers();

        // Existing renew invoice is active before creating a buy invoice.
        window.activePaymentHash = 'hash-xyz-123';
        window.purchaseMode = 'renew';

        jest.spyOn(window, 'renderQR').mockImplementation(() => {
            throw new Error('QR render failed');
        });

        await window.createSub('buy');

        // Existing active invoice context must remain unchanged.
        expect(window.activePaymentHash).toBe('hash-xyz-123');
        expect(window.purchaseMode).toBe('renew');

        // Buy button must stay usable because buy has no active invoice.
        const buyBtn = document.getElementById('btn-create-buy');
        expect(buyBtn.disabled).toBe(false);
        expect(buyBtn.textContent).toBe('Generate Lightning Invoice');
    });
});

describe('Phase 2: Renew Flow', () => {
    beforeEach(() => {
        setupDOM();
        global.fetch = csrfFetchMock((url, options) => {
            if (url === '/api/local/meta') {
                return Promise.resolve({
                    json: () => Promise.resolve({ serverId: 'ch-zrh', wgPublicKey: 'pubkey789' }),
                    ok: true
                });
            }
            if (url === '/api/subscription/renew') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        paymentHash: 'renew-hash-123',
                        invoice: 'lnbcrenewtest',
                        amount_sats: 500
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });
        evalScript();
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('switchTab to renew auto-fills pubkey and server', async () => {
        window.switchTab('renew');
        // Wait for microtasks to finish so fetch callback resolves
        await new Promise(process.nextTick); 
        
        expect(document.getElementById('renew-server').value).toBe('ch-zrh');
        expect(document.getElementById('renew-pubkey').value).toBe('pubkey789');
    });

    test('createSub renew displays invoice and qr', async () => {
        window.activePaymentHash = null;
        if (window.pollInterval) clearInterval(window.pollInterval);

        // Pre-fill the form by simulating a tab switch so validation passes
        window.switchTab('renew');
        await new Promise(process.nextTick);

        // trigger the renew payload
        await window.createSub('renew');

        const invoiceBox = document.getElementById('invoice-box-renew');
        expect(invoiceBox.classList.contains('hidden')).toBe(false);
        const bolt11 = document.getElementById('invoice-bolt11-renew');
        expect(bolt11.value).toBe('lnbcrenewtest');
        expect(window.activePaymentHash).toBe('renew-hash-123');
    });

    test('renew failure does not lock button when only buy invoice is active', async () => {
        // Existing buy invoice is active in global state.
        window.activePaymentHash = 'buy-hash-123';
        window.purchaseMode = 'buy';

        // Load renew metadata so createSub('renew') can proceed.
        window.switchTab('renew');
        await new Promise(process.nextTick);

        // Force renew API failure response.
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/meta') {
                return Promise.resolve({
                    json: () => Promise.resolve({ serverId: 'ch-zrh', wgPublicKey: 'pubkey789' }),
                    ok: true
                });
            }
            if (url === '/api/subscription/renew') {
                return Promise.resolve({
                    json: () => Promise.resolve({ error: 'Renew endpoint unavailable' }),
                    ok: false
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.createSub('renew');

        // Renew button must remain usable after failed renew attempt.
        const renewBtn = document.getElementById('btn-create-renew');
        expect(renewBtn.disabled).toBe(false);
        expect(renewBtn.textContent).toBe('Generate Renewal Invoice');

        // Existing buy invoice state remains intact and uncorrupted.
        expect(window.activePaymentHash).toBe('buy-hash-123');
        expect(window.purchaseMode).toBe('buy');

        const errEl = document.getElementById('purchase-error-renew');
        expect(errEl).toBeTruthy();
        expect(errEl.textContent).toContain('Renew endpoint unavailable');
    });
});

describe('Phase 3a: Import Config', () => {
    beforeEach(() => {
        setupDOM();
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/status') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        wg_status: 'Disconnected', wg_pubkey: '', configs_found: [], version: 'v3.0.0'
                    }),
                    ok: true
                });
            }
            if (url === '/api/servers') {
                return Promise.resolve({
                    json: () => Promise.resolve({ servers: [] }),
                    ok: true
                });
            }
            if (url === '/api/local/upload-config') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        message: 'Configuration saved and parsed.',
                        meta: { serverId: 'de2' }
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });
        evalScript();
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('pre-validation rejects empty import payload or config missing [Peer] block', async () => {
        document.getElementById('config-text').value = '   ';
        document.getElementById('txt-configs').textContent = 'None Detected';
        global.fetch.mockClear();

        await window.importConfig();

        expect(document.getElementById('import-msg').textContent).toContain('Please paste a WireGuard config');
        expect(global.fetch).not.toHaveBeenCalled();

        document.getElementById('config-text').value = '[Interface]\nPrivateKey = abc\n';
        global.fetch.mockClear();

        await window.importConfig();

        expect(document.getElementById('import-msg').textContent).toContain('Missing [Interface] or [Peer] block');
        expect(global.fetch).not.toHaveBeenCalled();
    });

    test('import sends JSON payload and renders success message', async () => {
        const config = '[Interface]\nPrivateKey = abc\n\n[Peer]\nPublicKey = def\nEndpoint = de2.tunnelsats.com:51820\n';
        const expectedConfig = config.trim();
        document.getElementById('config-text').value = config;
        document.getElementById('txt-configs').textContent = 'None Detected';
        global.fetch.mockClear();

        await window.importConfig();

        expect(global.fetch).toHaveBeenCalledWith(
            '/api/local/upload-config',
            expect.objectContaining({
                method: 'POST',
                headers: expect.objectContaining({
                    'Content-Type': 'application/json',
                    'X-TunnelSats-CSRF-Token': 'test-csrf-token'
                }),
                body: JSON.stringify({ config: expectedConfig })
            })
        );
        const msg = document.getElementById('import-msg').textContent;
        expect(msg).toContain('Configuration saved and parsed.');
    });

    test('existing config cancel keeps import local and does not call backend', async () => {
        const config = '[Interface]\nPrivateKey = abc\n\n[Peer]\nPublicKey = def\n';
        document.getElementById('config-text').value = config;
        document.getElementById('txt-configs').textContent = 'tunnelsats.conf';
        global.fetch.mockClear();

        const importPromise = window.importConfig();
        const modal = document.getElementById('import-overwrite-modal');
        expect(modal).toBeTruthy();

        const cancelBtn = Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'Cancel');
        cancelBtn.click();
        await importPromise;

        expect(document.getElementById('import-overwrite-modal')).toBeNull();
        expect(global.fetch).not.toHaveBeenCalled();
        expect(document.getElementById('import-msg').textContent).toContain('Import cancelled.');
    });

    test('existing config confirm proceeds with upload request', async () => {
        const config = '[Interface]\nPrivateKey = abc\n\n[Peer]\nPublicKey = def\nEndpoint = de2.tunnelsats.com:51820\n';
        const expectedConfig = config.trim();
        document.getElementById('config-text').value = config;
        document.getElementById('txt-configs').textContent = 'tunnelsats.conf';
        global.fetch.mockClear();

        const importPromise = window.importConfig();
        const modal = document.getElementById('import-overwrite-modal');
        expect(modal).toBeTruthy();

        const confirmBtn = Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'Import Anyway');
        confirmBtn.click();
        await importPromise;

        expect(document.getElementById('import-overwrite-modal')).toBeNull();
        expect(global.fetch).toHaveBeenCalledWith(
            '/api/local/upload-config',
            expect.objectContaining({
                method: 'POST',
                headers: expect.objectContaining({
                    'Content-Type': 'application/json',
                    'X-TunnelSats-CSRF-Token': 'test-csrf-token'
                }),
                body: JSON.stringify({ config: expectedConfig })
            })
        );
    });

    test('import renders backend error message', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/upload-config') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: false,
                        error: 'Invalid WireGuard configuration format. Missing [Interface] or [Peer] block.'
                    }),
                    ok: false
                });
            }
            return Promise.resolve({
                json: () => Promise.resolve({
                    wg_status: 'Disconnected', wg_pubkey: '', configs_found: [], version: 'v3.0.0', servers: []
                }),
                ok: true
            });
        });

        const config = '[Interface]\nPrivateKey = abc\n\n[Peer]\nPublicKey = def\n';
        document.getElementById('config-text').value = config;
        document.getElementById('txt-configs').textContent = 'None Detected';

        await window.importConfig();

        const msg = document.getElementById('import-msg').textContent;
        expect(msg).toContain('Invalid WireGuard configuration format');
    });
});

describe('Phase 3b: Install Config', () => {
    beforeEach(() => {
        setupDOM();
        global.fetch = csrfFetchMock((url, opts) => {
            if (url === '/api/local/configure-node') {
                const payload = opts && opts.body ? JSON.parse(opts.body) : {};
                if (payload.nodeType === 'cln') {
                    return Promise.resolve({
                        json: () => Promise.resolve({
                            success: true,
                            lnd: false,
                            cln: true,
                            port: 35825,
                            dns: 'de2.tunnelsats.com'
                        }),
                        ok: true
                    });
                }
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        lnd: true,
                        cln: false,
                        port: 35825,
                        dns: 'de2.tunnelsats.com'
                    }),
                    ok: true
                });
            }
            if (url === '/api/local/restore-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        lnd: true,
                        cln: true,
                        lnd_changed: true,
                        cln_changed: false
                    }),
                    ok: true
                });
            }
            return Promise.resolve({
                json: () => Promise.resolve({
                    wg_status: 'Disconnected',
                    wg_pubkey: '',
                    configs_found: [],
                    version: 'v3.0.0',
                    target_impl: 'lnd',
                    servers: []
                }),
                ok: true
            });
        });
        evalScript();
        // Mock the restart confirmation modal to always confirm by default
        window.confirmRestartModal = jest.fn().mockResolvedValue(true);
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('setNodeType updates selected node type state and configureNode posts cln payload', async () => {
        window.setNodeType('cln');
        expect(document.getElementById('node-type-selected').value).toBe('cln');
        expect(document.getElementById('node-type-cln').className).toContain('bg-tsyellow');
        expect(document.getElementById('node-type-lnd').className).not.toContain('bg-tsyellow');

        await window.configureNode();

        expect(window.confirmRestartModal).toHaveBeenCalledWith('cln');
        expect(global.fetch).toHaveBeenCalledWith(
            '/api/local/configure-node',
            expect.objectContaining({
                method: 'POST',
                headers: expect.objectContaining({
                    'Content-Type': 'application/json',
                    'X-TunnelSats-CSRF-Token': 'test-csrf-token'
                }),
                body: JSON.stringify({ nodeType: 'cln' })
            })
        );
    });

    test('configureNode posts selected lnd nodeType and renders success', async () => {
        window.setNodeType('lnd');
        await window.configureNode();

        expect(window.confirmRestartModal).toHaveBeenCalledWith('lnd');
        expect(global.fetch).toHaveBeenCalledWith(
            '/api/local/configure-node',
            expect.objectContaining({
                method: 'POST',
                headers: expect.objectContaining({
                    'Content-Type': 'application/json',
                    'X-TunnelSats-CSRF-Token': 'test-csrf-token'
                }),
                body: JSON.stringify({ nodeType: 'lnd' })
            })
        );
        expect(document.getElementById('configure-node-msg').textContent).toContain('de2.tunnelsats.com:35825');
    });

    test('configureNode requires explicit confirmation before disabling conflicting announcements', async () => {
        const diagnostics = [{ kind: 'real-ip', line: 'externalip=198.51.100.10:9735' }, { kind: 'auto-discovery', line: 'nat=true' }];
        const endpointFetch = jest.fn()
            .mockResolvedValueOnce({
                status: 409,
                ok: false,
                json: () => Promise.resolve({
                    success: false,
                    requires_confirmation: true,
                    conflicts: ['externalip=198.51.100.10:9735', 'nat=true'],
                    diagnostics
                })
            })
            .mockResolvedValueOnce({
                status: 200,
                ok: true,
                json: () => Promise.resolve({
                    success: true,
                    lnd: true,
                    port: 35825,
                    dns: 'de2.tunnelsats.com'
                })
            })
            .mockResolvedValue({ ok: true, json: () => Promise.resolve({}) });
        global.fetch = csrfFetchMock((...args) => endpointFetch(...args));
        window.confirmAnnouncementChanges = jest.fn().mockResolvedValue({
            confirmed: true,
            retainTorAnnouncements: true
        });

        await window.configureNode();

        expect(window.confirmAnnouncementChanges).toHaveBeenCalledWith('lnd', [
            'externalip=198.51.100.10:9735',
            'nat=true'
        ], diagnostics);
        expect(endpointFetch.mock.calls[1][0]).toBe('/api/local/configure-node');
        expect(JSON.parse(endpointFetch.mock.calls[1][1].body)).toEqual({
            nodeType: 'lnd',
            confirmAddressChanges: true,
            retainTorAnnouncements: true
        });
    });

    test('configureNode handles HTML error pages gracefully without throwing syntax error', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/configure-node') {
                return Promise.resolve({
                    ok: false,
                    status: 500,
                    headers: { get: (h) => (h.toLowerCase() === 'content-type' ? 'text/html; charset=utf-8' : null) },
                    text: () => Promise.resolve('<!DOCTYPE html><html><body>Internal Server Error</body></html>')
                });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });

        window.setNodeType('lnd');
        await window.configureNode();

        const msg = document.getElementById('configure-node-msg').textContent;
        expect(msg).toContain('Server error (HTTP 500)');
        expect(msg).not.toContain('Unexpected token');
    });

    test('restoreNode calls backend and renders result summary', async () => {
        await window.restoreNode();

        expect(window.confirmRestartModal).toHaveBeenCalledWith('Lightning');
        expect(global.fetch).toHaveBeenCalledWith(
            '/api/local/restore-node',
            expect.objectContaining({ method: 'POST' })
        );
        const msg = document.getElementById('restore-node-msg').textContent;
        expect(msg).toContain('LND');
        expect(msg).toContain('CLN');
    });

    test('restoreNode rejects an HTML response even when its HTTP status is 200', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/restore-node') {
                return Promise.resolve({
                    ok: true,
                    status: 200,
                    headers: { get: (h) => (h.toLowerCase() === 'content-type' ? 'text/html; charset=utf-8' : null) },
                    text: () => Promise.resolve('<!DOCTYPE html><html><body>Proxy login page</body></html>')
                });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });

        await window.restoreNode();

        const msg = document.getElementById('restore-node-msg').textContent;
        expect(msg).toContain('Server error (HTTP 200)');
        expect(msg).not.toContain('Restore complete');
    });

    test('restoreNode reports missing configs clearly', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/restore-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        lnd: false,
                        cln: false,
                        lnd_changed: false,
                        cln_changed: false
                    }),
                    ok: true
                });
            }
            return Promise.resolve({
                json: () => Promise.resolve({
                    wg_status: 'Disconnected',
                    wg_pubkey: '',
                    configs_found: [],
                    version: 'v3.0.0',
                    target_impl: 'lnd',
                    servers: []
                }),
                ok: true
            });
        });

        await window.restoreNode();

        const msg = document.getElementById('restore-node-msg').textContent;
        expect(msg).toContain('LND: config not found');
        expect(msg).toContain('CLN: config not found');
    });

    test('configureNode handles manual_mode and renders instructions modal', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/configure-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        manual_mode: true,
                        node_type: 'lnd',
                        config_path: '/path/to/lnd.conf',
                        config_lines: ['externalhosts=de2.tunnelsats.com:35825', 'nat=false'],
                        cleanup_lines: ['externalip=', 'nat=true'],
                        gossip_command: 'docker exec lnd lncli peers updatenodeannouncement --address_remove=<your-old-ip>:9735',
                        historical_warning: 'Historical collectors may retain old addresses.'
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.configureNode();

        const modal = document.getElementById('manual-config-modal');
        expect(modal).toBeTruthy();
        expect(modal.textContent).toContain('Manual Setup Required');
        expect(modal.textContent).toContain('/path/to/lnd.conf');
        expect(modal.textContent).toContain('externalhosts=de2.tunnelsats.com:35825\nnat=false');
        expect(modal.textContent).toContain('externalip=');
        expect(modal.textContent).toContain('updatenodeannouncement');
        expect(modal.textContent).toContain('Historical collectors');

        // Close modal
        const doneBtn = Array.from(modal.querySelectorAll('button')).find(btn => btn.textContent === 'Done');
        doneBtn.click();
        await new Promise(resolve => setTimeout(resolve, 350));
        expect(document.getElementById('manual-config-modal')).toBeNull();
    });

    test('restoreNode handles manual_mode and renders manual restore modal', async () => {
        const restoreBodies = [];
        global.fetch = csrfFetchMock((url, options) => {
            if (url === '/api/local/restore-node') {
                const body = options && options.body ? JSON.parse(options.body) : {};
                restoreBodies.push(body);
                if (body.confirmManualRestore) {
                    return Promise.resolve({
                        json: () => Promise.resolve({
                            success: true,
                            manual_mode: true,
                            restore: true,
                            requires_confirmation: false,
                            decommissioned: true,
                            targets: []
                        }),
                        ok: true
                    });
                }
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        manual_mode: true,
                        restore: true,
                        requires_confirmation: true,
                        decommissioned: false,
                        targets: [
                            {
                                node_type: 'lnd',
                                config_path: '/path/to/lnd.conf',
                                config_lines: ['remove1', 'remove2']
                            }
                        ]
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.restoreNode();

        expect(restoreBodies).toEqual([{}]);
        const modal = document.getElementById('manual-restore-modal');
        expect(modal).toBeTruthy();
        expect(modal.textContent).toContain('Manual Restore Required');
        expect(modal.textContent).toContain('/path/to/lnd.conf');
        expect(modal.textContent).toContain('remove1');

        // Confirm manual restore and close modal
        const doneBtn = Array.from(modal.querySelectorAll('button')).find(btn => btn.textContent === 'Done');
        doneBtn.click();
        await new Promise(resolve => setTimeout(resolve, 350));
        expect(document.getElementById('manual-restore-modal')).toBeNull();
        expect(restoreBodies).toEqual([{}, { confirmManualRestore: true }]);
    });

    test('restoreNode handles manual_mode with empty targets gracefully', async () => {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/restore-node') {
                return Promise.resolve({
                    json: () => Promise.resolve({
                        success: true,
                        manual_mode: true,
                        restore: true,
                        targets: []
                    }),
                    ok: true
                });
            }
            return Promise.resolve({ json: () => Promise.resolve({}), ok: true });
        });

        await window.restoreNode();

        const modal = document.getElementById('manual-restore-modal');
        expect(modal).toBeNull();
        const msg = document.getElementById('restore-node-msg');
        expect(msg.textContent).toContain('No active Lightning nodes detected for manual restore.');
    });

// Removed pollReconcileStatus tests
});

describe('NWC Auto-Renew Features', () => {
    beforeEach(() => {
        setupDOM();
        evalScript();
        // Mock clipboard API
        Object.defineProperty(navigator, 'clipboard', {
            value: {
                writeText: jest.fn().mockImplementation(() => Promise.resolve()),
            },
            configurable: true
        });
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('fetchStatus updates NWC IP suffix element', async () => {
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({
                    wg_status: 'Connected',
                    vpn_internal_ip: '10.9.0.100',
                    configs_found: [],
                    target_container: 'lnd'
                }),
                ok: true
            })
        );

        await window.fetchStatus();
        expect(document.getElementById('renew-ip-suffix').textContent).toBe('.100');
    });

    test('copy buttons trigger clipboard API with correct values', async () => {
        const writeTextSpy = jest.spyOn(navigator.clipboard, 'writeText');
        
        // Mock public key
        document.getElementById('renew-pubkey').value = 'test-pubkey-abc';
        document.getElementById('btn-copy-pubkey').click();
        expect(writeTextSpy).toHaveBeenCalledWith('test-pubkey-abc');

        // Mock IP suffix
        document.getElementById('renew-ip-suffix').textContent = '.100';
        document.getElementById('btn-copy-ip').click();
        expect(writeTextSpy).toHaveBeenCalledWith('100');
    });

    test('NWC promo card links to correct FAQ', () => {
        const promoLink = document.querySelector('a[href*="nwc-renewals-work"]');
        expect(promoLink).toBeTruthy();
        expect(promoLink.getAttribute('target')).toBe('_blank');
    });
});

describe('Subscription Renewal Fixes', () => {
    beforeEach(() => {
        setupDOM();
        global.fetch = csrfFetchMock(() =>
            Promise.resolve({
                json: () => Promise.resolve({ 
                    status: 'paid', 
                    subscription: { expiresAt: '2027-04-10T12:00:00Z' },
                    wg_status: 'Connected',
                    configs_found: [],
                    version: 'v3.0.0'
                }),
                ok: true
            })
        );
        evalScript();
    });

    afterEach(() => { jest.restoreAllMocks(); });

    test('switchTab("dashboard") triggers fetchStatus', () => {
        const fetchStatusSpy = jest.spyOn(window, 'fetchStatus');
        window.switchTab('dashboard');
        expect(fetchStatusSpy).toHaveBeenCalled();
    });

    test('switchTab("dashboard") clears polling before fetchStatus', () => {
        const clearSpy = jest.spyOn(window, 'clearInterval').mockImplementation(() => {});
        const fetchStatusSpy = jest.spyOn(window, 'fetchStatus').mockImplementation(() => Promise.resolve());
        window.pollInterval = 12345;

        window.switchTab('dashboard');

        expect(clearSpy).toHaveBeenCalledWith(12345);
        expect(window.pollInterval).toBeNull();
        expect(clearSpy.mock.invocationCallOrder[0]).toBeLessThan(fetchStatusSpy.mock.invocationCallOrder[0]);
    });

    test('pollPayment for renew triggers fetchStatus on success', async () => {
        const fetchStatusSpy = jest.spyOn(window, 'fetchStatus');
        window.activePaymentHash = 'renew-hash-123';
        window.purchaseMode = 'renew';
        
        const invoiceBox = document.getElementById('invoice-box-renew');
        invoiceBox.classList.remove('hidden');
        
        await window.pollPayment();
        
        expect(fetchStatusSpy).toHaveBeenCalled();
        expect(invoiceBox.textContent).toContain('Renewal Successful');
    });
});

// --- Issue #170: actionable diagnostics -------------------------------------------------

describe('Issue #170: actionable status diagnostics', () => {
    const EXPECTED = 'us3.tunnelsats.com:23217';
    const LND_CONF = '/home/umbrel/umbrel/app-data/lightning/data/lnd/lnd.conf';
    const WITHDRAW = 'sudo docker exec lightning_lnd_1 lncli peers updatenodeannouncement --address_remove=178.156.167.202:9735';

    function diag(fields) {
        return {
            impl: 'lnd', kind: 'real-ip', source: 'config_file', setting: null, value: null,
            line: null, line_number: null, address: null, port_defaulted: false,
            expected: EXPECTED, expected_line: `externalhosts=${EXPECTED}`, config_path: LND_CONF,
            withdraw_command: null, detail: null, ...fields
        };
    }

    function blockedStatus(overrides) {
        return {
            vpn_active: true, lnd_detected: true, cln_detected: false, lnd_routing_active: true,
            cln_routing_active: false, wg_status: 'Connected', target_impl: 'lnd', configs_found: [],
            server_domain: 'us3.tunnelsats.com', vpn_port: '23217', rules_synced: false,
            announcement_help: {
                impl: 'lnd', mode: 'secure', config_path: LND_CONF, expected: EXPECTED,
                expected_line: `externalhosts=${EXPECTED}`,
                verify_command: 'sudo docker exec lightning_lnd_1 lncli getinfo',
                container_lookup_command: "sudo docker ps --format '{{.Names}}' | grep -iE 'lnd|lightning|tunnelsats'",
                config_grep_command: `sudo grep -nE '^[[:space:]]*(externalip|externalhosts|nat)[[:space:]]*=' ${LND_CONF}`,
                logs_commands: ['sudo docker compose -f /home/umbrel/umbrel/app-data/tunnelsats/docker-compose.yml logs --tail 100 tunnelsats-daemon']
            },
            ...overrides
        };
    }

    const SECURE_WRONG_PORT = blockedStatus({
        secure_mode: true,
        announcement_verification_source: 'config_file',
        last_error: 'Conflicting node announcement setting detected in node configuration.',
        last_error_code: 'announcement_conflict',
        announcement_diagnostics: [diag({
            kind: 'wrong-port', setting: 'externalip', value: '178.156.167.202',
            line: 'externalip=178.156.167.202', line_number: 4,
            address: '178.156.167.202:9735', port_defaulted: true, withdraw_command: WITHDRAW
        })]
    });

    function mockStatus(...payloads) {
        let call = 0;
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/status') {
                const payload = payloads[Math.min(call, payloads.length - 1)];
                call += 1;
                if (payload && payload.__response) return Promise.resolve(payload.__response);
                return Promise.resolve({ ok: true, json: () => Promise.resolve(payload) });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });
        return () => call;
    }

    const flush = () => new Promise((resolve) => setTimeout(resolve, 20));

    beforeEach(() => {
        setupDOM();
        mockStatus({ vpn_active: true, lnd_detected: true, rules_synced: true, last_error: null });
        evalScript();
        Object.defineProperty(navigator, 'clipboard', {
            value: { writeText: jest.fn().mockImplementation(() => Promise.resolve()) },
            configurable: true
        });
    });

    afterEach(() => {
        jest.useRealTimers();
        jest.restoreAllMocks();
    });

    test('Secure Mode names the offending setting, its class, the source and the fix', async () => {
        mockStatus(SECURE_WRONG_PORT);
        await window.fetchStatus();

        expect(document.getElementById('badge-routing').textContent).toBe('Action Needed');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Dataplane Blocked');
        expect(document.getElementById('txt-routing-error').classList.contains('hidden')).toBe(true);

        const panel = document.getElementById('announcement-diagnostics-panel');
        expect(panel).toBeTruthy();
        expect(document.getElementById('routing-diagnostics').classList.contains('hidden')).toBe(false);
        const card = panel.querySelector('.ts-diag-card');
        expect(card.dataset.kind).toBe('wrong-port');
        expect(card.dataset.source).toBe('config_file');
        expect(card.textContent).toContain('TunnelSats server, wrong port');
        expect(card.textContent).toContain('lnd.conf, line 4');
        expect(card.querySelector('.ts-diag-line').textContent).toBe('externalip=178.156.167.202');
        expect(card.textContent).toContain('178.156.167.202:9735');
        expect(card.textContent).toContain('the default, because no port is set');
        expect(card.textContent).toContain('23217');
        expect(card.textContent).toContain(LND_CONF);
        expect(card.textContent).toContain(`externalhosts=${EXPECTED}`);
        expect(card.textContent).toContain('# externalip=178.156.167.202');
        expect(card.textContent).toContain('Lightning Node');
        expect(card.querySelector('.ts-command-text').textContent).toBe(WITHDRAW);

        expect(panel.textContent).toContain('Secure Mode');
        expect(panel.textContent).toContain(`Expected announcement: ${EXPECTED}`);
        expect(document.getElementById('btn-recheck-status').textContent).toBe('Re-check now');
        const fix = document.getElementById('btn-goto-instructions');
        expect(fix.textContent).toBe('Show step-by-step fix');
        expect(fix.dataset.impl).toBe('lnd');
        expect(panel.querySelector('a[data-scroll-to="faq-8"]')).toBeTruthy();
        expect(panel.querySelector('details').textContent).toContain("docker ps --format '{{.Names}}'");
    });

    test('copy buttons copy the exact remediation command', async () => {
        mockStatus(SECURE_WRONG_PORT);
        await window.fetchStatus();
        const writeText = jest.spyOn(navigator.clipboard, 'writeText');
        const block = document.querySelector('.ts-diag-card .ts-command');
        block.querySelector('button').click();
        expect(writeText).toHaveBeenCalledWith(WITHDRAW);
    });

    test('standard mode offers Fix automatically for live gossip leftovers', async () => {
        mockStatus(blockedStatus({
            secure_mode: false,
            announcement_verification_source: 'live_gossip',
            last_error: 'Lightning node gossip announcements have not been verified free of conflicting clearnet addresses.',
            last_error_code: 'announcement_unverified',
            announcement_diagnostics: [
                diag({ source: 'live_gossip', value: '203.0.113.5:9735', address: '203.0.113.5:9735', withdraw_command: 'sudo docker exec lightning_lnd_1 lncli peers updatenodeannouncement --address_remove=203.0.113.5:9735' }),
                diag({ kind: 'missing-endpoint', source: 'live_gossip' })
            ]
        }));
        await window.fetchStatus();

        const cards = document.querySelectorAll('.ts-diag-card');
        expect(cards).toHaveLength(2);
        expect(cards[0].dataset.source).toBe('live_gossip');
        expect(cards[0].textContent).toContain('Live gossip');
        expect(cards[0].textContent).toContain('still announces');
        expect(cards[0].textContent).toContain('retries the automatic withdrawal');
        expect(cards[1].dataset.kind).toBe('missing-endpoint');
        expect(document.getElementById('btn-goto-instructions').textContent).toBe('Fix automatically');
        expect(document.getElementById('announcement-diagnostics-panel').textContent).toContain('Fix automatically');
    });

    test('a node that is still starting shows Verifying instead of a privacy failure', async () => {
        mockStatus(blockedStatus({
            secure_mode: false,
            last_error: 'Lightning node gossip announcements have not been verified free of conflicting clearnet addresses.',
            last_error_code: 'announcement_unverified',
            announcement_diagnostics: [diag({ kind: 'verification-pending', source: 'live_gossip', detail: 'lnd_initializing' })]
        }));
        await window.fetchStatus();

        expect(document.getElementById('badge-routing').textContent).toBe('Verifying');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Waiting for Lightning Node');
        expect(document.getElementById('btn-goto-instructions')).toBeNull();
        expect(document.getElementById('announcement-diagnostics-panel').textContent).toContain('waiting for its wallet to be unlocked');
    });

    test('config values are rendered as text, never as HTML', async () => {
        const hostile = 'externalip=<img src=x onerror="window.__pwned=true">';
        mockStatus({
            ...SECURE_WRONG_PORT,
            announcement_diagnostics: [diag({ setting: 'externalip', value: '<img src=x>', line: hostile, line_number: 2 })]
        });
        await window.fetchStatus();

        const panel = document.getElementById('announcement-diagnostics-panel');
        expect(panel.querySelector('img')).toBeNull();
        expect(panel.textContent).toContain(hostile);
        expect(window.__pwned).toBeUndefined();
    });

    test('Re-check now fetches the status again and clears the panel once fixed', async () => {
        const calls = mockStatus(SECURE_WRONG_PORT, {
            vpn_active: true, lnd_detected: true, lnd_routing_active: true, target_impl: 'lnd',
            secure_mode: true, rules_synced: true, last_error: null, last_error_code: null,
            announcement_diagnostics: [], announcement_verified: true, announcement_verification_source: 'config_file'
        });
        await window.fetchStatus();
        expect(calls()).toBe(1);

        document.getElementById('btn-recheck-status').click();
        await flush();

        expect(calls()).toBe(2);
        expect(document.getElementById('announcement-diagnostics-panel')).toBeNull();
        expect(document.getElementById('routing-diagnostics').classList.contains('hidden')).toBe(true);
        expect(document.getElementById('txt-routing-status').textContent).toBe('Node Routing Secured');
        expect(document.getElementById('toast-container').textContent).toContain('All checks passed');
    });

    const CLN_CONFLICT = {
        impl: 'cln', kind: 'real-ip', setting: 'announce-addr', value: '203.0.113.5',
        line: 'announce-addr=203.0.113.5', line_number: 1, address: '203.0.113.5:9735', port_defaulted: true,
        expected_line: `announce-addr=${EXPECTED}`, config_path: '/home/umbrel/umbrel/app-data/core-lightning/data/lightningd/bitcoin/config'
    };

    test('the fix button opens the configure flow for the protected implementation', async () => {
        jest.useFakeTimers();
        mockStatus({ ...SECURE_WRONG_PORT, target_impl: 'cln', announcement_diagnostics: [diag(CLN_CONFLICT)] });
        await window.fetchStatus();
        window.configureNode = jest.fn();

        const fix = document.getElementById('btn-goto-instructions');
        expect(fix.dataset.impl).toBe('cln');
        expect(fix.textContent).toBe('Show step-by-step fix');
        fix.click();
        jest.advanceTimersByTime(150);

        expect(document.getElementById('node-type-selected').value).toBe('cln');
        expect(document.getElementById('view-import').classList.contains('hidden')).toBe(false);
        expect(window.configureNode).toHaveBeenCalledTimes(1);
    });

    test('a conflict in the unprotected node never offers an action that would switch the protected target', async () => {
        mockStatus({ ...SECURE_WRONG_PORT, secure_mode: false, target_impl: 'lnd', announcement_diagnostics: [diag(CLN_CONFLICT)] });
        await window.fetchStatus();

        expect(document.getElementById('btn-goto-instructions')).toBeNull();
        const panel = document.getElementById('announcement-diagnostics-panel');
        expect(panel.textContent).toContain('not protecting right now (it protects LND)');
        const card = panel.querySelector('.ts-diag-card');
        expect(card.dataset.otherNode).toBe('true');
        expect(card.textContent).toContain('TunnelSats is protecting LND, so its buttons never change Core Lightning settings');
        expect(card.textContent).toContain('# announce-addr=203.0.113.5');
        expect(card.textContent).toContain(`Make sure this line exists exactly once: announce-addr=${EXPECTED}`);
        expect(card.textContent).toContain('restart the Core Lightning app');
    });

    test('conflicts in both nodes label the fix button with the node it changes', async () => {
        mockStatus({
            ...SECURE_WRONG_PORT,
            secure_mode: false,
            target_impl: 'lnd',
            announcement_diagnostics: [...SECURE_WRONG_PORT.announcement_diagnostics, diag(CLN_CONFLICT)]
        });
        await window.fetchStatus();

        const fix = document.getElementById('btn-goto-instructions');
        expect(fix.textContent).toBe('Fix automatically (LND)');
        expect(fix.dataset.impl).toBe('lnd');
        const cards = document.querySelectorAll('.ts-diag-card');
        expect(cards[0].dataset.otherNode).toBeUndefined();
        expect(cards[1].dataset.otherNode).toBe('true');
    });

    test('k3s shows manual guidance instead of an automatic fix that cannot complete there', async () => {
        mockStatus({ ...SECURE_WRONG_PORT, secure_mode: false, dataplane_mode: 'k3s', target_impl: 'lnd' });
        await window.fetchStatus();

        expect(document.getElementById('btn-goto-instructions')).toBeNull();
        expect(document.getElementById('btn-recheck-status')).toBeTruthy();
        const panel = document.getElementById('announcement-diagnostics-panel');
        expect(panel.textContent).toContain('k3s: TunnelSats checks your node config file');
        expect(panel.textContent).not.toContain('Fix automatically');
        expect(panel.querySelector('.ts-diag-card').textContent).toContain('restart the LND pod');
    });

    test('a new install without a subscription gets a friendly hint and a shortcut', async () => {
        mockStatus({
            vpn_active: false, lnd_detected: true, wg_status: 'Disconnected', target_impl: 'lnd',
            rules_synced: false, last_error: 'No WireGuard config found in /data', last_error_code: 'no_wireguard_config',
            announcement_diagnostics: []
        });
        await window.fetchStatus();

        expect(document.getElementById('txt-routing-status').textContent).toBe('No Subscription Installed');
        expect(document.getElementById('txt-routing-error').textContent).toBe('No WireGuard config found in /data');
        const help = document.getElementById('status-help-panel');
        expect(help.dataset.code).toBe('no_wireguard_config');
        expect(help.textContent).toContain('Subscribe / Import');
        document.getElementById('btn-open-subscribe').click();
        expect(document.getElementById('view-buy').classList.contains('hidden')).toBe(false);
    });

    test('standby install without a subscription reassures that clearnet networking is untouched', async () => {
        mockStatus({
            vpn_active: false, lnd_detected: true, wg_status: 'Disconnected', target_impl: 'lnd',
            rules_synced: false, kill_switch_armed: false,
            last_error: 'No WireGuard config found in /data', last_error_code: 'no_wireguard_config',
            announcement_diagnostics: []
        });
        await window.fetchStatus();

        expect(document.getElementById('txt-routing-status').textContent).toBe('No Subscription Installed');
        const help = document.getElementById('status-help-panel');
        expect(help.dataset.code).toBe('no_wireguard_config');
        expect(help.textContent).toContain('Subscribe / Import');
        expect(help.textContent).toContain('clearnet networking remains untouched');
        expect(document.getElementById('btn-open-subscribe')).toBeTruthy();
    });

    test('armed install missing its config does not claim clearnet networking is untouched', async () => {
        mockStatus({
            vpn_active: false, lnd_detected: true, wg_status: 'Disconnected', target_impl: 'lnd',
            rules_synced: false, kill_switch_armed: true,
            last_error: 'No WireGuard config found in /data', last_error_code: 'no_wireguard_config',
            announcement_diagnostics: []
        });
        await window.fetchStatus();

        const help = document.getElementById('status-help-panel');
        expect(help.dataset.code).toBe('no_wireguard_config');
        expect(help.textContent).toContain('Subscribe / Import');
        expect(help.textContent).not.toContain('clearnet networking remains untouched');
    });

    function waitingStatus(targetImpl, error) {
        return {
            vpn_active: true, wg_status: 'Connected', configs_found: [], secure_mode: false,
            lnd_detected: targetImpl !== 'lnd', cln_detected: targetImpl !== 'cln',
            lnd_routing_active: true, cln_routing_active: true,
            target_impl: targetImpl, target_switch_pending: false, rules_synced: false,
            last_error: error, last_error_code: 'protected_node_not_running',
            announcement_diagnostics: []
        };
    }

    test('a stopped protected LND is explained and never shown as protected', async () => {
        const error = 'Waiting for the protected node to start: LND (lightning_lnd_1)';
        mockStatus(waitingStatus('lnd', error));
        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).not.toBe('Protected');
        expect(document.getElementById('badge-routing').textContent).toBe('Not Found');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Waiting for LND');
        expect(document.getElementById('txt-routing-error').textContent).toBe(error);
        const help = document.getElementById('status-help-panel');
        expect(help.dataset.code).toBe('protected_node_not_running');
        expect(help.querySelector('.ts-diag-text').textContent).toBe(
            'Your protected node (LND) is not running. TunnelSats keeps it blocked until it starts. To protect Core Lightning instead, switch the node type.'
        );
        expect(help.querySelector('#btn-recheck-status')).toBeTruthy();

        // The shortcut only preselects the other node; nothing changes until Configure Node.
        global.fetch.mockClear();
        const switchNode = document.getElementById('btn-switch-node-type');
        expect(switchNode.textContent).toBe('Switch node type');
        expect(switchNode.dataset.impl).toBe('cln');
        switchNode.click();
        expect(document.getElementById('view-import').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('node-type-selected').value).toBe('cln');
        expect(global.fetch.mock.calls.some(([url]) => String(url).includes('/api/local/configure-node'))).toBe(false);
    });

    test('a stopped protected Core Lightning names the node and offers LND', async () => {
        mockStatus(waitingStatus('cln', 'Waiting for the protected node to start: Core Lightning'));
        await window.fetchStatus();

        expect(document.getElementById('txt-routing-status').textContent).toBe('Waiting for Core Lightning');
        expect(document.querySelector('#status-help-panel .ts-diag-text').textContent).toBe(
            'Your protected node (Core Lightning) is not running. TunnelSats keeps it blocked until it starts. To protect LND instead, switch the node type.'
        );
        expect(document.getElementById('btn-switch-node-type').dataset.impl).toBe('lnd');
    });

    test('other daemon errors keep the raw text and add plain-language guidance', async () => {
        const error = 'k3s: Pod co-location required; TunnelSats node=worker-a, LND pod=lightning/lnd-0 node=worker-b';
        mockStatus({
            vpn_active: true, lnd_detected: true, lnd_routing_active: true, target_impl: 'lnd',
            rules_synced: false, last_error: error, last_error_code: 'dataplane_error'
        });
        await window.fetchStatus();

        expect(document.getElementById('badge-routing').textContent).toBe('Offline');
        expect(document.getElementById('txt-routing-error').textContent).toBe(error);
        const help = document.getElementById('status-help-panel');
        expect(help.textContent).toContain('Restart the TunnelSats app');
        expect(help.querySelector('#btn-recheck-status')).toBeTruthy();
        expect(help.querySelector('a[data-scroll-to="faq-3"]')).toBeTruthy();
    });

    test('an unavailable daemon is reported instead of "Tunnel Down / No Nodes Detected"', async () => {
        mockStatus({
            __response: {
                ok: false,
                status: 503,
                json: () => Promise.resolve({ success: false, error: 'TunnelSats daemon is unavailable.' })
            }
        });
        const result = await window.fetchStatus();

        expect(result).toBeNull();
        expect(document.getElementById('statusBadge').textContent).toBe('Status Unavailable');
        expect(document.getElementById('txt-routing-status').textContent).toBe('TunnelSats Service Unavailable');
        expect(document.getElementById('txt-routing-error').textContent).toBe('TunnelSats daemon is unavailable.');
        expect(document.getElementById('status-help-panel').dataset.code).toBe('daemon_unavailable');
    });

    test('an expired Umbrel session asks for a reload', async () => {
        mockStatus({ __response: { ok: false, status: 401, json: () => Promise.resolve({ error: 'Unauthorized' }) } });
        await window.fetchStatus();

        expect(document.getElementById('txt-routing-status').textContent).toBe('Session Expired');
        expect(document.getElementById('btn-reload-page')).toBeTruthy();
        expect(document.getElementById('btn-recheck-status')).toBeNull();
    });

    const SIGN_IN_PAGE = {
        __response: {
            ok: true,
            status: 200,
            headers: { get: (h) => (h.toLowerCase() === 'content-type' ? 'text/html; charset=utf-8' : null) },
            text: () => Promise.resolve('<!DOCTYPE html><html><body>Umbrel sign in</body></html>')
        }
    };

    test('a sign-in page served with HTTP 200 is reported as an expired session, not as node status', async () => {
        mockStatus(SIGN_IN_PAGE);
        const result = await window.fetchStatus();

        expect(result).toBeNull();
        expect(document.getElementById('statusBadge').textContent).toBe('Status Unavailable');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Session Expired');
        expect(document.getElementById('txt-routing-error').textContent).toContain('instead of the TunnelSats status');
        expect(document.getElementById('btn-reload-page')).toBeTruthy();
    });

    test('Re-check never reports "no blocking errors" when the session has expired', async () => {
        mockStatus(SECURE_WRONG_PORT, SIGN_IN_PAGE);
        await window.fetchStatus();

        document.getElementById('btn-recheck-status').click();
        await flush();

        const toasts = document.getElementById('toast-container').textContent;
        expect(toasts).toContain('Could not read the TunnelSats status');
        expect(toasts).not.toContain('No blocking errors');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Session Expired');
    });

    test('the umbrelOS sign-in redirect to another origin is reported as an expired session', async () => {
        // Live validation (#172, C1): umbrelOS answers an expired session with a 302 from the app
        // port to :2000/app-auth. With redirect: 'manual' the browser returns an opaque redirect
        // instead of failing the request like a network error.
        mockStatus({ __response: { ok: false, status: 0, type: 'opaqueredirect' } });
        const result = await window.fetchStatus();

        const statusCall = global.fetch.mock.calls.find(([url]) => url === '/api/local/status');
        expect(statusCall[1]).toEqual(expect.objectContaining({ redirect: 'manual' }));
        expect(result).toBeNull();
        expect(document.getElementById('txt-routing-status').textContent).toBe('Session Expired');
        expect(document.getElementById('txt-routing-error').textContent).toContain('sign-in page');
        expect(document.getElementById('btn-reload-page')).toBeTruthy();
    });

    test('the Secure Mode manual modal lists the actual lines and pre-filled commands', async () => {
        window.showManualConfigModal(
            'lnd', LND_CONF, [`externalhosts=${EXPECTED}`, 'nat=false'], ['externalip=', 'nat=true'],
            'sudo docker exec lightning_lnd_1 lncli peers updatenodeannouncement --address_remove=<your-old-ip>:9735',
            'Historical collectors may retain old addresses.', true,
            SECURE_WRONG_PORT.announcement_diagnostics, [WITHDRAW]
        );
        const modal = document.getElementById('manual-config-modal');
        const found = document.getElementById('manual-config-found-lines');
        expect(found.textContent).toContain('Line 4: externalip=178.156.167.202 (TunnelSats server, wrong port)');
        expect(modal.textContent).toContain(WITHDRAW);
        expect(modal.textContent).toContain('without the pubkey@ prefix');
        expect(modal.textContent).toContain('lightning_lnd_1 lncli getinfo');
        expect(modal.textContent).not.toContain('docker exec lnd ');
        expect(modal.textContent).toContain('Re-check now');
        Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'Done').click();
        await new Promise((resolve) => setTimeout(resolve, 350));
    });

    test('the standard-mode confirmation no longer claims a real-IP leak and labels each line', async () => {
        const pending = window.confirmAnnouncementChanges('lnd', ['externalip=178.156.167.202'], SECURE_WRONG_PORT.announcement_diagnostics);
        const modal = document.getElementById('announcement-confirmation-modal');
        expect(modal.textContent).toContain('Announcement conflict detected');
        expect(modal.textContent).not.toContain('Real-IP');
        expect(modal.textContent).toContain('externalip=178.156.167.202 (TunnelSats server, wrong port)');
        Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'Cancel').click();
        await expect(pending).resolves.toEqual({ confirmed: false, retainTorAnnouncements: true });
    });

    test('a failed live verification names the addresses that are still announced', async () => {
        window.confirmRestartModal = jest.fn().mockResolvedValue(true);
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/configure-node') {
                return Promise.resolve({
                    ok: false,
                    status: 500,
                    json: () => Promise.resolve({
                        success: false,
                        error: 'Lightning node gossip announcements have not been verified free of conflicting clearnet addresses.',
                        remaining_conflicts: ['203.0.113.5:9735', 'missing expected announcement us3.tunnelsats.com:23217']
                    })
                });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });

        await window.configureNode();

        const message = document.getElementById('configure-node-msg').textContent;
        expect(message).toContain('Still announced: 203.0.113.5:9735.');
        expect(message).not.toContain('missing expected announcement');
    });

    test.each([
        ['obsolete-discovery', 'ip-discovery', 'ip-discovery=false', 'Obsolete Core Lightning setting'],
        ['invalid-discovery', 'announce-addr-discovered', 'announce-addr-discovered= false', 'Invalid Core Lightning discovery setting']
    ])('Core Lightning config guidance fixes %s', async (kind, setting, line, title) => {
        mockStatus(blockedStatus({
            secure_mode: true,
            target_impl: 'cln',
            lnd_detected: false,
            cln_detected: true,
            cln_routing_active: true,
            last_error_code: 'announcement_conflict',
            announcement_diagnostics: [
                diag({
                    impl: 'cln', kind, setting, line, line_number: 4,
                    expected_line: `announce-addr=${EXPECTED}`
                })
            ]
        }));
        await window.fetchStatus();

        const card = document.querySelector('.ts-diag-card');
        expect(card.textContent).toContain(title);
        expect(card.textContent).toContain('Comment out line 4');
        expect(card.textContent).toContain('announce-addr-discovered=false');
    });

    test('Core Lightning live guidance asks for a restart instead of promising automatic changes', async () => {
        const clnExpectedLine = `announce-addr=${EXPECTED}`;
        mockStatus(blockedStatus({
            secure_mode: false,
            target_impl: 'cln',
            lnd_detected: false,
            cln_detected: true,
            cln_routing_active: true,
            last_error: 'Lightning node gossip announcements have not been verified free of conflicting clearnet addresses.',
            last_error_code: 'announcement_unverified',
            announcement_diagnostics: [
                diag({ impl: 'cln', source: 'live_gossip', value: '203.0.113.5:9735', address: '203.0.113.5:9735', expected_line: clnExpectedLine }),
                diag({ impl: 'cln', kind: 'missing-endpoint', source: 'live_gossip', expected_line: clnExpectedLine }),
                diag({ impl: 'cln', kind: 'verification-pending', source: 'live_gossip', detail: 'cln_initializing', expected_line: clnExpectedLine })
            ]
        }));
        await window.fetchStatus();

        const cards = document.querySelectorAll('.ts-diag-card');
        expect(cards).toHaveLength(3);
        const text = Array.from(cards).map((card) => card.textContent).join(' ');
        expect(text).not.toContain('retries the automatic withdrawal');
        expect(text).not.toContain('adds it automatically');
        expect(text).not.toContain('unlocked');
        expect(cards[0].textContent).toContain('only changes what it announces when it restarts');
        expect(cards[0].textContent).toContain('Restart the Core Lightning app');
        expect(cards[1].textContent).toContain('reads its announcement from config when it starts');
        expect(cards[1].textContent).toContain(clnExpectedLine);
        expect(cards[2].textContent).toContain('It is usually still starting or syncing.');
    });

    test('Re-check does not report protection while node routing is not enabled', async () => {
        mockStatus(SECURE_WRONG_PORT, {
            vpn_active: true, lnd_detected: true, cln_detected: false, lnd_routing_active: false,
            target_impl: 'lnd', secure_mode: true, rules_synced: true, last_error: null, last_error_code: null,
            announcement_diagnostics: []
        });
        await window.fetchStatus();

        document.getElementById('btn-recheck-status').click();
        await flush();

        const toasts = document.getElementById('toast-container').textContent;
        expect(toasts).not.toContain('All checks passed');
        expect(toasts).toContain('not protected yet');
        expect(document.getElementById('statusBadge').textContent).not.toBe('Protected');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Hybrid Lightning Connectivity');
    });

    test('the auto-discovery fix also adds the TunnelSats line when no missing-endpoint card is shown', async () => {
        // Standard mode with nat=true and no externalhosts line: routing is not active yet, so the
        // backend reports only the auto-discovery conflict and no separate missing-endpoint card.
        mockStatus(blockedStatus({
            secure_mode: false,
            lnd_routing_active: false,
            last_error: 'Conflicting node announcement setting detected in node configuration.',
            last_error_code: 'announcement_conflict',
            announcement_diagnostics: [diag({ kind: 'auto-discovery', setting: 'nat', value: 'true', line: 'nat=true', line_number: 7 })]
        }));
        await window.fetchStatus();

        const cards = document.querySelectorAll('.ts-diag-card');
        expect(cards).toHaveLength(1);
        const steps = cards[0].querySelector('.ts-diag-steps').textContent;
        expect(steps).toContain('nat=false');
        expect(steps).toContain('Make sure this line exists exactly once');
        expect(steps).toContain(`externalhosts=${EXPECTED}`);
    });

    test('the configure confirmation does not promise an LND restart but keeps the Core Lightning warning', async () => {
        const lndChoice = window.confirmRestartModal('lnd');
        let modal = document.getElementById('restart-confirmation-modal');
        expect(modal.querySelector('h3').textContent).toContain('Apply TunnelSats Settings');
        expect(modal.textContent).toContain('LND keeps running');
        expect(modal.textContent).not.toContain('requires a restart');
        const buttons = Array.from(modal.querySelectorAll('button')).map((btn) => btn.textContent);
        expect(buttons).toEqual(['No, Cancel', 'Yes, Apply']);
        Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'Yes, Apply').click();
        await expect(lndChoice).resolves.toBe(true);

        const clnChoice = window.confirmRestartModal('cln');
        modal = document.getElementById('restart-confirmation-modal');
        expect(modal.querySelector('h3').textContent).toContain('Restart Required');
        expect(modal.textContent).toContain('requires a restart of your CLN container');
        Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'No, Cancel').click();
        await expect(clnChoice).resolves.toBe(false);
    });

    test('the LND conflict confirmation does not promise a restart, Core Lightning keeps it', async () => {
        const lndChoice = window.confirmAnnouncementChanges('lnd', ['externalip=178.156.167.202'], SECURE_WRONG_PORT.announcement_diagnostics);
        let modal = document.getElementById('announcement-confirmation-modal');
        expect(modal.textContent).not.toContain('before restarting the node');
        expect(modal.textContent).toContain('LND keeps running');
        Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'Cancel').click();
        await lndChoice;

        const clnChoice = window.confirmAnnouncementChanges('cln', ['announce-addr=203.0.113.5:9735'], []);
        modal = document.getElementById('announcement-confirmation-modal');
        expect(modal.textContent).toContain('before restarting the node');
        Array.from(modal.querySelectorAll('button')).find((btn) => btn.textContent === 'Cancel').click();
        await clnChoice;
    });

    const PROTECTED = {
        vpn_active: true, lnd_detected: true, lnd_routing_active: true, target_impl: 'lnd', wg_status: 'Connected',
        rules_synced: true, last_error: null, last_error_code: null, announcement_diagnostics: []
    };

    test('a network failure replaces a previous Protected verdict with a connection problem', async () => {
        jest.spyOn(console, 'error').mockImplementation(() => {});
        mockStatus(PROTECTED);
        await window.fetchStatus();
        expect(document.getElementById('statusBadge').textContent).toBe('Protected');
        expect(document.getElementById('ping-tunnel').classList.contains('hidden')).toBe(false);

        global.fetch = csrfFetchMock((url) => (url === '/api/local/status'
            ? Promise.reject(new TypeError('Failed to fetch'))
            : Promise.resolve({ ok: true, json: () => Promise.resolve({}) })));
        const result = await window.fetchStatus();

        expect(result).toBeNull();
        expect(document.getElementById('statusBadge').textContent).toBe('Status Unavailable');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Connection Problem');
        expect(document.getElementById('status-help-panel').dataset.code).toBe('connection_lost');
        expect(document.getElementById('btn-recheck-status')).toBeTruthy();
        expect(document.getElementById('ping-tunnel').classList.contains('hidden')).toBe(true);
    });

    test('Status Unavailable clears the green tunnel pulse of an earlier Protected render', async () => {
        mockStatus(PROTECTED, {
            __response: { ok: false, status: 503, json: () => Promise.resolve({ success: false, error: 'TunnelSats daemon is unavailable.' }) }
        });
        await window.fetchStatus();
        await window.fetchStatus();

        expect(document.getElementById('txt-routing-status').textContent).toBe('TunnelSats Service Unavailable');
        expect(document.getElementById('ping-tunnel').classList.contains('hidden')).toBe(true);
        const icon = document.querySelector('#icon-tunnel-state svg');
        expect(icon.classList.contains('text-tsgreen')).toBe(false);
        expect(icon.classList.contains('animate-pulse')).toBe(false);
    });

    test('k3s is recognised from the help payload before the daemon has reported its mode', async () => {
        mockStatus({ ...SECURE_WRONG_PORT, secure_mode: false, announcement_help: { ...SECURE_WRONG_PORT.announcement_help, mode: 'k3s' } });
        await window.fetchStatus();

        expect(document.getElementById('btn-goto-instructions')).toBeNull();
        expect(document.getElementById('announcement-diagnostics-panel').textContent).toContain('k3s: TunnelSats checks your node config file');
    });

    test('Re-check does not count items that only wait for the node', async () => {
        const waiting = blockedStatus({
            secure_mode: false,
            last_error: 'Lightning node gossip announcements have not been verified free of conflicting clearnet addresses.',
            last_error_code: 'announcement_unverified',
            announcement_diagnostics: [diag({ kind: 'verification-pending', source: 'live_gossip', detail: 'lnd_initializing' })]
        });
        mockStatus(waiting, waiting);
        await window.fetchStatus();

        document.getElementById('btn-recheck-status').click();
        await flush();

        const toasts = document.getElementById('toast-container').textContent;
        expect(toasts).not.toContain('needs attention');
        expect(toasts).toContain('Still verifying');
    });

    test('an IP that cannot be attributed is not called a home IP and gets no withdraw step', async () => {
        mockStatus(blockedStatus({
            secure_mode: true,
            announcement_verification_source: 'config_file',
            last_error: 'Conflicting node announcement setting detected in node configuration.',
            last_error_code: 'announcement_conflict',
            announcement_diagnostics: [diag({
                kind: 'real-ip', setting: 'externalip', value: '178.156.167.202:23217',
                line: 'externalip=178.156.167.202:23217', line_number: 3,
                address: '178.156.167.202:23217', detail: 'server_unresolved'
            })]
        }));
        await window.fetchStatus();

        const card = document.querySelector('.ts-diag-card');
        expect(card.textContent).toContain('could not look up your TunnelSats server');
        expect(card.textContent).not.toContain('usually your home or ISP IP');
        expect(card.querySelector('.ts-diag-ssh')).toBeNull();
        expect(card.querySelector('.ts-diag-steps').textContent).toContain(`externalhosts=${EXPECTED}`);
    });

    test('active pref 32762 kill switch renders Dataplane Blocked with dedicated guidance', async () => {
        const error = 'Temporary reconciliation kill switch (pref 32762) is still blocking 10.9.9.0/25';
        mockStatus(blockedStatus({
            secure_mode: false,
            kill_switch_active: true,
            last_error: error,
            last_error_code: 'reconcile_kill_switch_active',
            announcement_diagnostics: []
        }));
        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).not.toBe('Protected');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Dataplane Blocked');
        expect(document.getElementById('txt-routing-error').textContent).toBe(error);
        const help = document.getElementById('status-help-panel');
        expect(help.dataset.code).toBe('reconcile_kill_switch_active');
        expect(help.querySelector('.ts-diag-text').textContent).toContain('pref 32762');
        expect(help.querySelector('.ts-diag-text').textContent).toContain('outbound clearnet');
        expect(help.querySelector('.ts-diag-text').textContent).not.toContain('\u2014');
    });

    test('stale reconciliation heartbeat renders Dataplane Blocked with dedicated guidance', async () => {
        const error = 'Reconciliation heartbeat is stale (240s old; max 150s)';
        mockStatus(blockedStatus({
            secure_mode: false,
            reconcile_stale: true,
            reconcile_age_seconds: 240,
            last_error: error,
            last_error_code: 'reconcile_stale',
            announcement_diagnostics: []
        }));
        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).not.toBe('Protected');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Dataplane Blocked');
        expect(document.getElementById('txt-routing-error').textContent).toBe(error);
        const help = document.getElementById('status-help-panel');
        expect(help.dataset.code).toBe('reconcile_stale');
        expect(help.querySelector('.ts-diag-text').textContent).toContain('reconciliation loop heartbeat');
        expect(help.querySelector('.ts-diag-text').textContent).toContain('daemon logs');
        expect(help.querySelector('.ts-diag-text').textContent).not.toContain('\u2014');
    });
});

describe('Cross-grade recovery banner (Community -> Official Secure Mode safety net)', () => {
    function mockStatus(payload) {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/status') {
                return Promise.resolve({ ok: true, json: () => Promise.resolve(payload) });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });
    }

    beforeEach(() => {
        setupDOM();
        mockStatus({ vpn_active: false, secure_mode: true, cross_grade_detected: false, notices: { banners: [] } });
        evalScript();
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    test('banner stays hidden when cross_grade_detected is false or absent', async () => {
        mockStatus({ vpn_active: false, secure_mode: true, cross_grade_detected: false, notices: { banners: [] } });
        await window.fetchStatus();

        const banner = document.getElementById('cross-grade-recovery-banner');
        expect(banner).not.toBeNull();
        expect(banner.getAttribute('role')).toBe('alert');
        expect(banner.classList.contains('hidden')).toBe(true);
    });

    test('banner renders prominently with both recovery options when cross_grade_detected is true', async () => {
        mockStatus({
            vpn_active: false,
            secure_mode: true,
            cross_grade_detected: true,
            cross_grade_evidence: ['ip_rule:10.9.9.0/25', 'wg_interface:tunnelsatsv2'],
            notices: {
                cross_grade_detected: true,
                banners: [{
                    id: 'community_cross_grade_recovery',
                    kind: 'cross_grade',
                    severity: 'critical',
                    title: 'Community Edition Config Detected (Official Secure Mode Active)',
                    message: 'Your WireGuard config is still safe in app-data/tunnelsats-data/.',
                    action_type: 'cross_grade_recovery'
                }]
            }
        });
        await window.fetchStatus();

        const banner = document.getElementById('cross-grade-recovery-banner');
        expect(banner).not.toBeNull();
        expect(banner.classList.contains('hidden')).toBe(false);
        expect(banner.textContent).toContain('app-data/tunnelsats-data/');
        expect(banner.textContent).toContain('TunnelSats (Community)');
        expect(banner.textContent).toContain('skip');
        expect(banner.textContent).toContain('tunnelsats.conf');
        expect(banner.textContent).toContain('reboot Umbrel');

        // Must not duplicate as a generic renewal banner inside #notice-region
        const region = document.getElementById('notice-region');
        expect(region.querySelector('[data-notice-id="community_cross_grade_recovery"]')).toBeNull();

        // Clicking Option 2 import shortcut switches to the Import Config view
        const importBtn = document.getElementById('btn-cross-grade-import');
        expect(importBtn).not.toBeNull();
        importBtn.click();
        expect(document.getElementById('view-import').classList.contains('hidden')).toBe(false);
    });

    test('banner also triggers from notices.banners entry alone and hides once resolved', async () => {
        window.renderNotices({
            notices: {
                banners: [{
                    id: 'community_cross_grade_recovery',
                    severity: 'critical',
                    title: 'Community Edition Config Detected',
                    message: 'Your WireGuard config is still safe in app-data/tunnelsats-data/.',
                    action_type: 'cross_grade_recovery'
                }]
            }
        });
        const banner = document.getElementById('cross-grade-recovery-banner');
        expect(banner.classList.contains('hidden')).toBe(false);

        window.renderNotices({ cross_grade_detected: false, notices: { banners: [] } });
        expect(banner.classList.contains('hidden')).toBe(true);
    });

    test('Issue #223: active-config cross_grade_bridge_conflict shows status help hint and notice banner with Re-check now (never Renew Now) and zero em dashes', async () => {
        mockStatus({
            vpn_active: true,
            wg_status: 'Connected',
            secure_mode: true,
            lnd_detected: true,
            lnd_routing_active: true,
            target_impl: 'lnd',
            configs_found: ['tunnelsats.conf'],
            rules_synced: false,
            ipv4_rules_synced: false,
            cross_grade_detected: false,
            cross_grade_conflict: true,
            cross_grade_conflict_evidence: ['ip_route:10.9.9.0/25', 'ip_rule_blackhole:10.9.9.9'],
            last_error: 'SecureMode: Legacy docker-tunnelsats bridge (10.9.9.0/25) is still active; detach docker-tunnelsats or reboot Umbrel, or switch back to tunnelsats-community',
            last_error_code: 'cross_grade_bridge_conflict',
            notices: {
                cross_grade_detected: false,
                cross_grade_conflict: true,
                banners: [{
                    id: 'cross_grade_bridge_conflict',
                    kind: 'cross_grade_conflict',
                    severity: 'critical',
                    title: 'Legacy Docker Bridge Conflict (10.9.9.0/25 Active)',
                    message: 'Stale 10.9.9.* blackhole rules alongside the active docker-tunnelsats bridge (10.9.9.0/25) are blocking Lightning egress on 10.9.9.9. Detach docker-tunnelsats or reboot Umbrel, or switch to tunnelsats-community using app-data/tunnelsats-data/.',
                    action_type: 'cross_grade_conflict'
                }]
            }
        });
        await window.fetchStatus();

        // Missing-config recovery banner must stay hidden when config is present
        const recoveryBanner = document.getElementById('cross-grade-recovery-banner');
        expect(recoveryBanner.classList.contains('hidden')).toBe(true);
        expect(recoveryBanner.textContent).not.toContain('\u2014');

        // Status help panel renders dedicated hint with zero em dashes
        const help = document.getElementById('status-help-panel');
        expect(help.classList.contains('hidden')).toBe(false);
        const hintText = help.querySelector('.ts-diag-text').textContent;
        expect(hintText).toContain('docker-tunnelsats');
        expect(hintText).toContain('reboot Umbrel');
        expect(hintText).toContain('app-data/tunnelsats-data/');
        expect(hintText).toContain('tunnelsats-community');
        expect(hintText).not.toContain('\u2014');

        // Conflict notice renders in #notice-region with Re-check now (NEVER Renew Now / Auto-Renew)
        const region = document.getElementById('notice-region');
        expect(region.classList.contains('hidden')).toBe(false);
        const conflictEl = region.querySelector('[data-notice-id="cross_grade_bridge_conflict"]');
        expect(conflictEl).not.toBeNull();
        const buttonTexts = Array.from(conflictEl.querySelectorAll('button')).map((b) => b.textContent.trim());
        expect(buttonTexts).toEqual(['Re-check now']);
        expect(conflictEl.textContent).not.toContain('Renew Now');
        expect(conflictEl.textContent).not.toContain('Auto-Renew (NWC)');
        expect(conflictEl.textContent).not.toContain('\u2014');

        // Clicking Re-check now triggers /api/local/status fetch
        const prevCalls = global.fetch.mock.calls.filter(([u]) => u === '/api/local/status').length;
        conflictEl.querySelector('button').click();
        await Promise.resolve();
        const nextCalls = global.fetch.mock.calls.filter(([u]) => u === '/api/local/status').length;
        expect(nextCalls).toBeGreaterThan(prevCalls);
    });
});

describe('Post-decommission status handling & RPC bypass FAQ (#205)', () => {
    function mockStatus(payload) {
        global.fetch = csrfFetchMock((url) => {
            if (url === '/api/local/status') {
                return Promise.resolve({ ok: true, json: () => Promise.resolve(payload) });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
        });
    }

    beforeEach(() => {
        setupDOM();
        mockStatus({ vpn_active: false, decommissioned: true, rules_synced: false, notices: { banners: [] } });
        evalScript();
    });

    test('decommissioned state with rules_synced=false does not render Dataplane Blocked', async () => {
        mockStatus({
            vpn_active: false,
            wg_status: 'Disconnected',
            lnd_detected: true,
            cln_detected: false,
            lnd_routing_active: false,
            cln_routing_active: false,
            target_impl: 'lnd',
            target_switch_pending: false,
            rules_synced: false,
            decommissioned: true,
            last_error: null,
            last_error_code: null,
            announcement_conflicts: [],
            announcement_diagnostics: [],
            notices: { banners: [] }
        });

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).toBe('Tunnel Down');
        expect(document.getElementById('txt-routing-status').textContent).not.toBe('Dataplane Blocked');
        expect(document.getElementById('txt-routing-status').textContent).toBe('VPN Disconnected');
        expect(document.getElementById('txt-routing-error').classList.contains('hidden')).toBe(true);
    });

    test('decommissioned state with vpn_active=true and routingActive=true does not render false-green Node Routing Secured', async () => {
        mockStatus({
            vpn_active: true,
            wg_status: 'Connected',
            lnd_detected: true,
            cln_detected: false,
            lnd_routing_active: true,
            cln_routing_active: false,
            target_impl: 'lnd',
            target_switch_pending: false,
            rules_synced: false,
            decommissioned: true,
            last_error: null,
            last_error_code: null,
            announcement_conflicts: [],
            announcement_diagnostics: [],
            notices: { banners: [] }
        });

        await window.fetchStatus();

        expect(document.getElementById('statusBadge').textContent).not.toBe('Protected');
        expect(document.getElementById('txt-routing-status').textContent).not.toBe('Node Routing Secured');
        expect(document.getElementById('txt-routing-status').textContent).toBe('Hybrid Lightning Connectivity');
        expect(document.getElementById('badge-routing').textContent).toBe('Unsecured');
    });

    test('in-app FAQ #9 documents default RPC bypass ports and RPC_BYPASS_PORTS .env override', () => {
        const tocLink = document.querySelector('#faq-toc a[data-scroll-to="faq-9"]');
        const faq9 = document.getElementById('faq-9');

        expect(tocLink).not.toBeNull();
        expect(faq9).not.toBeNull();
        expect(faq9.textContent).toContain('RPC_BYPASS_PORTS');
        expect(faq9.textContent).toContain('8080');
        expect(faq9.textContent).toContain('10009');
        expect(faq9.textContent).toContain('2106');
        expect(faq9.textContent).toContain('2107');
        expect(faq9.textContent).toContain('2110');
        expect(faq9.textContent).toContain('Zeus');
        expect(faq9.textContent).toContain('Tailscale');
        expect(faq9.textContent).toContain('rp_filter=2');
        expect(faq9.textContent).not.toContain('\u2014');
        expect(tocLink.textContent).not.toContain('\u2014');
    });
});

describe('Scrollable Viewport-Bounded Modals (#209)', () => {
    beforeEach(() => {
        global.fetch = jest.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }));
        setupDOM();
        evalScript();
    });

    test('manual-config-modal caps height to viewport with pinned header/close, scrollable body, and pinned Done footer', async () => {
        window.showManualConfigModal(
            'lnd',
            '/home/umbrel/umbrel/app-data/lightning/data/lnd/lnd.conf',
            ['externalhosts=ch1.tunnelsats.com:24556', 'nat=false'],
            ['externalip=', 'nat=true', 'nat=1'],
            'sudo docker exec lightning_lnd_1 lncli peers updatenodeannouncement --address_remove=<your-old-ip>:9735',
            'Withdrawing an address updates live Lightning gossip, but historical collectors may retain earlier snapshots.',
            true
        );

        const overlay = document.getElementById('manual-config-modal');
        expect(overlay).not.toBeNull();
        expect(overlay.getAttribute('role')).toBe('dialog');
        expect(overlay.getAttribute('aria-modal')).toBe('true');
        expect(overlay.getAttribute('aria-labelledby')).toBe('manual-config-modal-title');
        expect(overlay.className).toContain('overflow-y-auto');
        expect(overlay.className).toContain('ts-modal-overlay');
        expect(overlay.className).not.toContain('w-screen');
        expect(overlay.className).not.toContain('h-screen');

        const panel = overlay.firstElementChild;
        expect(panel.className).toContain('ts-modal-panel');
        expect(panel.className).toContain('flex');
        expect(panel.className).toContain('flex-col');
        expect(panel.className).toContain('overflow-hidden');

        const header = panel.querySelector('[data-modal-header]');
        const body = panel.querySelector('[data-modal-body]');
        const footer = panel.querySelector('[data-modal-footer]');
        expect(header).not.toBeNull();
        expect(body).not.toBeNull();
        expect(footer).not.toBeNull();

        expect(header.className).toContain('shrink-0');
        expect(header.querySelector('#manual-config-modal-title')).not.toBeNull();
        const closeBtn = header.querySelector('button[aria-label]');
        expect(closeBtn).not.toBeNull();
        expect(closeBtn.getAttribute('aria-label').toLowerCase()).toContain('close');

        expect(body.className).toContain('ts-modal-body');
        expect(body.className).toContain('overflow-y-auto');
        expect(body.className).toContain('min-h-0');
        expect(body.className).toContain('flex-1');
        expect(body.textContent).toContain('Required privacy cleanup');
        expect(body.querySelector('ol')).not.toBeNull();

        expect(footer.className).toContain('shrink-0');
        const doneBtn = Array.from(footer.querySelectorAll('button')).find(b => b.textContent === 'Done');
        expect(doneBtn).toBeTruthy();
        expect(body.contains(doneBtn)).toBe(false);

        closeBtn.click();
        await new Promise(resolve => setTimeout(resolve, 350));
        expect(document.getElementById('manual-config-modal')).toBeNull();
    });

    test('manual-restore-modal caps height to viewport with pinned header/close, scrollable body, and pinned Cancel/Done footer', async () => {
        window.showManualRestoreModal([
            {
                node_type: 'lnd',
                config_path: '/home/umbrel/umbrel/app-data/lightning/data/lnd/lnd.conf',
                config_lines: ['externalhosts=', 'nat=false'],
                restore_notes: ['Only re-enable old settings you want to publish.']
            },
            {
                node_type: 'cln',
                config_path: '/home/umbrel/umbrel/app-data/core-lightning/data/lightningd/config',
                config_lines: ['bind-addr=', 'announce-addr='],
                restore_notes: ['Verify announcements after restart.']
            }
        ], true);

        const overlay = document.getElementById('manual-restore-modal');
        expect(overlay).not.toBeNull();
        expect(overlay.getAttribute('role')).toBe('dialog');
        expect(overlay.getAttribute('aria-modal')).toBe('true');
        expect(overlay.getAttribute('aria-labelledby')).toBe('manual-restore-modal-title');
        expect(overlay.className).toContain('overflow-y-auto');
        expect(overlay.className).toContain('ts-modal-overlay');

        const panel = overlay.firstElementChild;
        expect(panel.className).toContain('ts-modal-panel');
        expect(panel.className).toContain('flex');
        expect(panel.className).toContain('flex-col');
        expect(panel.className).toContain('overflow-hidden');

        const header = panel.querySelector('[data-modal-header]');
        const body = panel.querySelector('[data-modal-body]');
        const footer = panel.querySelector('[data-modal-footer]');
        expect(header).not.toBeNull();
        expect(body).not.toBeNull();
        expect(footer).not.toBeNull();

        expect(body.className).toContain('ts-modal-body');
        expect(body.className).toContain('overflow-y-auto');
        expect(body.className).toContain('min-h-0');
        expect(body.textContent).toContain('LND Node');
        expect(body.textContent).toContain('CLN Node');

        const cancelBtn = Array.from(footer.querySelectorAll('button')).find(b => b.textContent === 'Cancel');
        const doneBtn = Array.from(footer.querySelectorAll('button')).find(b => b.textContent === 'Done');
        expect(cancelBtn).toBeTruthy();
        expect(doneBtn).toBeTruthy();
        expect(body.contains(doneBtn)).toBe(false);

        const closeBtn = header.querySelector('button[aria-label]');
        expect(closeBtn).not.toBeNull();
        closeBtn.click();
        await new Promise(resolve => setTimeout(resolve, 350));
        expect(document.getElementById('manual-restore-modal')).toBeNull();
        expect(document.getElementById('restore-node-msg').textContent).toContain('Manual restore pending');
    });

    test('announcement-confirmation-modal, static dialogs, and shell-scoped modals enforce height caps and scrolling', async () => {
        // 1. Announcement confirmation modal (uses createModalOverlay directly)
        const annPromise = window.confirmAnnouncementChanges('lnd', ['externalip=1.2.3.4'], []);
        const annOverlay = document.getElementById('announcement-confirmation-modal');
        expect(annOverlay).not.toBeNull();
        expect(annOverlay.getAttribute('role')).toBe('dialog');
        expect(annOverlay.getAttribute('aria-modal')).toBe('true');
        expect(annOverlay.className).toContain('overflow-y-auto');
        expect(annOverlay.className).toContain('ts-modal-overlay');
        expect(annOverlay.firstElementChild.className).toContain('ts-modal-panel');
        expect(annOverlay.firstElementChild.className).toContain('overflow-y-auto');
        Array.from(annOverlay.querySelectorAll('button')).find(b => b.textContent === 'Cancel').click();
        await annPromise;

        // 2. Static HTML NWC & Reset modals
        const nwcModal = document.getElementById('nwc-modal');
        expect(nwcModal.className).toContain('overflow-y-auto');
        expect(nwcModal.className).toContain('ts-modal-overlay');
        const nwcPanel = nwcModal.firstElementChild;
        expect(nwcPanel.className).toContain('ts-modal-panel');
        expect(nwcPanel.className).toContain('flex');
        expect(nwcPanel.className).toContain('flex-col');
        expect(nwcPanel.className).toContain('overflow-hidden');
        const nwcBody = nwcPanel.querySelector('[data-modal-body]');
        expect(nwcBody).not.toBeNull();
        expect(nwcBody.className).toContain('ts-modal-body');
        expect(nwcBody.className).toContain('overflow-y-auto');

        const resetModal = document.getElementById('reset-confirm-modal');
        expect(resetModal.className).toContain('overflow-y-auto');
        expect(resetModal.className).toContain('ts-modal-overlay');
        expect(resetModal.firstElementChild.className).toContain('ts-modal-panel');
        expect(resetModal.firstElementChild.className).toContain('overflow-y-auto');

        // 3. Shell-scoped confirmation modals
        const restartPromise = window.confirmRestartModal('cln');
        const restartOverlay = document.getElementById('restart-confirmation-modal');
        expect(restartOverlay.className).toContain('overflow-y-auto');
        expect(restartOverlay.className).toContain('ts-modal-overlay');
        expect(restartOverlay.firstElementChild.className).toContain('ts-modal-panel-contained');
        expect(restartOverlay.firstElementChild.className).toContain('overflow-y-auto');
        Array.from(restartOverlay.querySelectorAll('button')).find(b => b.textContent === 'No, Cancel').click();
        await restartPromise;

        const overwritePromise = window.confirmOverwriteImport();
        const overwriteOverlay = document.getElementById('import-overwrite-modal');
        expect(overwriteOverlay.className).toContain('overflow-y-auto');
        expect(overwriteOverlay.className).toContain('ts-modal-overlay');
        expect(overwriteOverlay.firstElementChild.className).toContain('ts-modal-panel-contained');
        expect(overwriteOverlay.firstElementChild.className).toContain('overflow-y-auto');
        Array.from(overwriteOverlay.querySelectorAll('button')).find(b => b.textContent === 'Cancel').click();
        await overwritePromise;

        const expiredPromise = window.confirmExpiredImport({ serverDomain: 'de1.tunnelsats.com', expiresAt: '2026-01-01', wgPublicKey: 'abc' });
        const expiredOverlay = document.getElementById('import-expired-modal');
        expect(expiredOverlay.className).toContain('overflow-y-auto');
        expect(expiredOverlay.className).toContain('ts-modal-overlay');
        expect(expiredOverlay.firstElementChild.className).toContain('ts-modal-panel-contained');
        expect(expiredOverlay.firstElementChild.className).toContain('overflow-y-auto');
        Array.from(expiredOverlay.querySelectorAll('button')).find(b => b.textContent === 'Abort').click();
        await expiredPromise;
    });

    test('main.css defines dynamic viewport height caps with vh fallback and overscroll containment for modals', () => {
        const css = fs.readFileSync(path.join(__dirname, '../css/main.css'), 'utf8');
        expect(css).toMatch(/\.ts-modal-overlay\s*\{[^}]*overscroll-behavior:\s*contain/s);
        expect(css).toMatch(/\.ts-modal-panel\s*\{[^}]*max-height:\s*calc\(100vh\s*-\s*2rem\)[^}]*max-height:\s*calc\(100dvh\s*-\s*2rem\)/s);
        expect(css).toMatch(/\.ts-modal-panel\s*\{[^}]*overscroll-behavior:\s*contain/s);
        expect(css).toMatch(/\.ts-modal-panel-contained\s*\{[^}]*max-height:\s*calc\(100%\s*-\s*2rem\)/s);
        expect(css).toMatch(/\.ts-modal-body\s*\{[^}]*min-height:\s*0[^}]*overflow-y:\s*auto[^}]*overscroll-behavior:\s*contain/s);
    });
});
