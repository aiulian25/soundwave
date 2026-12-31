// @vitest-environment node
import { createRequire } from 'node:module';
import { spawnSync } from 'node:child_process';
import {
  chmodSync, existsSync, linkSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { build, loadConfigFromFile } from 'vite';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import packageJson from '../package.json';

const repositoryFile = (path: string) => readFileSync(resolve(__dirname, '../..', path), 'utf8');

const NODE_VERSION = repositoryFile('frontend/.node-version').trim();
const WORKFLOWS_BUILDING_THE_FRONTEND = ['docker-publish', 'e2e', 'security-scan'];

const { satisfies } = createRequire(import.meta.url)('semver') as {
  satisfies: (version: string, range: string) => boolean;
};

describe('one Node version everywhere', () => {
  it('the image builds with the pinned version', () => {
    expect(repositoryFile('Dockerfile')).toContain(`FROM node:${NODE_VERSION}-slim AS frontend`);
  });

  it.each(WORKFLOWS_BUILDING_THE_FRONTEND)('workflow %s reads the pinned version', (workflow) => {
    const source = repositoryFile(`.github/workflows/${workflow}.yml`);
    expect(source).toContain('node-version-file: frontend/.node-version');
    expect(source).not.toMatch(/node-version:/);
  });

  const lock = JSON.parse(repositoryFile('frontend/package-lock.json')).packages as Record<
    string, { optional?: boolean; engines?: { node?: string } }
  >;
  it('keeps strict installation and the published range in sync', () => {
    expect(repositoryFile('frontend/.npmrc')).toMatch(/^engine-strict=true$/m);
    expect(lock[''].engines?.node).toBe(packageJson.engines.node);
    for (const guide of ['README.md', 'frontend/README.md']) {
      expect(repositoryFile(guide)).toContain(packageJson.engines.node);
    }
  });

  it.each([
    ['22.12.0', false], ['22.13.0', true], [NODE_VERSION, true], ['23.0.0', false],
    ['24.0.0', true], ['25.0.0', false], ['26.0.0', true],
  ] as const)('compares Node %s with mandatory dependency engines', (version, supported) => {
    const incompatible = Object.entries(lock)
      .filter(([path, pkg]) => path && !pkg.optional && pkg.engines?.node && !satisfies(version, pkg.engines.node))
      .map(([path]) => path);
    expect(incompatible.length === 0, incompatible.join(', ')).toBe(supported);
    expect(satisfies(version, packageJson.engines.node)).toBe(supported);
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

describe('manual setup', () => {
  // Run the actual Quick Start block in a directory with no checkout or live settings.
  let root: string;
  let file: string;
  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), 'soundwave manual-'));
    file = join(root, '.env');
    return () => rmSync(root, { recursive: true, force: true });
  });

  const provision = (mask = '000') => {
    const step = repositoryFile('README.md').split('### Step 3:')[1].split('### Step 4:')[0];
    const recipe = step.match(/```bash\n([\s\S]*?)\n```/)![1];
    return spawnSync('bash', ['-exc', `umask ${mask}\n${recipe}`], {
      cwd: root, env: { HOME: root, PATH: '/usr/bin:/bin' }, encoding: 'utf8', timeout: 5000,
    });
  };

  it.each(['000', '022'])('creates private credentials silently under umask %s with shell tracing', mask => {
    const result = provision(mask);
    expect(result.status).toBe(0);
    const lines = readFileSync(file, 'utf8').split('\n');
    const values = new Set<string>();
    for (const key of ['SW_PASSWORD', 'DJANGO_SECRET_KEY', 'POSTGRES_PASSWORD', 'REDIS_PASSWORD']) {
      const entries = lines.filter(line => line.startsWith(key + '='));
      expect(entries.length).toBe(1);
      const value = entries[0].slice(key.length + 1);
      expect(value.length).toBeGreaterThanOrEqual(20);
      expect((result.stdout + result.stderr).includes(value)).toBe(false);
      values.add(value);
    }
    expect(values.size).toBe(4);
    expect(statSync(file).mode & 0o777).toBe(0o600);
  });

  it('corrects permissions without replacing an existing configuration', () => {
    const original = '# custom settings\r\nSW_PASSWORD=fixture-kept\r\nEXTRA=a=b';
    writeFileSync(file, original);
    chmodSync(file, 0o644);
    const result = provision();
    expect(result.status).toBe(0);
    expect(readFileSync(file, 'utf8') === original).toBe(true);
    expect(statSync(file).mode & 0o777).toBe(0o600);
    expect((result.stdout + result.stderr).includes('fixture-kept')).toBe(false);
  });

  it.each(['symlink', 'hard link', 'directory'])('refuses a %s at .env', kind => {
    const other = join(root, 'other');
    writeFileSync(other, 'keep');
    const mode = statSync(other).mode;
    if (kind === 'symlink') symlinkSync(other, file);
    else if (kind === 'hard link') linkSync(other, file);
    else mkdirSync(file);
    expect(provision().status).toBeGreaterThan(0);
    expect(readFileSync(other, 'utf8') === 'keep').toBe(true);
    expect(statSync(other).mode).toBe(mode);
  });

  it('keeps credential display commands out of the first login instructions', () => {
    const access = repositoryFile('README.md').split('### Step 5:')[1].split('\n## ')[0];
    expect(access).not.toMatch(/^\s*(?:grep|cat|echo|printenv)\b.*(?:\.env|SW_PASSWORD)/m);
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

  it.each([
    ['docker-compose.yml', 'MAX_DOWNLOAD_DURATION_SECONDS', '86400'],
    ['docker-compose.yml', 'MAX_UNFINISHED_DOWNLOADS_PER_USER', '10000'],
    ['docker-compose.yml', 'EXPORT_SCRATCH_DIR', '/app/cache/export-scratch'],
    ['docker-compose.yml', 'EXPORT_MAX_SYNC', '2'],
    ['docker-compose.yml', 'LASTFM_API_KEY', ''],
    ['docker-compose.yml', 'LASTFM_API_SECRET', ''],
    ['docker-compose.yml', 'FANART_API_KEY', ''],
    ['docker-compose.prod.yml', 'MAX_DOWNLOAD_DURATION_SECONDS', '86400'],
    ['docker-compose.prod.yml', 'MAX_UNFINISHED_DOWNLOADS_PER_USER', '10000'],
    ['docker-compose.prod.yml', 'EXPORT_SCRATCH_DIR', '/app/cache/export-scratch'],
    ['docker-compose.prod.yml', 'EXPORT_MAX_SYNC', '2'],
    ['docker-compose.prod.yml', 'LASTFM_API_KEY', ''],
    ['docker-compose.prod.yml', 'LASTFM_API_SECRET', ''],
    ['docker-compose.prod.yml', 'FANART_API_KEY', ''],
  ])('%s passes %s through, defaulting to what the application uses', (composeFile, variable, fallback) => {
    expect(repositoryFile(composeFile)).toContain(`- ${variable}=\${${variable}:-${fallback}}`);
  });

  it('the example environment switches no optional integration on', () => {
    const example = repositoryFile('.env.example');
    for (const key of ['LASTFM_API_KEY', 'LASTFM_API_SECRET', 'FANART_API_KEY']) {
      expect(example, key).toMatch(new RegExp(`^${key}=$`, 'm'));
    }
  });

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

  it('no operator script uses the retired Compose command or hands out a default login', () => {
    const scriptsIn = (directory: string) =>
      readdirSync(resolve(__dirname, '../..', directory))
        .filter((name) => name.endsWith('.sh'))
        .map((name) => join(directory, name));
    const scripts = [...scriptsIn('.'), ...scriptsIn('scripts')];

    expect(scripts).toContain('setup.sh');
    for (const script of scripts) {
      const body = repositoryFile(script);
      expect(body, script).not.toMatch(/docker-compose (down|up|build|restart)/);
      expect(body, script).not.toMatch(/default login/i);
    }
  });

  it('the README states the achievement catalog as the server defines it', () => {
    const catalog = repositoryFile('backend/stats/models.py').split('def get_achievement_details')[1];
    const thresholdsOf = (group: string) =>
      [...catalog.matchAll(new RegExp(`'${group}_\\d+': \\{[^}]*'threshold': (\\d+)`, 'g'))].map((entry) => Number(entry[1]));
    const total = [...catalog.matchAll(/^ {12}'\w+': \{'name'/gm)].length;
    const trackThresholds = thresholdsOf('tracks');
    const grouped = (value: number) => value.toLocaleString('en-US');
    const readme = repositoryFile('README.md');

    expect(total).toBeGreaterThan(30);
    expect(readme).toContain(`${total} unlockable achievements`);
    expect(readme).toContain(`View all ${total} achievements`);
    expect(readme).toContain(
      `(${grouped(Math.min(...trackThresholds))} tracks to ${grouped(Math.max(...trackThresholds))} tracks)`,
    );
  });

  it('the README sends a reader to where downloads and their errors really are', () => {
    const readme = repositoryFile('README.md');
    const searchLimit = repositoryFile('backend/playlist/views.py').match(/PLAYLIST_SEARCH_LIMIT = (\d+)/)![1];

    expect(readme).not.toContain('logs in the admin panel');
    expect(readme).toContain('Open **Activity**');
    expect(readme).toContain('(#health-logs-and-stopping)');
    expect(readme).toContain('## Health, Logs and Stopping');
    expect(readme).toContain(`a playlist search shows the first ${searchLimit} matches`);
  });

  it('the subproject guides describe only what is supported and send installers to the main README', () => {
    const multiTenant = repositoryFile('backend/user/README_MULTI_TENANT.md');
    const artwork = repositoryFile('backend/audio/README_ARTWORK.md');
    const frontend = repositoryFile('frontend/README.md');
    const startup = repositoryFile('docker_assets/run.sh');

    expect(multiTenant).not.toContain('POST   /api/user/admin/youtube-accounts/');
    expect(multiTenant).not.toContain('cookies_file');
    expect(multiTenant).not.toContain('makemigrations user channel');
    expect(artwork).not.toContain('makemigrations audio');
    expect(frontend).not.toContain('coming soon');
    expect(startup).toContain('manage.py migrate');
    for (const guide of [multiTenant, artwork]) expect(guide).toContain('](../../README.md)');
    expect(frontend).toContain('](../README.md#prerequisites)');
    expect(repositoryFile('README.md')).toContain('## Prerequisites');
  });

  it('the README tells the device library and the server upload API apart, as the code has them', () => {
    const readme = repositoryFile('README.md');
    const uploads = repositoryFile('backend/audio/models_local.py');
    const routes = repositoryFile('backend/audio/urls_local.py');
    const uploadRules = repositoryFile('backend/audio/serializers_local.py');
    const instanceBackup = repositoryFile('scripts/backup-instance.sh');

    expect(readme).toContain('### Files you add yourself');
    for (const folder of ['local_audio/', 'local_audio_covers/', 'local_playlist_covers/']) {
      expect(uploads).toContain(`upload_to='${folder}`);
      expect(readme).toContain(`\`${folder}\``);
    }
    for (const route of ['local-audio', 'local-playlists']) {
      expect(routes).toContain(`r'${route}'`);
      expect(readme).toContain(`/api/audio/${route}/`);
    }
    expect(uploadRules).toContain('max_size = 500 * 1024 * 1024');
    expect(readme).toContain('500 MB per file');
    expect(instanceBackup).toContain('-cf - audio data');
    expect(repositoryFile('frontend/src/pages/LocalFilesPageNew.tsx')).not.toContain('local-audio');
  });

  it('the README says celebrations are live only, and the app really leaves the seen flag alone', () => {
    const readme = repositoryFile('README.md');
    const usesOf = (name: string) =>
      (readdirSync(resolve(__dirname), { recursive: true }) as string[])
        .filter((file) => /\.tsx?$/.test(file) && !file.endsWith('.test.ts') && file !== 'api/client.ts')
        .filter((file) => readFileSync(resolve(__dirname, file), 'utf8').includes(name));

    expect(readme).toContain('The celebration is live only.');
    expect(readme).toContain('/api/stats/achievements/?unseen=true');
    expect(usesOf('markAchievementsSeen')).toEqual([]);
    expect(usesOf('unseen: true')).toEqual([]);
  });

  it('the scheduler starts from the schedule in code, as the README says', () => {
    const startup = repositoryFile('docker_assets/run.sh');
    const beatCommand = startup.slice(startup.indexOf('celery -A config beat'), startup.indexOf('BEAT_PID=$!'));

    expect(beatCommand).toContain('--schedule=/tmp/celerybeat-schedule');
    expect(beatCommand).not.toMatch(/--scheduler|-S |DatabaseScheduler/);
    expect(repositoryFile('backend/config/celery.py')).toContain('app.conf.beat_schedule = {');
    expect(repositoryFile('README.md')).toContain('Scheduled jobs are defined in code (`backend/config/celery.py`)');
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

  it('bundles the server translation key through upgrades and rollback, with standalone support', async () => {
    const root = mkdtempSync(join(tmpdir(), 'soundwave-version-'));
    try {
      const frontend = join(root, 'frontend');
      mkdirSync(frontend);
      symlinkSync(resolve(__dirname, '../node_modules'), join(frontend, 'node_modules'), 'dir');
      for (const file of ['vite.config.ts', 'package.json', 'src/i18n.ts', 'src/version.ts',
        'public/locales/en/translation.json', 'public/locales/ro/translation.json']) {
        mkdirSync(resolve(frontend, file, '..'), { recursive: true });
        writeFileSync(join(frontend, file), repositoryFile('frontend/' + file));
      }
      const bundle = async () => {
        const loaded = await loadConfigFromFile({ command: 'build', mode: 'production' }, join(frontend, 'vite.config.ts'));
        const result = await build({
          configFile: false, root: frontend, define: loaded!.config.define, logLevel: 'silent',
          build: { write: false, minify: false, lib: { entry: join(frontend, 'src/i18n.ts'), formats: ['cjs'] },
            rollupOptions: { external: ['i18next', 'i18next-http-backend', 'i18next-browser-languagedetector', 'react-i18next'] } },
        });
        const output = Array.isArray(result) ? result[0] : result;
        if (!('output' in output)) throw new Error('Expected a single build');
        const init = vi.fn();
        const i18n = { on: vi.fn(), use() { return this; }, init };
        new Function('require', 'module', 'exports', output.output[0].code)(() => i18n, {}, {});
        return init.mock.calls[0][0].backend.loadPath;
      };
      const standalone = await bundle();
      writeFileSync(join(frontend, 'public/locales/ro/translation.json'), '{}');
      expect(await bundle()).not.toBe(standalone);
      mkdirSync(join(root, 'backend/config'), { recursive: true });
      for (const version of ['2.1.0', '2.1.1', '2.1.0']) {
        writeFileSync(join(root, 'backend/config/version.py'), `APP_VERSION = "${version}"`);
        expect(await bundle()).toBe('/locales/{{lng}}/translation.json?v=' + version);
      }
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

describe('what ships to an installation', () => {
  const trackedUnder = (folder: string) =>
    spawnSync('git', ['ls-files', folder], { cwd: resolve(__dirname, '../..'), encoding: 'utf8' })
      .stdout.split('\n')
      .filter((file) => file && existsSync(resolve(__dirname, '../..', file)));

  it('has no second copy of the static files beside the built frontend', () => {
    expect(trackedUnder('backend/static')).toEqual([]);
    expect(repositoryFile('backend/config/settings.py')).not.toMatch(/BASE_DIR \/ 'static'/);
    expect(repositoryFile('.dockerignore')).toMatch(/^backend\/static$/m);
  });

  it('keeps design files out of the public folder and the files the app serves in it', () => {
    const publicFiles = readdirSync(resolve(__dirname, '../public'), { recursive: true }) as string[];
    const designOnly = ['icon-preview.html', 'img/GENERATE_ICONS.md', 'img/logo-app.svg', 'img/logo.svg', 'img/logo-temp.png', 'img/logo-new.png'];
    const served = ['service-worker.js', 'offline.html', 'manifest.json', 'favicon.ico', 'img/logo.png', 'img/favicon.ico', 'img/icons/icon-192x192.png', 'img/icons/apple-touch-icon.png', 'avatars/preset_1.svg'];

    for (const file of designOnly) expect(publicFiles).not.toContain(file);
    for (const file of served) expect(publicFiles).toContain(file);
    expect(readdirSync(resolve(__dirname, '../design')).sort()).toEqual(
      designOnly.map((file) => file.split('/').pop()).sort(),
    );
  });

  it('generates the complete icon set from the logo alone', () => {
    const root = mkdtempSync(join(tmpdir(), 'soundwave-icons-'));
    try {
      const output = join(root, 'frontend/public');
      mkdirSync(join(output, 'img'), { recursive: true });
      mkdirSync(join(root, 'scripts'));
      writeFileSync(join(output, 'img/logo.png'), readFileSync(resolve(__dirname, '../public/img/logo.png')));
      for (const script of ['update-logo.sh', 'generate-pwa-icons.sh']) {
        writeFileSync(join(root, 'scripts', script), repositoryFile('scripts/' + script));
      }
      const run = spawnSync('bash', ['scripts/generate-pwa-icons.sh'], { cwd: root, encoding: 'utf8' });
      expect(run.status, run.stderr).toBe(0);
      const { icons } = JSON.parse(repositoryFile('frontend/public/manifest.json'));
      const preview = repositoryFile('frontend/design/icon-preview.html');
      for (const { src, sizes } of icons) {
        expect(preview).toContain('../public' + src);
        const png = readFileSync(join(output, src));
        expect(png.subarray(0, 8).toString('hex')).toBe('89504e470d0a1a0a');
        expect(`${png.readUInt32BE(16)}x${png.readUInt32BE(20)}`).toBe(sizes);
      }
      for (const [, path] of repositoryFile('frontend/index.html').matchAll(/(?:href|content)="(\/img\/[^"]+)"/g)) {
        expect(existsSync(join(output, path)), path).toBe(true);
      }
      const ico = readFileSync(join(output, 'img/favicon.ico'));
      expect(ico.readUInt16LE(2)).toBe(1);
      expect([6, 22, 38].map(offset => [ico[offset], ico[offset + 1]])).toEqual([[16, 16], [32, 32], [48, 48]]);
      expect(readFileSync(join(output, 'favicon.ico')).equals(ico)).toBe(true);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('every image the manifest and the page name is in the public folder', () => {
    const named = [
      ...JSON.stringify(JSON.parse(repositoryFile('frontend/public/manifest.json'))).matchAll(/"(\/(?:img|avatars)\/[^"]+)"/g),
      ...repositoryFile('frontend/index.html').matchAll(/(?:href|src)="(\/(?:img|avatars)\/[^"]+)"/g),
    ]
      .map((match) => match[1].split('?')[0]);

    expect(named.length).toBeGreaterThan(5);
    for (const path of named) expect(() => statSync(resolve(__dirname, '../public', `.${path}`))).not.toThrow();
  });
});

describe('retired modules', () => {
  it('the unused splash component and the earlier preload hook stay gone, and the live prefetch stays', () => {
    const sources = readdirSync(resolve(__dirname), { recursive: true }) as string[];
    const mentioning = (name: string) =>
      sources
        .filter((file) => /\.(tsx?|css)$/.test(file) && file !== 'toolchain.test.ts')
        .filter((file) => readFileSync(resolve(__dirname, file), 'utf8').includes(name));

    expect(sources).not.toContain('components/SplashScreen.tsx');
    expect(sources).not.toContain('hooks/useAudioPreload.ts');
    for (const name of ['SplashScreen', 'useAudioPreload', 'splash-screen', 'splash-logo']) {
      expect(mentioning(name)).toEqual([]);
    }
    expect(sources).toContain('hooks/useIntelligentPrefetch.ts');
    expect(mentioning('useIntelligentPrefetch')).toContain('App.tsx');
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


describe('yt-dlp update notice and publication policy', () => {
  const updater = repositoryFile('.github/workflows/yt-dlp-update.yml');
  const security = repositoryFile('.github/workflows/security-scan.yml');
  const publish = repositoryFile('.github/workflows/docker-publish.yml');
  const filesystem = security.split('- name: Trivy filesystem gate')[1].split('  image-scan:')[0];
  const digest = publish.split('- name: Scan the pushed digest')[1].split('- name: Tag the scanned digest')[0];

  it('emits the advisory and publication limits in the actual PR body', () => {
    const command = updater.slice(updater.indexOf('gh pr create --base'), updater.indexOf('gh pr merge'));
    const notice = spawnSync('/bin/bash', ['-eu', '-c', [
      'gh() { while [[ $1 != --body ]]; do shift; done; printf "%s" "$2"; }',
      'current=1 latest=2 branch=fixture', command,
    ].join('\n')], { encoding: 'utf8', env: { PATH: '/dev/null' } });
    expect(notice.status).toBe(0);
    expect(notice.stdout).toContain('From 1 to 2');
    expect(notice.stdout).toContain('advisory');
    expect(notice.stdout).toContain('before tagging');
    expect(notice.stdout).toContain('fixable HIGH or CRITICAL');
    expect(notice.stdout).toContain('real YouTube download');
    expect(notice.stdout).toContain('required checks');
    expect(notice.stdout).not.toContain('no known CVEs');
  });

  it.each(['pull_request', 'main', 'version tag'])('models clean and synthetic findings for %s', event => {
    const pr = event === 'pull_request';
    expect(publish).toContain("tags: [ 'v*.*.*' ]");
    expect(publish).toContain('branches: [ main, master ]');
    expect(security.split('permissions:')[0]).not.toContain('tags:');
    expect(security.split('  image-scan:')[1]).toContain("if: github.event_name != 'pull_request'");
    expect(digest).toContain("if: github.event_name != 'pull_request'");
    expect(digest).toContain('steps.build-and-push.outputs.digest');
    expect(digest).toContain("exit-code: '1'");
    const codes = filesystem.match(/github.event_name == 'pull_request' && '(\d)' \|\| '(\d)'/);
    expect(codes).toBeTruthy();
    for (const [severity, fixed, blocks] of [
      ['', false, false], ['MEDIUM', true, false], ['HIGH', true, true],
      ['CRITICAL', true, true], ['HIGH', false, false],
    ] as const) {
      const matches = (step: string) => step.match(/severity: (\S+)/)?.[1].split(',').includes(severity)
        && (fixed || !step.includes('ignore-unfixed: true'));
      if (event !== 'version tag') {
        expect(matches(filesystem) && codes![pr ? 1 : 2] === '1').toBe(!pr && blocks);
      }
      expect(!pr && matches(digest)).toBe(!pr && blocks);
    }
  });
});
