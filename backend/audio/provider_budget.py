"""Bound interactive provider I/O, including slow DNS and trickling responses."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import BoundedSemaphore
from time import monotonic

import requests
from rest_framework.exceptions import APIException, ValidationError


class ProviderUnavailable(APIException):
    status_code = 503
    default_detail = 'Provider unavailable. Try again later.'


class ProviderTimeout(APIException):
    status_code = 504
    default_detail = 'Provider timed out. Try again.'


_pool = ThreadPoolExecutor(max_workers=4)
_slots = BoundedSemaphore(4)


class SearchBudget:
    def __init__(self):
        self.deadline = monotonic() + 8

    def remaining(self):
        left = self.deadline - monotonic()
        if left <= 0:
            raise ProviderTimeout()
        return left

    def get(self, session, url, **kwargs):
        left = self.remaining()
        if not _slots.acquire(blocking=False):
            raise ProviderUnavailable()
        try:
            future = _pool.submit(
                session.get, url, **kwargs, allow_redirects=False,
                timeout=(min(2, left), min(4, left)),
            )
        except BaseException:
            _slots.release()
            raise
        # A running request may outlive its caller. Keep its slot until it exits.
        future.add_done_callback(lambda _: _slots.release())
        try:
            response = future.result(timeout=self.remaining())
        except (TimeoutError, requests.Timeout) as exc:
            raise ProviderTimeout() from exc
        except requests.RequestException as exc:
            raise ProviderUnavailable() from exc
        self.remaining()
        if response.status_code in (408, 504):
            raise ProviderTimeout()
        if response.status_code not in (200, 404):
            raise ProviderUnavailable()
        return response


def validate_search(*terms):
    if any(len(term or '') > 512 for term in terms):
        raise ValidationError('Shorten the search to 512 characters per field.')
