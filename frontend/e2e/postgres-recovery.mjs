// Opt in with node frontend/e2e/postgres-recovery.mjs <local-image>.
// Requires Docker Compose >= 2.24.4, cached production service images and Playwright Chromium.
// Never restart an operator's stack. Use a new project, private bind mounts and synthetic credentials.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomBytes, randomInt } from 'node:crypto';
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { chromium } from '@playwright/test';

const image = process.argv[2];
assert.ok(image, 'Supply a locally built SoundWave image');
const secret = () => randomBytes(32).toString('hex');
const project = 'sw-recovery-' + secret().slice(0, 12);
const folder = mkdtempSync(join(tmpdir(), project + '-'));
const port = randomInt(40000, 60000);
const origin = 'http://localhost:' + port;
const env = {
  PATH: process.env.PATH, HOME: process.env.HOME, TEST_IMAGE: image,
  SW_HOST: origin, CORS_ALLOWED_ORIGINS: origin, NUM_PROXIES: '0',
  SW_PASSWORD: secret(), DJANGO_SECRET_KEY: secret(), POSTGRES_PASSWORD: secret(),
  REDIS_PASSWORD: secret(), E2E_PASSWORD: secret(),
  AUTO_FETCH_LYRICS: 'false', UPDATE_CHECK_ENABLED: 'false',
};
function compose(...args) {
  return execFileSync('docker', ['compose', '-p', project, ...args], {
    cwd: folder, env, encoding: 'utf8', timeout: 180_000, maxBuffer: 8 * 1024 * 1024,
  });
}
const web = (...args) => compose('exec', '-T', 'soundwave', 'python', 'manage.py', ...args);
const logs = () => compose('logs', '--no-color', 'soundwave');

async function ready() {
  // A new scheduler can take a minute to emit its first heartbeat. Ping alone never touches the DB.
  for (let attempt = 0; attempt < 25; attempt++) {
    try {
      if (JSON.parse(web('readiness')).ready) return;
    } catch (error) {
      if (error.status !== 1) throw error;
    }
    await sleep(3000);
  }
  throw new Error('Stack did not become ready');
}

async function enroll(context) {
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', { options: {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
    hasUserVerification: true, isUserVerified: true,
  } });
  await page.goto('/');
  await page.getByTestId('login-username').fill('e2e_user');
  await page.getByTestId('login-password').fill(env.E2E_PASSWORD);
  await page.getByTestId('login-submit').click();
  await page.getByTestId('topbar-logout').waitFor();
  await page.goto('/settings');
  await page.getByTestId('passkey-add').click();
  await page.getByTestId('passkey-password').fill(env.E2E_PASSWORD);
  await page.getByTestId('passkey-name').fill('Restart test');
  await page.getByTestId('passkey-add-submit').click();
  await page.getByTestId('passkey-row').filter({ hasText: 'Restart test' }).waitFor();
  await page.close(); // Keep the session, stop background requests from consuming the first stale sockets.
}

async function exercise(context) {
  const webId = compose('ps', '-q', 'soundwave').trim();
  assert.ok(webId);
  const failures = [];
  const request = async (path, method = 'GET') => {
    const response = await context.request.fetch('/api/user/' + path, {
      method, headers: { Origin: origin }, maxRetries: 0, maxRedirects: 0, timeout: 8000,
    });
    assert.equal(response.status(), 200, path + ' returned ' + response.status());
    return response.json();
  };
  const account = async () => assert.equal((await request('account/')).username, 'e2e_user');
  const availability = async () => assert.deepEqual(
    await request('passkeys/availability/', 'POST'), { usable: true, offered: true },
  );
  const list = async () => assert.deepEqual((await request('passkeys/')).map(k => k.name), ['Restart test']);

  for (const phase of ['warm', 'restart 1', 'restart 2']) {
    if (phase !== 'warm') {
      const start = performance.now();
      compose('restart', '-t', '15', 'soundwave-pg');
      await ready();
      assert.equal(compose('ps', '-q', 'soundwave').trim(), webId);
      assert.ok(performance.now() - start < 55_000, 'Restart took too long to test 60s connection reuse');
    }
    // Exercise all three two-thread workers. Collect failures even if a later read recovers.
    const previous = failures.length;
    for (let i = 0; i < 3; i++) {
      const batch = Array.from({ length: 6 }, account);
      if (i === 0) batch.push(availability(), list());
      for (const result of await Promise.allSettled(batch)) {
        if (result.status === 'rejected') failures.push(phase + ': ' + result.reason.message);
      }
    }
    console.log(phase, 20 - (failures.length - previous), 'of 20 reads passed');
    if (phase === 'warm') assert.deepEqual(failures, []);
  }
  const log = logs();
  assert.equal(log.match(/Booting worker with pid:/g)?.length, 3, 'Gunicorn workers changed');
  assert.deepEqual(failures, []);
  assert.ok(!/" 5\d\d /.test(log), 'HTTP 5xx in web access log');
}

for (const dir of ['audio', 'cache', 'data']) mkdirSync(join(folder, dir));
writeFileSync(join(folder, 'cookies.txt'), '', { mode: 0o600 });
copyFileSync(new URL('../../docker-compose.prod.yml', import.meta.url), join(folder, 'compose.yaml'));
writeFileSync(join(folder, 'compose.override.yaml'), `
services:
  soundwave:
    container_name: !reset null
    image: \${TEST_IMAGE}
    ports: !override ["127.0.0.1:${port}:8888"]
  soundwave-pg:
    container_name: !reset null
  soundwave-redis:
    container_name: !reset null
`);
const config = JSON.parse(compose('config', '--format', 'json'));
for (const service of Object.values(config.services)) {
  assert.ok(!service.container_name, 'Expected isolated Compose container names');
  for (const volume of service.volumes ?? []) {
    if (volume.type === 'bind') assert.ok(volume.source.startsWith(folder + '/'));
  }
}
const browser = await chromium.launch({ args: ['--disable-background-networking'] });
try {
  compose('up', '-d', '--pull', 'never', '--wait', '--wait-timeout', '140');
  await ready();
  compose('exec', '-T', '-e', 'E2E_PASSWORD', 'soundwave', 'python', 'manage.py', 'seed_e2e');
  const context = await browser.newContext({ baseURL: origin, serviceWorkers: 'block' });
  await enroll(context);
  await exercise(context);
} finally {
  try {
    const sanitized = logs().replaceAll(env.REDIS_PASSWORD, '[redacted]');
    writeFileSync(folder + '.log', sanitized, { mode: 0o600 });
    console.log('Web log', folder + '.log');
  } finally {
    compose('down', '--volumes', '--timeout', '15');
    await browser.close();
    rmSync(folder, { recursive: true });
  }
}
