"""
Rate limiting and login attempt tracking for security.
"""

from django.core.cache import cache
from django.conf import settings
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from datetime import datetime, timedelta
import hashlib


# Login attempt settings
MAX_LOGIN_ATTEMPTS = getattr(settings, 'MAX_LOGIN_ATTEMPTS', 3)
LOGIN_LOCKOUT_DURATION = getattr(settings, 'LOGIN_LOCKOUT_DURATION', 60 * 60)  # 60 minutes in seconds
# Failed sign-ins to one account from every address together. The lockout above is per
# address, and an address can be a caller's own claim (a forged X-Forwarded-For sent straight
# to the application port), so this is what bounds guessing whatever address is presented.
# Well above MAX_LOGIN_ATTEMPTS: reaching it must take an attack, not a forgetful owner.
ACCOUNT_MAX_LOGIN_FAILURES = getattr(settings, 'ACCOUNT_MAX_LOGIN_FAILURES', 20)
# An address the account signed in from is not held to the account-wide limit, so an attack
# from elsewhere does not lock the owner out of a place they already use.
KNOWN_ADDRESS_LIFETIME = 30 * 24 * 60 * 60
FIRST_FAILURE = 1


def get_client_ip(request):
    """Resolve the client IP for rate-limiting / lockout keys.

    Security (APP-08): ``X-Forwarded-For`` is client-controlled and can be spoofed
    to evade per-IP lockout/throttle. It is therefore only trusted when the
    deployment declares how many trusted proxies sit in front of the app via the
    ``NUM_PROXIES`` setting (same concept as DRF's NUM_PROXIES and Django's
    SECURE_PROXY_SSL_HEADER):

      - NUM_PROXIES unset or 0: ignore XFF entirely, use REMOTE_ADDR.
      - NUM_PROXIES = N: take the Nth entry from the right of XFF — the address our
        own trusted proxy observed, which the client cannot forge.

    Behind a reverse proxy, set NUM_PROXIES to the number of proxies so real client
    IPs are used and spoofing is prevented.
    """
    remote_addr = request.META.get('REMOTE_ADDR', '')
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    trusted_proxies = getattr(settings, 'NUM_PROXIES', None)
    forwarded_addresses = [address.strip() for address in xff.split(',') if address.strip()]

    if not trusted_proxies or not forwarded_addresses:
        return remote_addr
    return forwarded_addresses[-min(trusted_proxies, len(forwarded_addresses))]


def get_login_attempt_key(ip_address, username=None):
    """Generate cache key for login attempts."""
    # Create a composite key using IP and optionally username
    identifier = f"{ip_address}"
    if username:
        identifier = f"{ip_address}:{username}"
    key_hash = hashlib.sha256(identifier.encode()).hexdigest()
    return f"login_attempts:{key_hash}"


def get_lockout_key(ip_address, username=None):
    """Generate cache key for lockout status."""
    identifier = f"{ip_address}"
    if username:
        identifier = f"{ip_address}:{username}"
    key_hash = hashlib.sha256(identifier.encode()).hexdigest()
    return f"login_lockout:{key_hash}"


def _account_cache_key(prefix, username, ip_address=''):
    return f"{prefix}:{hashlib.sha256(f'{username}:{ip_address}'.encode()).hexdigest()}"


def _account_failures_key(username):
    return _account_cache_key('login_account_failures', username)


def _account_lockout_key(username):
    return _account_cache_key('login_account_lockout', username)


def _known_address_key(username, ip_address):
    return _account_cache_key('login_known_address', username, ip_address)


def _seconds_until(lockout_key):
    """Seconds left on a lockout, or 0 when there is none; an expired one is removed."""
    lockout_until = cache.get(lockout_key)
    if not lockout_until:
        return 0
    remaining = (lockout_until - datetime.now()).total_seconds()
    if remaining <= 0:
        cache.delete(lockout_key)
        return 0
    return int(remaining)


def _count_failure(key, window_seconds):
    """Count one more failure under this key and return the total within its window.

    The cache does the adding, so failures recorded at the same moment are each counted.
    Reading the count and writing it back let parallel guesses share one count.
    """
    cache.add(key, 0, window_seconds)
    try:
        failures = cache.incr(key)
    except ValueError:
        # The window ended between the two calls: this failure starts the next one.
        cache.set(key, FIRST_FAILURE, window_seconds)
        return FIRST_FAILURE
    # Every failure restarts the window, as it always has.
    cache.touch(key, window_seconds)
    return failures


def _record_account_failure(username):
    """Count one more failure for the account, from any address, and lock it at the limit."""
    failures_key = _account_failures_key(username)
    failures = _count_failure(failures_key, LOGIN_LOCKOUT_DURATION)
    if failures < ACCOUNT_MAX_LOGIN_FAILURES:
        return
    lockout_until = datetime.now() + timedelta(seconds=LOGIN_LOCKOUT_DURATION)
    cache.set(_account_lockout_key(username), lockout_until, LOGIN_LOCKOUT_DURATION)
    cache.delete(failures_key)


def remember_successful_login(request, username):
    """Note the address of a completed sign-in, which the account-wide limit then leaves alone."""
    cache.set(_known_address_key(username, get_client_ip(request)), True, KNOWN_ADDRESS_LIFETIME)


