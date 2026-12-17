// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { loadConfigFromFile } from 'vite';
import { describe, expect, it, vi } from 'vitest';
import packageJson from '../package.json';

const repositoryFile = (path: string) => readFileSync(resolve(__dirname, '../..', path), 'utf8');

const NODE_VERSION = repositoryFile('frontend/.node-version').trim();
const WORKFLOWS_BUILDING_THE_FRONTEND = ['docker-publish', 'e2e', 'security-scan'];

function majorMinorPatch(version: string): number[] {
  return version.split('.').map(Number);
}

describe('one Node version everywhere', () => {
  it('the image builds with the pinned version', () => {
    expect(repositoryFile('Dockerfile')).toContain(`FROM node:${NODE_VERSION}-slim AS frontend`);
  });

  it.each(WORKFLOWS_BUILDING_THE_FRONTEND)('workflow %s reads the pinned version', (workflow) => {
    const source = repositoryFile(`.github/workflows/${workflow}.yml`);
    expect(source).toContain('node-version-file: frontend/.node-version');
    expect(source).not.toMatch(/node-version:/);
  });

  it('the pinned version satisfies the declared minimum', () => {
    const minimum = majorMinorPatch(packageJson.engines.node.replace('>=', ''));
    const pinned = majorMinorPatch(NODE_VERSION);
    const firstDifference = pinned.findIndex((part, index) => part !== minimum[index]);
    const meetsMinimum = firstDifference === -1 || pinned[firstDifference] > minimum[firstDifference];
    expect(meetsMinimum).toBe(true);
  });
});

describe('release gate', () => {
  const publishWorkflow = repositoryFile('.github/workflows/docker-publish.yml');

  it('publishing waits for every check', () => {
    expect(publishWorkflow).toContain(
      'needs: [verify-backend, verify-postgres, verify-frontend, verify-context, verify-e2e]',
    );
    expect(publishWorkflow).toMatch(/^ +run: python manage\.py test --settings=config\.settings_test$/m);
  });

  it('the database gate uses PostgreSQL 16 and checks which Django tests passed', () => {
    const job = publishWorkflow.match(/^  verify-postgres:\n([\s\S]*?)(?=^  [\w-]+:)/m)?.[1] ?? '';
    expect(job).toContain('image: postgres:16-alpine');
    expect(job).toContain('python manage.py test --settings=config.settings_test_postgres');
    expect(job).toContain('--testrunner=config.postgres_runner.PostgresRunner');
    expect(job).not.toContain('continue-on-error: true');
  });

  it.each([
    'makemigrations --check',
    'npm run lint',
    'npx tsc --noEmit',
    'npm test',
    'scripts/check-build-context.sh',
  ])('the gate runs %s', (command) => {
    expect(publishWorkflow).toContain(command);
  });

  it('the end-to-end workflow can be required by publishing', () => {
    expect(repositoryFile('.github/workflows/e2e.yml')).toContain('workflow_call:');
  });

  it('the published digest is what gets scanned and recorded', () => {
    expect(publishWorkflow).toContain('${{ steps.build-and-push.outputs.digest }}');
    expect(publishWorkflow).toContain('sbom: true');
  });

  it('an image gets its tags only after its digest has passed a blocking scan', () => {
    const pushedWithoutTags = publishWorkflow.indexOf('push-by-digest=true');
    const blockingScan = publishWorkflow.indexOf("exit-code: '1'");
    const tagged = publishWorkflow.indexOf('docker buildx imagetools create');

    expect(pushedWithoutTags).toBeGreaterThan(-1);
    expect(blockingScan).toBeGreaterThan(pushedWithoutTags);
    expect(tagged).toBeGreaterThan(blockingScan);
  });

  it('no step can publish tags or pass a scan with findings', () => {
    expect(publishWorkflow).not.toMatch(/^\s+tags: \$\{\{ steps\.meta\.outputs\.tags \}\}/m);
    expect(publishWorkflow).not.toMatch(/^\s+push: /m);
    expect(publishWorkflow).not.toContain("exit-code: '0'");
  });

  it('the publish gate applies the same policy as the security workflow', () => {
    const gatePolicy = ['scanners: vuln', 'severity: CRITICAL,HIGH', 'ignore-unfixed: true', "exit-code: '1'"];
    const securityWorkflow = repositoryFile('.github/workflows/security-scan.yml');
    for (const setting of gatePolicy) {
      expect(publishWorkflow).toContain(setting);
      expect(securityWorkflow).toContain(setting);
    }
  });
});

