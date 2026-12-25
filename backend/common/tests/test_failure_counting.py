"""Failures recorded at the same moment are each counted, so a burst cannot outrun a lockout.

Run: python manage.py test common.tests.test_failure_counting --settings=config.settings_test
"""
import sys
import threading
from unittest import mock

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase

from common.rate_limiter import (
    SENSITIVE_ACTION_MAX_ATTEMPTS,
    is_sensitive_action_locked,
    record_failed_attempt,
    record_sensitive_action_failure,
)

PARALLEL_FAILURES = 60
# Above the burst, so every failure is counted and none starts a lockout that resets the count.
NO_LOCKOUT_IN_REACH = PARALLEL_FAILURES * 10
# Makes threads change places as often as the interpreter allows.
SHORTEST_SWITCH_INTERVAL_SECONDS = 1e-6
ACCOUNT_ID = 4242
ACTION = 'counted_action'


def in_parallel(record_failure, times):
    """Call `record_failure` from `times` threads released together; returns what each got back."""
    start_together = threading.Barrier(times)
    results = []

    def record_one():
        start_together.wait()
        results.append(record_failure())

    threads = [threading.Thread(target=record_one) for _ in range(times)]
    usual_interval = sys.getswitchinterval()
    sys.setswitchinterval(SHORTEST_SWITCH_INTERVAL_SECONDS)
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(usual_interval)
    return results


class ParallelFailureCountingTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def assert_each_failure_counted_once(self, counts):
        self.assertEqual(sorted(counts), list(range(1, PARALLEL_FAILURES + 1)))

    def test_parallel_sign_in_failures_are_each_counted(self):
        request = RequestFactory().post('/api/user/login/', REMOTE_ADDR='203.0.113.7')
        with mock.patch('common.rate_limiter.MAX_LOGIN_ATTEMPTS', NO_LOCKOUT_IN_REACH):
            results = in_parallel(lambda: record_failed_attempt(request), PARALLEL_FAILURES)

        self.assert_each_failure_counted_once([attempts for attempts, _locked, _duration in results])

    def test_parallel_sensitive_action_failures_are_each_counted(self):
        with mock.patch('common.rate_limiter.SENSITIVE_ACTION_MAX_ATTEMPTS', NO_LOCKOUT_IN_REACH):
            results = in_parallel(lambda: record_sensitive_action_failure(ACCOUNT_ID, ACTION), PARALLEL_FAILURES)

        self.assert_each_failure_counted_once([attempts for attempts, _locked, _duration in results])

    def test_a_burst_as_large_as_the_limit_locks_the_action(self):
        in_parallel(lambda: record_sensitive_action_failure(ACCOUNT_ID, ACTION), SENSITIVE_ACTION_MAX_ATTEMPTS)

        locked, _remaining_seconds = is_sensitive_action_locked(ACCOUNT_ID, ACTION)
        self.assertTrue(locked)