def is_locked_out(request, username=None):
    """
    Check if the IP/username combination is locked out, or the account is for this address.
    Returns (is_locked, remaining_seconds).
    """
    ip_address = get_client_ip(request)
    address_seconds = _seconds_until(get_lockout_key(ip_address, username))
    if address_seconds:
        return True, address_seconds
    if not username or cache.get(_known_address_key(username, ip_address)):
        return False, 0
    account_seconds = _seconds_until(_account_lockout_key(username))
    return bool(account_seconds), account_seconds


def record_failed_attempt(request, username=None):
    """
    Record a failed login attempt.
    Returns (attempt_count, is_now_locked, lockout_duration).
    """
    ip_address = get_client_ip(request)
    attempt_key = get_login_attempt_key(ip_address, username)
    lockout_key = get_lockout_key(ip_address, username)
    if username:
        _record_account_failure(username)

    attempts = _count_failure(attempt_key, LOGIN_LOCKOUT_DURATION)
    
    # Check if we should lock out
    if attempts >= MAX_LOGIN_ATTEMPTS:
        # Set lockout
        lockout_until = datetime.now() + timedelta(seconds=LOGIN_LOCKOUT_DURATION)
        cache.set(lockout_key, lockout_until, LOGIN_LOCKOUT_DURATION)
        # Clear attempt counter (will restart after lockout)
        cache.delete(attempt_key)
        return attempts, True, LOGIN_LOCKOUT_DURATION
    
    return attempts, False, 0


def clear_login_attempts(request, username=None):
    """Clear login attempts after successful login."""
    ip_address = get_client_ip(request)
    attempt_key = get_login_attempt_key(ip_address, username)
    lockout_key = get_lockout_key(ip_address, username)
    cache.delete(attempt_key)
    cache.delete(lockout_key)


def get_remaining_attempts(request, username=None):
    """Get the number of remaining login attempts."""
    ip_address = get_client_ip(request)
    attempt_key = get_login_attempt_key(ip_address, username)
    attempts = cache.get(attempt_key, 0)
    return max(0, MAX_LOGIN_ATTEMPTS - attempts)


# Custom throttle classes for DRF
class LoginRateThrottle(AnonRateThrottle):
    """Stricter rate limiting for login endpoint."""
    rate = '10/minute'  # Max 10 login requests per minute per IP
    scope = 'login'


class PasskeyRateThrottle(AnonRateThrottle):
    """Own bucket: one passkey sign-in takes two requests, which must not eat the login budget."""
    rate = '20/minute'
    scope = 'passkey'


class BurstRateThrottle(AnonRateThrottle):
    """Prevent burst attacks on anonymous endpoints."""
    rate = '30/minute'
    scope = 'burst'


class SustainedRateThrottle(UserRateThrottle):
    """Sustained rate limit for authenticated users."""
    rate = '10000/hour'  # Increased from 1000 to prevent 429 on page loads
    scope = 'sustained'


class ArtworkJobRateThrottle(UserRateThrottle):
    """Each of these requests occupies a general worker, which syncs, lyrics and exports share."""
    rate = '60/hour'
    scope = 'artwork_jobs'


# Sensitive action rate limiting for authenticated users
SENSITIVE_ACTION_MAX_ATTEMPTS = 5
SENSITIVE_ACTION_LOCKOUT_DURATION = 30 * 60  # 30 minutes


def get_sensitive_action_key(user_id, action_type):
    """Generate cache key for sensitive action attempts."""
    return f"sensitive_action:{action_type}:{user_id}"


def get_sensitive_action_lockout_key(user_id, action_type):
    """Generate cache key for sensitive action lockout."""
    return f"sensitive_lockout:{action_type}:{user_id}"


def is_sensitive_action_locked(user_id, action_type):
    """
    Check if user is locked out from a sensitive action.
    Returns (is_locked, remaining_seconds).
    """
    lockout_key = get_sensitive_action_lockout_key(user_id, action_type)
    lockout_until = cache.get(lockout_key)
    
    if lockout_until:
        now = datetime.now()
        if now < lockout_until:
            remaining = (lockout_until - now).total_seconds()
            return True, int(remaining)
        else:
            cache.delete(lockout_key)
    
    return False, 0


def record_sensitive_action_failure(user_id, action_type):
    """
    Record a failed sensitive action attempt.
    Returns (attempt_count, is_now_locked, lockout_duration).
    """
    attempt_key = get_sensitive_action_key(user_id, action_type)
    lockout_key = get_sensitive_action_lockout_key(user_id, action_type)
    
    attempts = _count_failure(attempt_key, SENSITIVE_ACTION_LOCKOUT_DURATION)
    
    if attempts >= SENSITIVE_ACTION_MAX_ATTEMPTS:
        lockout_until = datetime.now() + timedelta(seconds=SENSITIVE_ACTION_LOCKOUT_DURATION)
        cache.set(lockout_key, lockout_until, SENSITIVE_ACTION_LOCKOUT_DURATION)
        cache.delete(attempt_key)
        return attempts, True, SENSITIVE_ACTION_LOCKOUT_DURATION
    
    return attempts, False, 0


def clear_sensitive_action_attempts(user_id, action_type):
    """Clear sensitive action attempts after success."""
    attempt_key = get_sensitive_action_key(user_id, action_type)
    lockout_key = get_sensitive_action_lockout_key(user_id, action_type)
    cache.delete(attempt_key)
    cache.delete(lockout_key)


def get_sensitive_action_remaining_attempts(user_id, action_type):
    """Get remaining attempts for a sensitive action."""
    attempt_key = get_sensitive_action_key(user_id, action_type)
    attempts = cache.get(attempt_key, 0)
    return max(0, SENSITIVE_ACTION_MAX_ATTEMPTS - attempts)