describe('operator documentation and configuration', () => {
  const productionCompose = repositoryFile('docker-compose.prod.yml');

  it.each(['EMAIL_HOST', 'EMAIL_HOST_PASSWORD', 'SSL_REDIRECT', 'NUM_PROXIES', 'TOTP_ENC_KEY', 'EXPORT_MAX_BYTES'])(
    'production passes %s through to the application',
    (variable) => {
      expect(productionCompose).toContain(`- ${variable}=`);
    },
  );

  it('does not advertise updates that do not exist', () => {
    expect(repositoryFile('README.md')).not.toContain('SW_AUTO_UPDATE_YTDLP');
    expect(productionCompose).not.toContain('SW_AUTO_UPDATE_YTDLP');
  });

  it('Makefile uses current commands and never deletes data', () => {
    const makefile = repositoryFile('Makefile');
    expect(makefile).not.toContain('docker-compose ');
    expect(makefile).not.toContain('backend/manage.py');
    expect(makefile).not.toContain('down -v');
    expect(makefile).not.toContain('rm -rf');
  });

  it('the recovery runbook is linked from the README', () => {
    expect(repositoryFile('README.md')).toContain('docs/BACKUP_RESTORE.md');
    expect(repositoryFile('.gitignore')).toContain('!docs/BACKUP_RESTORE.md');
  });
});

