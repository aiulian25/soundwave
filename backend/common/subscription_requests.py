"""What became of a request to subscribe, kept for its owner to read back.

The API accepts a channel or playlist subscription and a worker creates it later, or finds
that it cannot. A list refresh cannot tell "not yet" from "never", so each accepted request
gets a small record in the shared cache that the worker updates once.
"""
import uuid
from contextlib import contextmanager

from django.core.cache import cache

PENDING = 'pending'
CREATED = 'created'
ALREADY_PRESENT = 'already_present'
LIMIT_REACHED = 'limit_reached'
FAILED = 'failed'
# No record: never issued, issued to another account, or older than RECORD_LIFETIME_SECONDS.
UNKNOWN = 'unknown'

RECORD_LIFETIME_SECONDS = 24 * 60 * 60


def _record_key(account_id, request_id):
    return f'subscription-request:{account_id}:{request_id}'


def open_request(account_id):
    """A new pending request for this account; returns the id that names it."""
    request_id = uuid.uuid4().hex
    cache.set(_record_key(account_id, request_id), PENDING, RECORD_LIFETIME_SECONDS)
    return request_id


def record_outcome(account_id, request_id, state):
    """Jobs queued before requests had ids carry none, and have nobody waiting."""
    if not request_id:
        return
    cache.set(_record_key(account_id, request_id), state, RECORD_LIFETIME_SECONDS)


def outcome_of(account_id, request_id):
    return cache.get(_record_key(account_id, request_id), UNKNOWN)


@contextmanager
def recording_failure(account_id, request_id):
    """Whatever stops the work, the request ends as failed; the error still reaches the worker's log."""
    try:
        yield
    except Exception:
        record_outcome(account_id, request_id, FAILED)
        raise
