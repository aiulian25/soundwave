/**
 * Audit regression test 11, "Release gate".
 *
 * The build-and-push job is read from the publish workflow and its steps are walked as the
 * runner walks them: in order, each `if` honoured, and nothing after a step that failed.
 * Actions are replaced by stand-ins, and `docker` by a script that keeps a registry in a
 * temporary folder, so nothing is built, scanned or pushed. The `run:` scripts are the
 * workflow's own and are executed.
 */
import { execFileSync, spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

const PUBLISH_WORKFLOW = readFileSync(resolve(__dirname, '../../.github/workflows/docker-publish.yml'), 'utf8');
const PUBLISH_JOB = '  build-and-push:';
const STEPS_OF_A_JOB = '    steps:';
const STEP_START = /^ {6}- name: (.*)$/;
const STEP_VALUE = /^ {8}(id|if|uses): (.*)$/;
const STEP_SECTION = /^ {8}(with|env|run):(?: \|)?$/;
const SECTION_ENTRY = /^ {10}([\w-]+): (.*)$/;
const RUN_SCRIPT_INDENT = ' '.repeat(10);
const BLOCK_VALUE_INDENT = ' '.repeat(12);
const BLOCK_VALUE_MARKER = '|';
const EXPRESSION = /\$\{\{\s*(.+?)\s*\}\}/g;
const NOT_THIS_EVENT = /^github\.event_name != '(\w+)'$/;

const REGISTRY = 'registry.test';
const IMAGE_NAME = 'dummy/soundwave';
const PUSHED_DIGEST = `sha256:${'a'.repeat(64)}`;
const ANOTHER_DIGEST = `sha256:${'b'.repeat(64)}`;
const PUSHED_IMAGE = `${REGISTRY}/${IMAGE_NAME}@${PUSHED_DIGEST}`;
const TAGS = ['main', 'latest', '9.9.9'].map((tag) => `${REGISTRY}/${IMAGE_NAME}:${tag}`);
const PUSH = 'push';
const PULL_REQUEST = 'pull_request';

const METADATA_ACTION = 'docker/metadata-action';
const BUILD_ACTION = 'docker/build-push-action';
const SCAN_ACTION = 'aquasecurity/trivy-action';
const ACTIONS_WITHOUT_EFFECT_HERE = ['actions/checkout', 'docker/setup-buildx-action', 'docker/login-action'];
const SCAN_PASSED = '0';
const SHELL_OF_A_RUN_STEP = ['--noprofile', '--norc', '-eo', 'pipefail', '-c'];
const EXECUTABLE = 0o755;

describe('local make scan', () => {
  const makefile = resolve(__dirname, '../../Makefile');
  const make = execFileSync('/bin/sh', ['-c', 'command -v make'], { encoding: 'utf8' }).trim();
  const clean = { trivy: 0, grype: 0, hadolint: 0 };

  function scan(exits: Partial<typeof clean>, image?: string) {
    const folder = mkdtempSync(join(tmpdir(), 'local-scan-'));
    try {
      // Only stand-ins are on PATH. A missing tool cannot fall through to a real scanner.
      writeFileSync(join(folder, 'calls'), '');
      for (const [tool, code] of Object.entries(exits)) {
        writeFileSync(join(folder, tool), `#!/bin/sh
printf '%s\\n' "${tool} $*" >> calls
if [ ${code} -ne 0 ]; then echo "${tool} diagnostic" >&2; fi
exit ${code}
`, { mode: EXECUTABLE });
      }
      const args = ['-f', makefile, 'scan'];
      if (image) args.push(`IMAGE_TAG=${image}`);
      const result = spawnSync(make, args, {
        cwd: folder, env: { PATH: folder }, encoding: 'utf8', timeout: 10000,
      });
      if (result.error) throw result.error;
      const calls = readFileSync(join(folder, 'calls'), 'utf8').split('\n').filter(Boolean);
      return { ...result, calls };
    } finally {
      rmSync(folder, { recursive: true, force: true });
    }
  }

  it('fails when no required scanner ran', () => {
    const run = scan({});
    expect(run.status).toBeGreaterThan(0);
    expect(run.calls).toEqual([]);
    expect(run.stdout).toContain('Scan summary | trivy=missing | grype=missing | hadolint=missing');
  });

  it('runs the available checks but fails if even one is missing', () => {
    const run = scan({ trivy: 0, hadolint: 0 });
    expect(run.status).toBeGreaterThan(0);
    expect(run.calls).toEqual(['trivy image --exit-code 1 --severity HIGH,CRITICAL soundwave:latest', 'hadolint Dockerfile']);
    expect(run.stdout).toContain('Scan summary | trivy=passed | grype=missing | hadolint=passed');
  });

  it('passes only after all three clean checks with the requested image and thresholds', () => {
    const run = scan(clean, 'registry.test/library:fixture');
    expect(run.status).toBe(0);
    expect(run.calls).toEqual([
      'trivy image --exit-code 1 --severity HIGH,CRITICAL registry.test/library:fixture',
      'grype registry.test/library:fixture --fail-on high',
      'hadolint Dockerfile',
    ]);
    expect(run.stdout).toContain('Scan summary | trivy=passed | grype=passed | hadolint=passed');
  });

  it('propagates a simulated finding even when later checks pass', () => {
    const run = scan({ ...clean, trivy: 1 });
    expect(run.status).toBeGreaterThan(0);
    expect(run.calls).toHaveLength(3);
    expect(run.stderr).toContain('trivy diagnostic');
    expect(run.stdout).toContain('Scan summary | trivy=failed (exit 1) | grype=passed | hadolint=passed');
  });

  it('reports execution errors from installed tools, including exit 127', () => {
    const run = scan({ ...clean, grype: 7, hadolint: 127 });
    expect(run.status).toBeGreaterThan(0);
    expect(run.calls).toHaveLength(3);
    expect(run.stderr).toContain('grype diagnostic');
    expect(run.stderr).toContain('hadolint diagnostic');
    expect(run.stdout).toContain('Scan summary | trivy=passed | grype=failed (exit 7) | hadolint=failed (exit 127)');
    expect(run.stdout + run.stderr).not.toContain('not found');
  });
});

const DOCKER_STAND_IN = `#!/bin/bash
# Stands in for \`docker buildx imagetools\`, against the registry folder in REGISTRY_FOLDER.
command="$1 $2 $3"
if [ "$command" = "buildx imagetools create" ]; then
  shift 3
  tags=()
  while [ "$1" = "--tag" ]; do tags+=("$2"); shift 2; done
  digest="\${1##*@}"
  grep -qx "$digest" "$REGISTRY_FOLDER/digests" || { echo "no such manifest: $1" >&2; exit 1; }
  for tag in "\${tags[@]}"; do echo "$tag $digest" >> "$REGISTRY_FOLDER/tags"; done
  exit 0
fi
if [ "$command" = "buildx imagetools inspect" ]; then
  digest="$(awk -v tag="$4" '$1 == tag { found = $2 } END { print found }' "$REGISTRY_FOLDER/tags")"
  echo "\${TAGS_RESOLVE_TO:-$digest}"
  exit 0
fi
echo "unexpected docker call: $*" >&2
exit 64
`;

interface Step {
  name: string;
  id: string;
  if: string;
  uses: string;
  run: string;
  with: Record<string, string>;
  env: Record<string, string>;
}

interface Finding {
  image: string;
  severity: string;
}

interface JobRun {
  succeeded: boolean;
  failedStep: Step | undefined;
  stepsRun: Step[];
  scannedImages: string[];
}

const withoutQuotesOrComment = (value: string) => value.replace(/\s+#.*$/, '').replace(/^'(.*)'$/, '$1');
const actionOf = (step: Step) => step.uses.split('@')[0];

/** The job's steps, read line by line. A line this does not understand stops the test. */
function publishJobSteps(): Step[] {
  const lines = PUBLISH_WORKFLOW.split('\n');
  const stepLines = lines.slice(lines.indexOf(STEPS_OF_A_JOB, lines.indexOf(PUBLISH_JOB)) + 1);
  const steps: Step[] = [];
  let section = '';
  let blockKey = '';

  for (const line of stepLines) {
    const stepStart = STEP_START.exec(line);
    if (stepStart) {
      steps.push({ name: stepStart[1], id: '', if: '', uses: '', run: '', with: {}, env: {} });
      section = '';
      blockKey = '';
      continue;
    }
    const step = steps[steps.length - 1];
    const isBlankOrComment = line.trim() === '' || line.trim().startsWith('#');
    if (!step && isBlankOrComment) continue;
    if (!step) throw new Error(`A line before the first step of the publish job: ${line}`);

    const continuesRunScript = section === 'run' && (line.trim() === '' || line.startsWith(RUN_SCRIPT_INDENT));
    if (continuesRunScript) {
      step.run += `${line.slice(RUN_SCRIPT_INDENT.length)}\n`;
      continue;
    }
    const continuesBlockValue = blockKey !== '' && (line.trim() === '' || line.startsWith(BLOCK_VALUE_INDENT));
    if (continuesBlockValue && (section === 'with' || section === 'env')) {
      step[section][blockKey] += `${line.slice(BLOCK_VALUE_INDENT.length)}\n`;
      continue;
    }
    blockKey = '';
    if (isBlankOrComment) continue;

    const stepValue = STEP_VALUE.exec(line);
    if (stepValue) {
      step[stepValue[1] as 'id' | 'if' | 'uses'] = withoutQuotesOrComment(stepValue[2]);
      section = '';
      continue;
    }
    const stepSection = STEP_SECTION.exec(line);
    if (stepSection) {
      section = stepSection[1];
      continue;
    }
    const entry = SECTION_ENTRY.exec(line);
    if (entry && (section === 'with' || section === 'env')) {
      const startsBlockValue = entry[2] === BLOCK_VALUE_MARKER;
      step[section][entry[1]] = startsBlockValue ? '' : withoutQuotesOrComment(entry[2]);
      blockKey = startsBlockValue ? entry[1] : '';
      continue;
    }
    throw new Error(`The release gate test cannot read this line of the publish job: ${line}`);
  }
  return steps;
}

describe('the publish job, walked step by step with a scanner that reports what it is told to', () => {
  let folder: string;
  let registryFolder: string;
  let tagsResolveTo: string;

  const registryFile = (name: string) => join(registryFolder, name);
  const publishedTags = () =>
    Object.fromEntries(
      readFileSync(registryFile('tags'), 'utf8')
        .split('\n')
        .filter(Boolean)
        .map((line) => line.split(' ')),
    );

  beforeEach(() => {
    folder = mkdtempSync(join(tmpdir(), 'release-gate-'));
    registryFolder = join(folder, 'registry');
    mkdirSync(registryFolder);
    writeFileSync(registryFile('digests'), '');
    writeFileSync(registryFile('tags'), '');
    writeFileSync(join(folder, 'docker'), DOCKER_STAND_IN);
    chmodSync(join(folder, 'docker'), EXECUTABLE);
    tagsResolveTo = '';
  });

  afterEach(() => {
    rmSync(folder, { recursive: true, force: true });
  });

  function runPublishJob(event: string, findings: Finding[] = []): JobRun {
    const context: Record<string, string> = {
      'env.REGISTRY': REGISTRY,
      'env.IMAGE_NAME': IMAGE_NAME,
      'github.event_name': event,
    };
    const scannedImages: string[] = [];
    const isPublishingEvent = event !== PULL_REQUEST;

    const evaluated = (text: string) =>
      text.replace(EXPRESSION, (_whole, expression: string) => {
        if (!(expression in context)) throw new Error(`The release gate test has no value for ${expression}`);
        return context[expression];
      });
    const evaluatedAll = (values: Record<string, string>) =>
      Object.fromEntries(Object.entries(values).map(([key, value]) => [key, evaluated(value)]));

    const conditionHolds = (condition: string) => {
      if (condition === '') return true;
      const excludedEvent = NOT_THIS_EVENT.exec(condition);
      if (!excludedEvent) throw new Error(`The release gate test does not know the condition: ${condition}`);
      return event !== excludedEvent[1];
    };

    const describeTheImage = (step: Step) => {
      context[`steps.${step.id}.outputs.tags`] = TAGS.join('\n');
      context[`steps.${step.id}.outputs.labels`] = '';
      return true;
    };
    const buildTheImage = (step: Step) => {
      context[`steps.${step.id}.outputs.digest`] = isPublishingEvent ? PUSHED_DIGEST : '';
      if (!isPublishingEvent) return true;
      writeFileSync(registryFile('digests'), `${PUSHED_DIGEST}\n`);
      const tagsGivenToTheBuild = step.with.tags === undefined ? [] : TAGS;
      writeFileSync(registryFile('tags'), tagsGivenToTheBuild.map((tag) => `${tag} ${PUSHED_DIGEST}\n`).join(''));
      return true;
    };
    const scanTheImage = (step: Step) => {
      const inputs = evaluatedAll(step.with);
      const image = inputs['image-ref'];
      scannedImages.push(image);
      const isInTheRegistry = readFileSync(registryFile('digests'), 'utf8').includes(image.split('@')[1] ?? image);
      if (!isInTheRegistry) return false;
      const severitiesReported = (inputs.severity ?? '').split(',');
      const isReported = (finding: Finding) => finding.image === image && severitiesReported.includes(finding.severity);
      const exitCode = findings.some(isReported) ? (inputs['exit-code'] ?? SCAN_PASSED) : SCAN_PASSED;
      return exitCode === SCAN_PASSED;
    };
    const standIns: Record<string, (step: Step) => boolean> = {
      [METADATA_ACTION]: describeTheImage,
      [BUILD_ACTION]: buildTheImage,
      [SCAN_ACTION]: scanTheImage,
      ...Object.fromEntries(ACTIONS_WITHOUT_EFFECT_HERE.map((action) => [action, () => true])),
    };

    const runTheAction = (step: Step) => {
      const standIn = standIns[actionOf(step)];
      if (!standIn) throw new Error(`The release gate test has no stand-in for ${step.uses}`);
      return standIn(step);
    };
    const runTheScript = (step: Step) => {
      const environment = {
        ...evaluatedAll(step.env),
        PATH: `${folder}:${process.env.PATH}`,
        REGISTRY_FOLDER: registryFolder,
        TAGS_RESOLVE_TO: tagsResolveTo,
        GITHUB_STEP_SUMMARY: join(folder, 'summary.md'),
      };
      return spawnSync('bash', [...SHELL_OF_A_RUN_STEP, step.run], { env: environment }).status === 0;
    };

    const stepsRun: Step[] = [];
    let failedStep: Step | undefined;
    for (const step of publishJobSteps()) {
      const isSkipped = failedStep !== undefined || !conditionHolds(step.if);
      if (isSkipped) continue;
      stepsRun.push(step);
      const succeeded = step.uses ? runTheAction(step) : runTheScript(step);
      if (!succeeded) failedStep = step;
    }
    return { succeeded: failedStep === undefined, failedStep, stepsRun, scannedImages };
  }

  it('publishes only the Linux AMD64 image', () => {
    const builds = publishJobSteps().filter(step => actionOf(step) === BUILD_ACTION);
    expect(builds.map(step => step.with.platforms)).toEqual(['linux/amd64']);
  });

  it('reads a build, a scan and a tagging script out of the job, in that order', () => {
    const steps = publishJobSteps();
    const build = steps.findIndex((step) => actionOf(step) === BUILD_ACTION);
    const scan = steps.findIndex((step) => actionOf(step) === SCAN_ACTION);
    const tagging = steps.findIndex((step) => step.run.includes('imagetools create'));

    expect(build).toBeGreaterThan(-1);
    expect(scan).toBeGreaterThan(build);
    expect(tagging).toBeGreaterThan(scan);
  });

  it.each(['HIGH', 'CRITICAL'])('a %s finding in the pushed digest stops the job and nothing is tagged', (severity) => {
    const job = runPublishJob(PUSH, [{ image: PUSHED_IMAGE, severity }]);

    expect(job.succeeded).toBe(false);
    expect(actionOf(job.failedStep!)).toBe(SCAN_ACTION);
    expect(job.stepsRun.filter((step) => step.run !== '')).toEqual([]);
    expect(publishedTags()).toEqual({});
  });

  it('a clean scan publishes every tag at exactly the digest that was scanned', () => {
    const job = runPublishJob(PUSH);

    expect(job.succeeded).toBe(true);
    expect(job.scannedImages).toEqual([PUSHED_IMAGE]);
    expect(publishedTags()).toEqual(Object.fromEntries(TAGS.map((tag) => [tag, PUSHED_DIGEST])));
    expect(readFileSync(join(folder, 'summary.md'), 'utf8')).toContain(PUSHED_DIGEST);
  });

  it('a finding in some other digest does not hold this image back', () => {
    const job = runPublishJob(PUSH, [{ image: `${REGISTRY}/${IMAGE_NAME}@${ANOTHER_DIGEST}`, severity: 'CRITICAL' }]);

    expect(job.succeeded).toBe(true);
    expect(Object.keys(publishedTags())).toEqual(TAGS);
  });

  it('a finding below the gate does not hold the image back', () => {
    const job = runPublishJob(PUSH, [{ image: PUSHED_IMAGE, severity: 'MEDIUM' }]);

    expect(job.succeeded).toBe(true);
  });

  it('a tag that resolves to another digest fails the job', () => {
    tagsResolveTo = ANOTHER_DIGEST;

    const job = runPublishJob(PUSH);

    expect(job.succeeded).toBe(false);
    expect(job.failedStep!.run).toContain('imagetools inspect');
  });

  it('a pull request pushes, scans and tags nothing', () => {
    const job = runPublishJob(PULL_REQUEST, [{ image: PUSHED_IMAGE, severity: 'CRITICAL' }]);

    expect(job.succeeded).toBe(true);
    expect(job.scannedImages).toEqual([]);
    expect(publishedTags()).toEqual({});
    expect(readFileSync(registryFile('digests'), 'utf8')).toBe('');
    expect(existsSync(join(folder, 'summary.md'))).toBe(false);
  });
});