describe('development setup', () => {
  it('loads standalone settings in a clean shell and reuses the private key on restart', () => {
    const root = mkdtempSync(join(tmpdir(), 'soundwave host-'));
    try {
      mkdirSync(join(root, 'scripts'));
      writeFileSync(join(root, 'scripts/dev-env.sh'), repositoryFile('scripts/dev-env.sh'));
      writeFileSync(join(root, 'settings.py'), repositoryFile('backend/config/settings.py'));
      const env = { HOME: root, PATH: '/usr/bin:/bin' };
      const bare = spawnSync('python3', ['-I', '-S', 'settings.py'], { cwd: root, env, encoding: 'utf8' });
      expect(bare.status).not.toBe(0);
      expect(bare.stderr).toContain('DJANGO_SECRET_KEY');
      const start = () => spawnSync('bash', ['-ec', `source scripts/dev-env.sh
python3 -I -S - <<'PY'
from pathlib import Path
import os, runpy
s = runpy.run_path('settings.py')
data = Path(s['DATA_DIR'])
assert data.is_relative_to(Path.cwd())
assert s['SECRET_KEY'] == (data / 'django.key').read_text()
assert not s['DEBUG'] and data.stat().st_mode & 0o077 == 0
assert Path(s['DATABASES']['default']['NAME']).parent == data
assert s['SW_HOST'] == 'http://127.0.0.1:3000' and s['SW_HOST'] in s['CSRF_TRUSTED_ORIGINS']
for name in ('MEDIA_ROOT', 'EXPORT_SCRATCH_DIR'):
    assert Path(s[name]).is_dir() and os.access(s[name], os.W_OK)
assert Path(os.environ['YT_COOKIES_FILE']).is_file()
del os.environ['SW_HOST']
assert runpy.run_path('settings.py')['SW_HOST'] == 'http://localhost:8889'
PY`], { cwd: root, env, encoding: 'utf8' });
      expect(start().status).toBe(0);
      const key = join(root, 'data/standalone/django.key');
      expect(statSync(key).mode & 0o777).toBe(0o600);
      const first = readFileSync(key, 'utf8');
      expect(first.length).toBeGreaterThanOrEqual(32);
      expect(start().status).toBe(0);
      expect(readFileSync(key, 'utf8') === first).toBe(true);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it.each([undefined, 'http://127.0.0.1:18989'])('proxies API and media together (override %s)', async (target) => {
    vi.stubEnv('SW_PROXY_TARGET', target);
    try {
      const loaded = await loadConfigFromFile({ command: 'serve', mode: 'development' }, resolve(__dirname, '../vite.config.ts'));
      for (const path of ['/api', '/media']) {
        const proxy = loaded?.config.server?.proxy?.[path];
        expect(proxy).toMatchObject({ target: target ?? 'http://127.0.0.1:8000' });
        expect(proxy).not.toMatchObject({ changeOrigin: true });
      }
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it('prepares a clean source checkout privately and preserves it on restart', () => {
    const root = mkdtempSync(join(tmpdir(), 'soundwave setup-'));
    try {
      for (const file of ['setup.sh', '.env.example']) {
        writeFileSync(join(root, file), repositoryFile(file));
      }
      for (const dir of ['backend', 'frontend', 'bin']) mkdirSync(join(root, dir));
      // The fixture has no Docker daemon, package registry or privileged commands.
      const standIn = (name: string, script: string) =>
        writeFileSync(join(root, 'bin', name), '#!/bin/sh\n' + script, { mode: 0o755 });
      standIn('sudo', 'exec "$@"');
      standIn('chown', `test "$1" = 1000:1000 || exit 1
        shift
        printf '%s\\n' "$@" >> "$HOME/owned"`);
      standIn('npm', 'echo "$*" >> "$HOME/build"');
      standIn('docker', `case "$*" in
        "compose port soundwave 8888") echo "0.0.0.0:18989" ;;
        "compose up "*) case " $* " in
          *" --wait "*) exit "$START_STATUS" ;;
          *) exit 1 ;;
        esac ;;
        "compose version"|"compose config --quiet") exit 0 ;;
        *) exit 1 ;;
      esac`);
      const setup = (status = 0) => spawnSync('bash', ['setup.sh'], {
        cwd: root, encoding: 'utf8', timeout: 10000,
        env: { HOME: root, PATH: `${root}/bin:/usr/bin:/bin`, START_STATUS: String(status) },
      });
      const result = setup();
      expect(result.status).toBe(0);
      expect(readFileSync(join(root, 'build'), 'utf8').trim().split('\n')).toEqual(['ci', 'run build']);
      const config = readFileSync(join(root, '.env'), 'utf8');
      const values = new Set();
      for (const name of ['DJANGO_SECRET_KEY', 'POSTGRES_PASSWORD', 'REDIS_PASSWORD', 'SW_PASSWORD']) {
        const value = config.split('\n').find(line => line.startsWith(name + '='))?.slice(name.length + 1);
        expect(Boolean(value && value.length >= 32 && !(result.stdout + result.stderr).includes(value))).toBe(true);
        values.add(value);
      }
      expect(values.size).toBe(4);
      expect(result.stdout).toContain('http://localhost:18989');
      expect(result.stdout).not.toMatch(/123456|admin \/ soundwave/);
      const directories = ['audio', 'cache', 'data', 'backend/staticfiles'];
      expect(readFileSync(join(root, 'owned'), 'utf8').trim().split('\n').sort())
        .toEqual([...directories, 'cookies.txt'].sort());
      for (const dir of directories) {
        expect(statSync(join(root, dir)).isDirectory()).toBe(true);
      }
      const cookies = join(root, 'cookies.txt');
      expect(statSync(cookies).size).toBe(0);
      for (const file of [cookies, join(root, '.env')]) {
        expect(statSync(file).isFile()).toBe(true);
        expect(statSync(file).mode & 0o777).toBe(0o600);
      }
      writeFileSync(cookies, 'fixture');
      expect(setup().status).toBe(0);
      expect(readFileSync(cookies, 'utf8')).toBe('fixture');
      expect(readFileSync(join(root, '.env'), 'utf8') === config).toBe(true);
      const failed = setup(23);
      expect(failed.status).not.toBe(0);
      expect(failed.stdout).not.toContain('http://localhost:18989');
      rmSync(cookies);
      mkdirSync(cookies);
      expect(setup().status).not.toBe(0);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe('background workers', () => {
  const supervisor = repositoryFile('docker_assets/run.sh');
  const downloadQueue = repositoryFile('backend/config/celery.py').match(/DOWNLOAD_QUEUE_NAME = '([a-z]+)'/)?.[1];

  it('a worker consumes each queue, and no worker consumes both', () => {
    expect(downloadQueue).toBeDefined();
    const queueOptions = supervisor.match(/--queues=\S+/g);
    expect(queueOptions).toEqual(['--queues=celery', `--queues=${downloadQueue}`]);
  });

  it('the download worker is supervised with the others', () => {
    const pidLists = supervisor.match(/"\$WORKER_PID".*/g) ?? [];
    expect(pidLists.length).toBeGreaterThanOrEqual(3);
    pidLists.forEach((pidList) => expect(pidList).toContain('"$DOWNLOAD_WORKER_PID"'));
  });

  it('production can size the download worker', () => {
    expect(repositoryFile('docker-compose.prod.yml')).toContain('- DOWNLOAD_WORKER_CONCURRENCY=');
  });
});

describe('container user', () => {
  const dockerfile = repositoryFile('Dockerfile');
  const imageUser = `${dockerfile.match(/ARG APP_UID=(\d+)/)?.[1]}:${dockerfile.match(/ARG APP_GID=(\d+)/)?.[1]}`;

  it.each(['docker-compose.prod.yml', 'docker-compose.yml'])('%s runs as the user the image names', (compose) => {
    expect(repositoryFile(compose)).toContain(`user: "${imageUser}"`);
  });
});

describe('connection secrets', () => {
  // Compose cannot percent-encode, so a password pasted into a URL breaks on `/`, `?`, `#` or `@`.
  it.each(['docker-compose.prod.yml', 'docker-compose.yml'])('%s never builds a URL around a password', (compose) => {
    expect(repositoryFile(compose)).not.toMatch(/:\/\/\S*\$\{\w*PASSWORD/);
  });
});

describe('installed app', () => {
  const manifest = JSON.parse(repositoryFile('frontend/public/manifest.json'));

  it('a link shared to the app lands on a page the app has', () => {
    expect(manifest.share_target.method).toBe('GET');
    expect(repositoryFile('frontend/src/App.tsx')).toContain(`<Route path="${manifest.share_target.action}"`);
  });
});

describe('settings page', () => {
  it('every switch changes something', () => {
    const switches = repositoryFile('frontend/src/pages/SettingsPage.tsx').match(/<Switch\b[^]*?\/>/g) ?? [];

    expect(switches.length).toBeGreaterThan(0);
    expect(switches.filter((control) => !control.includes('onChange='))).toEqual([]);
  });
});

describe('questions and notices', () => {
  const sourceFiles = (readdirSync(resolve(__dirname), { recursive: true }) as string[])
    .filter((file) => /\.tsx?$/.test(file) && !file.includes('.test.'));

  it('no page falls back to the browser\'s own confirm or alert box', () => {
    const usingBrowserDialogs = sourceFiles.filter((file) =>
      /(^|[^.\w])(window\.)?(confirm|alert)\(/.test(readFileSync(join(__dirname, file), 'utf8')));

    expect(sourceFiles.length).toBeGreaterThan(100);
    expect(usingBrowserDialogs).toEqual([]);
  });
});

describe('supply chain', () => {
  const workflowDirectory = resolve(__dirname, '../../.github/workflows');
  const workflows = readdirSync(workflowDirectory).map((file) => readFileSync(join(workflowDirectory, file), 'utf8'));
  // What branch protection on main requires. Renaming one of these jobs without updating the
  // rule blocks every pull request, which is how eight dependency updates sat open for weeks.
  const REQUIRED_CHECKS = ['Code, deps & config', 'Backend tests and migration drift', 'e2e'];

  it('every action is pinned to a commit, with its version beside it', () => {
    const actions = workflows.flatMap((source) => source.match(/uses: \S+.*/g) ?? []).filter((use) => !use.includes('./'));

    expect(actions.length).toBeGreaterThan(20);
    expect(actions.filter((use) => !/uses: \S+@[0-9a-f]{40} # v\d/.test(use))).toEqual([]);
  });

  it('the checks branch protection requires are jobs that exist', () => {
    const jobNames = workflows.flatMap((source) => [
      ...(source.match(/^ {4}name: (.+)$/gm) ?? []).map((line) => line.replace(/^ {4}name: /, '')),
      ...(source.match(/^ {2}([\w-]+):$/gm) ?? []).map((line) => line.trim().replace(':', '')),
    ]);

    expect(REQUIRED_CHECKS.filter((check) => !jobNames.includes(check))).toEqual([]);
  });

  it.each(['docker-compose.prod.yml', 'docker-compose.yml'])('%s names a major version for every image it pulls', (compose) => {
    const images = repositoryFile(compose).match(/image: \S+/g) ?? [];
    const floating = images.filter((image) => !/:(main|latest|\d)/.test(image) || /:(alpine|latest)$/.test(image));

    expect(images.length).toBeGreaterThan(1);
    expect(floating).toEqual([]);
  });
});

describe('python dependency lock', () => {
  const requested = repositoryFile('backend/requirements.in');
  const lock = repositoryFile('backend/requirements.txt');
  const lockedPackages = lock.match(/^[A-Za-z0-9_.-]+==\S+ \\\n {4}--hash=sha256:[0-9a-f]{64}/gm) ?? [];
  const pinnedVersions = new Map(lockedPackages.map((entry) => {
    const [name, version] = entry.split(' ')[0].split('==');
    return [name.toLowerCase(), version] as [string, string];
  }));
  const normalised = (name: string) => name.toLowerCase().replace(/_/g, '-');
  const compileCommand = lock.match(/^# {4}(pip-compile .+)$/m)?.[1] ?? 'no pip-compile command found';

  it('every locked package is one exact version with a hash', () => {
    const requirementLines = lock.match(/^[A-Za-z0-9_.-]+\S*.*$/gm) ?? [];

    expect(lockedPackages.length).toBeGreaterThan(50);
    expect(requirementLines.length).toBe(lockedPackages.length);
  });

  it('every requested package is in the lock', () => {
    const requestedNames = (requested.match(/^[A-Za-z0-9_.-]+/gm) ?? []).map(normalised);
    const missing = requestedNames.filter((name) => !pinnedVersions.has(name));

    expect(requestedNames.length).toBeGreaterThan(20);
    expect(missing).toEqual([]);
  });

  it('the lock holds the yt-dlp version that is requested', () => {
    const requestedVersion = requested.match(/^yt-dlp(?:\[[^\]]*\])?==(\S+)$/m)?.[1];

    expect(requestedVersion).toBeDefined();
    expect(pinnedVersions.get('yt-dlp')).toBe(requestedVersion);
  });

  it('the image installs only what the lock names, checked by hash', () => {
    expect(repositoryFile('Dockerfile')).toContain('pip install --no-cache-dir --require-hashes -r requirements.txt');
  });

  it('the documented command and the yt-dlp update regenerate the lock the way it was generated', () => {
    const ytDlpUpdate = repositoryFile('.github/workflows/yt-dlp-update.yml');
    const pipToolsVersion = requested.match(/pip-tools==(\S+)/)?.[1];

    expect(requested).toContain(compileCommand);
    expect(ytDlpUpdate).toContain(compileCommand.replace('pip-compile ', 'pip-compile --quiet '));
    expect(ytDlpUpdate).toContain(`PIP_TOOLS_VERSION: '${pipToolsVersion}'`);
  });

  it('the lock is generated for the Python the image runs', () => {
    const pythonVersion = repositoryFile('backend/.python-version').trim();

    expect(lock).toContain(`autogenerated by pip-compile with Python ${pythonVersion}`);
    expect(repositoryFile('Dockerfile')).toContain(`FROM python:${pythonVersion}-slim`);
  });
});

describe('maintainability', () => {
  const MAX_SOURCE_LINES = 1000;
  const MAX_LINT_WARNINGS = 25;

  it('no source file is longer than a thousand lines', () => {
    const tooLong = (readdirSync(resolve(__dirname), { recursive: true }) as string[])
      .filter((file) => /\.tsx?$/.test(file) && !file.includes('.test.'))
      .filter((file) => readFileSync(join(__dirname, file), 'utf8').split('\n').length > MAX_SOURCE_LINES);

    expect(tooLong).toEqual([]);
  });

  it('the lint warning allowance only ever goes down', () => {
    const allowance = Number(packageJson.scripts.lint.match(/--max-warnings (\d+)/)?.[1]);

    expect(allowance).toBeLessThanOrEqual(MAX_LINT_WARNINGS);
  });
});

