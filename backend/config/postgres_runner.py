"""Require every PostgreSQL regression to be collected and pass exactly once."""
from collections import Counter
from pathlib import Path
from unittest import TextTestResult

from django.core.management.base import CommandError
from django.db import connection
from django.test.runner import DiscoverRunner
from django.test.utils import iter_test_cases


# Register new locking, schema and plan regressions by their full Django test ID.
REQUIRED = Path(__file__).with_name('postgres_tests.txt').read_text(encoding='utf-8').splitlines()


def verify_names(phase, names):
    actual = Counter(names)
    expected = Counter(REQUIRED)
    if not expected or any(count != 1 for count in expected.values()):
        raise CommandError('The PostgreSQL test list must be nonempty and contain unique IDs.')
    if actual != expected:
        raise CommandError(
            f'PostgreSQL {phase} mismatch. Missing {sorted(expected - actual)}, '
            f'unexpected or repeated {sorted(actual - expected)}'
        )


class PostgresResult(TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = []

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


class PostgresRunner(DiscoverRunner):
    def build_suite(self, test_labels=None, **kwargs):
        if connection.vendor != 'postgresql':
            raise CommandError('The PostgreSQL release tests require PostgreSQL.')
        suite = super().build_suite(test_labels or REQUIRED, **kwargs)
        verify_names('collection', (test.id() for test in iter_test_cases(suite)))
        return suite

    def get_resultclass(self):
        return PostgresResult

    def run_suite(self, suite, **kwargs):
        if connection.pg_version // 10000 != 16:
            raise CommandError('The PostgreSQL release tests require PostgreSQL 16.')
        result = super().run_suite(suite, **kwargs)
        # A skip or expected failure normally lets unittest return success.
        verify_names('successes', result.passed)
        if result.wasSuccessful():
            self.log(f'All {len(result.passed)} required PostgreSQL tests were collected and passed.')
        return result
