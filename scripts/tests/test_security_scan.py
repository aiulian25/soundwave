"""Offline contract tests for the local runner. No real scanner, installer or Docker in PATH."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'security-scan.sh'
STUB = r'''#!/bin/bash
tool=${0##*/}
echo "$tool $*" >> "$LOG"
case "$tool" in
    docker) exit "${DOCKER:-0}" ;;
    python3) exit 1 ;;
    hadolint) exit "${LINT:-0}" ;;
    gitleaks) result=${LEAKS:-clean} ;;
    trivy)
        case "$1" in
            fs) result=${FS:-clean} ;;
            image) result=${IMAGE:-clean} ;;
            config) exit "${CONFIG:-0}" ;;
        esac ;;
esac
while (( $# )); do
    if [[ "$1" == --exit-code ]]; then
        case "$result" in
            findings) exit "$2" ;;
            clean) exit 0 ;;
            *) exit "$result" ;;
        esac
    fi
    shift
done
if [[ "$tool" == gitleaks && "$result" != clean ]]; then exit 1; fi
exit 0
'''


class LocalGateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.log = self.root / 'calls'
        self.log.touch()
        self.script = self.root / 'scripts' / SCRIPT.name
        self.script.parent.mkdir()
        shutil.copyfile(SCRIPT, self.script)
        for name in ('dirname', 'mkdir', 'tee', 'grep', 'sed'):
            (self.bin / name).symlink_to(shutil.which(name))

    def install_stubs(self, *names):
        for name in names:
            path = self.bin / name
            path.write_text(STUB)
            path.chmod(0o700)

    def check(self, expected, *args, **env):
        result = subprocess.run(
            ['/bin/bash', self.script, *args], cwd=self.root, timeout=10, text=True,
            env={'PATH': str(self.bin), 'LOG': str(self.log), **env},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.assertEqual(result.returncode, expected, result.stdout)
        if expected or '--report-only' in args:
            self.assertNotIn('Security gate: PASSED', result.stdout)
        else:
            self.assertIn('Security gate: PASSED', result.stdout)
        return result.stdout

    def test_missing_and_advisory_only_cannot_pass(self):
        self.assertIn('INCOMPLETE', self.check(2, '--no-image'))
        self.install_stubs('hadolint')
        for code in ('0', '12'):
            with self.subTest(code=code):
                self.assertIn('INCOMPLETE', self.check(2, '--no-image', LINT=code))

    def test_one_missing_gate_with_other_clean(self):
        self.install_stubs('trivy')
        self.assertIn('gitleaks', self.check(2, '--no-image'))

    def test_required_runtime_errors_and_findings_are_distinct(self):
        self.install_stubs('trivy', 'gitleaks', 'docker')
        for tool in ('FS', 'LEAKS', 'IMAGE'):
            for code in ('1', '12'):
                with self.subTest(tool=tool, code=code):
                    self.assertIn('INCOMPLETE', self.check(2, **{tool: code}))
            with self.subTest(tool=tool):
                self.assertIn('FAILED', self.check(1, **{tool: 'findings'}))
        mixed = self.check(2, FS='findings', LEAKS='12')
        self.assertIn('findings', mixed)
        self.assertIn('error', mixed)

    def test_image_required_unless_explicitly_skipped(self):
        self.install_stubs('trivy', 'gitleaks')
        self.assertIn('missing=1', self.check(2))
        self.install_stubs('docker')
        self.check(0, '--no-image')
        self.assertNotIn('docker ', self.log.read_text())
        self.assertNotIn('trivy image', self.log.read_text())
        self.check(2, DOCKER='1')
        self.assertIn('clean=3 findings=0 missing=0 errors=0', self.check(0, '--image', 'local:dev'))
        self.assertIn('docker image inspect local:dev', self.log.read_text())
        self.assertIn('trivy image', self.log.read_text())

    def test_report_only_labels_missing_error_findings_and_clean(self):
        self.assertIn('REPORT ONLY', self.check(0, '--report-only', '--no-image'))
        self.install_stubs('trivy', 'gitleaks')
        for result in ('12', 'findings', 'clean'):
            with self.subTest(result=result):
                self.assertIn('REPORT ONLY', self.check(0, '--report-only', '--no-image', FS=result))

    def test_advisory_errors_do_not_block_or_install_and_strict_keeps_unfixed(self):
        self.install_stubs('trivy', 'gitleaks', 'hadolint', 'python3')
        output = self.check(0, '--no-image', LINT='12', CONFIG='12')
        self.assertIn('error', output)
        calls = self.log.read_text()
        self.assertNotIn('pip install', calls)
        self.assertIn('--ignore-unfixed', calls)
        self.assertIn('--redact', calls)
        self.log.write_text('')
        self.check(0, '--strict', '--no-image')
        calls = self.log.read_text()
        self.assertNotIn('--ignore-unfixed', calls)
        self.assertIn('--severity CRITICAL,HIGH', calls)

    def test_invalid_arguments_are_usage_errors(self):
        self.check(2, '--image')
        self.check(2, '--image', '--no-image')
        self.check(2, '--unknown')
