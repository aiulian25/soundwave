"""
Django settings for SoundWave project.
"""

import logging
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, unquote, urlparse

# Build paths inside the project
BASE_DIR = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)

# Security settings
_SECRET_KEY_DEFAULT = 'dev-secret-key-change-in-production'
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', _SECRET_KEY_DEFAULT)
_debug_value = os.environ.get('DJANGO_DEBUG', '').lower()
if _debug_value not in ('', '0', 'false', '1', 'true'):
    raise ValueError('DJANGO_DEBUG must be true, false, 1 or 0.')
DEBUG = _debug_value in ('1', 'true')

# The entrypoint needs only the server choice, before any filesystem setup.
if __name__ == '__main__' and sys.argv[1:] == ['--debug-mode']:
    print('development' if DEBUG else 'production')
    sys.exit(0)

# Fail loudly if using the default secret key in production
if SECRET_KEY == _SECRET_KEY_DEFAULT and not DEBUG:
    raise ValueError(
        'DJANGO_SECRET_KEY environment variable must be set in production. '
        'Generate one with: python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"'
    )

# APP-01: discourage known-weak bootstrap admin passwords. The primary control is
# the forced first-run password change (Account.password_change_required); this is
# a secondary signal. It only WARNS by default — SW_PASSWORD becomes stale once the
# admin changes their password, so a hard failure on every boot would break working
# installs. Operators wanting strict enforcement can set SW_ENFORCE_STRONG_PASSWORD=true.
_WEAK_PASSWORDS = {'soundwave', 'admin', 'password', 'changeme', 'change_this_password'}
_sw_password = os.environ.get('SW_PASSWORD', '').strip().lower()
if _sw_password and _sw_password in _WEAK_PASSWORDS and not DEBUG:
    if os.environ.get('SW_ENFORCE_STRONG_PASSWORD', 'false').strip().lower() in {'1', 'true', 'yes', 'on'}:
        raise ValueError(
            'SW_PASSWORD is a known-weak default. Set a strong SW_PASSWORD '
            '(or unset SW_ENFORCE_STRONG_PASSWORD to downgrade this to a warning).'
        )
    logger.warning(
        '[Security] SW_PASSWORD is a known-weak default. The bootstrap admin '
        'will be forced to change it on first login. Set a strong SW_PASSWORD and '
        'rotate the admin password. Set SW_ENFORCE_STRONG_PASSWORD=true to hard-fail.'
    )

# ALLOWED_HOSTS configuration
# Can be set via DJANGO_ALLOWED_HOSTS env var (comma-separated).
# Falls back to SW_HOST / CORS origins and safe localhost defaults.
def _env_bool(name, default=False):
    return os.environ.get(name, 'True' if default else 'False').strip().lower() in {'1', 'true', 'yes', 'on'}


def _split_env_list(name):
    value = os.environ.get(name, '')
    return [item.strip() for item in value.split(',') if item.strip()]


def get_allowed_hosts():
    """Build ALLOWED_HOSTS from environment variables."""
    hosts = set(_split_env_list('DJANGO_ALLOWED_HOSTS'))

    # Support a wildcard host only when explicitly allowed for development.
    if '*' in hosts:
        if not DEBUG and not _env_bool('ALLOW_LOCAL_NETWORK', False):
            raise ValueError(
                'Wildcard ALLOWED_HOSTS is only allowed when DEBUG is enabled or ALLOW_LOCAL_NETWORK is true.'
            )
        return ['*']

    # Extract hostname from SW_HOST.
    sw_host = os.environ.get('SW_HOST', '')
    if sw_host:
        parsed = urlparse(sw_host)
        if parsed.hostname:
            hosts.add(parsed.hostname)

    # Extract hostnames from CORS_ORIGINS (with backward-compatible fallback).
    for origin in _split_env_list('CORS_ORIGINS') or _split_env_list('CORS_ALLOWED_ORIGINS'):
        parsed = urlparse(origin)
        if parsed.hostname:
            hosts.add(parsed.hostname)

    # Safe localhost defaults for development and health checks.
    hosts.update({'localhost', '127.0.0.1'})

    # Local-network access is opt-in and uses explicit hosts only.
    if _env_bool('ALLOW_LOCAL_NETWORK', DEBUG):
        hosts.add('host.docker.internal')
        hosts.update(_split_env_list('LOCAL_NETWORK_IPS'))

    return list(hosts)


ALLOWED_HOSTS = get_allowed_hosts()

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework.authtoken',
    'corsheaders',
    'drf_spectacular',
    'django_celery_beat',
    # SoundWave apps
    'user',
    'common',
    'audio',
    'channel',
    'playlist',
    'download',
    'task',
    'appsettings',
    'stats',
]

ROOT_URLCONF = 'config.urls'

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # Security headers (CSP, Referrer-Policy, Permissions-Policy)
    'config.security_middleware.SecurityHeadersMiddleware',
]

if os.environ.get('AUTH_DEBUG', 'false').lower() == 'true':
    MIDDLEWARE.insert(7, 'common.middleware.AuthDebugMiddleware')

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR.parent / 'frontend' / 'dist', BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database
# Use /app/data for persistent storage across container rebuilds
import os
DATA_DIR = os.environ.get('DATA_DIR', '/app/data')
if not os.path.exists(DATA_DIR):
    os.makedirs(DATA_DIR, exist_ok=True)


def _sqlite_database(path, query=''):
    options = {'timeout': 30}
    if path in (':memory:', '/:memory:'):
        path = ':memory:'
    else:
        params = parse_qs(query)
        mode = params.get('mode', [None])[-1]
        immutable = params.get('immutable', [None])[-1]
        # Only forward access modes, never arbitrary SQLite driver flags.
        flags = {}
        if mode in ('ro', 'rw', 'rwc', 'memory'):
            flags['mode'] = mode
        if immutable and immutable.lower() in ('1', 'true', 'yes', 'on'):
            flags['immutable'] = '1'
        if flags:
            path = Path(path).absolute().as_uri() + '?' + urlencode(flags)
        if mode not in ('ro', 'memory') and 'immutable' not in flags:
            options['init_command'] = 'PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL'
    return {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': path, 'OPTIONS': options}}


def _build_database_config():
    database_url = os.environ.get('DATABASE_URL', '').strip()
    postgres_host = os.environ.get('POSTGRES_HOST', '').strip()
    postgres_port = os.environ.get('POSTGRES_PORT', '5432').strip() or '5432'
    postgres_db = os.environ.get('POSTGRES_DB', '').strip() or 'soundwave'
    postgres_user = os.environ.get('POSTGRES_USER', '').strip() or 'soundwave'
    postgres_password = os.environ.get('POSTGRES_PASSWORD', '').strip()

    if database_url:
        parsed = urlparse(database_url)
        if parsed.scheme in {'postgres', 'postgresql'}:
            # A URL carries its parts percent-encoded, so a password may hold `/`, `?`, `#` or `@`.
            return {
                'default': {
                    'ENGINE': 'django.db.backends.postgresql',
                    'NAME': unquote(parsed.path.lstrip('/')) or postgres_db,
                    'USER': unquote(parsed.username or '') or postgres_user,
                    'PASSWORD': unquote(parsed.password or '') or postgres_password,
                    'HOST': parsed.hostname or postgres_host or 'localhost',
                    'PORT': str(parsed.port or postgres_port),
                    'CONN_MAX_AGE': int(os.environ.get('POSTGRES_CONN_MAX_AGE', '60')),
                    'CONN_HEALTH_CHECKS': True,
                }
            }
        if parsed.scheme == 'sqlite':
            sqlite_path = parsed.path or os.path.join(DATA_DIR, 'db.sqlite3')
            return _sqlite_database(sqlite_path, parsed.query)

    if postgres_host or os.environ.get('POSTGRES_DB') or os.environ.get('POSTGRES_USER') or os.environ.get('POSTGRES_PASSWORD'):
        return {
            'default': {
                'ENGINE': 'django.db.backends.postgresql',
                'NAME': postgres_db,
                'USER': postgres_user,
                'PASSWORD': postgres_password,
                'HOST': postgres_host or 'localhost',
                'PORT': postgres_port,
                'CONN_MAX_AGE': int(os.environ.get('POSTGRES_CONN_MAX_AGE', '60')),
                'CONN_HEALTH_CHECKS': True,
            }
        }

    return _sqlite_database(os.path.join(DATA_DIR, 'db.sqlite3'))


DATABASES = _build_database_config()

# Custom user model
AUTH_USER_MODEL = 'user.Account'

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = os.environ.get('TZ', 'UTC')
USE_I18N = True
USE_TZ = True

# Static files
STATIC_URL = '/assets/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [
    BASE_DIR.parent / 'frontend' / 'dist' / 'assets',
    BASE_DIR.parent / 'frontend' / 'dist',  # For manifest.json, service-worker.js, etc.
]

# WhiteNoise configuration
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = True
WHITENOISE_INDEX_FILE = False  # Don't serve index.html for directories
# Static files are for this application's own pages. WhiteNoise would otherwise add
# `Access-Control-Allow-Origin: *` to every one of them.
WHITENOISE_ALLOW_ALL_ORIGINS = False
WHITENOISE_MIMETYPES = {
    '.js': 'application/javascript',
    '.css': 'text/css',
}

# Media files
MEDIA_URL = '/media/'
# Ensure MEDIA_ROOT exists and is writable
MEDIA_ROOT = os.environ.get('MEDIA_ROOT', '/app/audio')
if not os.path.exists(MEDIA_ROOT):
    os.makedirs(MEDIA_ROOT, exist_ok=True)


# Check both locations before the container can collect interrupted uploads. Keep this
# settings check usable in the standalone installer, without Django or other imports.
def validate_scratch_roots(export_dir, upload_dir, media_dir, data_dir):
    media = Path(media_dir).resolve()
    data = Path(data_dir).resolve()
    export, upload = Path(export_dir), Path(upload_dir)
    for name, root in (('EXPORT_SCRATCH_DIR', export), ('UPLOAD_TEMP_DIR', upload)):
        # Linux treats //foo as /foo, but pathlib retains a distinct // anchor.
        if root.anchor != '/' or '..' in root.parts:
            raise ValueError(f'{name} must be an absolute, dedicated directory without "..".')
        if any(part.is_symlink() for part in (root, *root.parents)):
            raise ValueError(f'{name} must not traverse symbolic links.')
        if root.exists() and not root.is_dir():
            raise ValueError(f'{name} must be a directory.')
        # Standalone development uses sibling scratch directories below DATA_DIR.
        if (root in (Path('/'), Path('/tmp'), Path('/var/tmp'), Path('/app'), Path('/app/cache'))
                or root.is_relative_to(media) or media.is_relative_to(root)
                or data.is_relative_to(root) or root.is_relative_to(data / 'avatars')):
            raise ValueError(f'{name} must be dedicated to scratch and separate from persistent files.')
    if export.is_relative_to(upload) or upload.is_relative_to(export):
        raise ValueError('EXPORT_SCRATCH_DIR and UPLOAD_TEMP_DIR must not overlap.')


# Use the cache volume for large uploads and exports. /tmp is a small tmpfs in production.
EXPORT_SCRATCH_DIR = os.environ.get('EXPORT_SCRATCH_DIR', '/app/cache/export-scratch')
FILE_UPLOAD_TEMP_DIR = os.environ.get('UPLOAD_TEMP_DIR', '/app/cache/upload-tmp')
validate_scratch_roots(EXPORT_SCRATCH_DIR, FILE_UPLOAD_TEMP_DIR, MEDIA_ROOT, DATA_DIR)
try:
    os.makedirs(FILE_UPLOAD_TEMP_DIR, exist_ok=True)
except OSError:
    # Django's own startup check then names the directory it could not use.
    pass

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Cache configuration (using Redis for rate limiting, with fallback)
REDIS_HOST = os.environ.get('REDIS_HOST', 'localhost')
REDIS_PASSWORD = os.environ.get('REDIS_PASSWORD', '')
REDIS_PORT = 6379
REDIS_CELERY_DATABASE = 0
REDIS_CACHE_DATABASE = 1


def _redis_url(host, password, database_number):
    """The password is percent-encoded, which the Redis and Celery clients undo. Left raw, a
    `/`, `?`, `#` or `@` in it would end the password early and change the rest of the URL."""
    auth = f":{quote(password, safe='')}@" if password else ''
    return f'redis://{auth}{host}:{REDIS_PORT}/{database_number}'


CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': _redis_url(REDIS_HOST, REDIS_PASSWORD, REDIS_CACHE_DATABASE),
        'KEY_PREFIX': 'soundwave',
        'TIMEOUT': 3600,  # 1 hour default timeout
    }
}

# Login security settings
MAX_LOGIN_ATTEMPTS = 3  # Number of failed attempts before lockout
LOGIN_LOCKOUT_DURATION = 60 * 60  # 60 minutes in seconds
# Failed sign-ins to one account from all addresses together before its password sign-in is
# refused for LOGIN_LOCKOUT_DURATION. Addresses the account has signed in from are exempt.
ACCOUNT_MAX_LOGIN_FAILURES = 20

# Number of trusted reverse proxies in front of the app (APP-08). Controls how the
# client IP is derived from X-Forwarded-For for BOTH the custom login lockout and
# the DRF throttles. Unset means no proxy: the header is then the client's own claim and
# is ignored. Behind nginx/Cloudflare/etc. set it to the proxy hop count (usually 1).
def _env_int_or_none(name):
    raw = os.environ.get(name, '').strip()
    if raw == '':
        return None
    try:
        return int(raw)
    except ValueError:
        return None


NO_TRUSTED_PROXIES = 0
_configured_proxies = _env_int_or_none('NUM_PROXIES')
NUM_PROXIES = NO_TRUSTED_PROXIES if _configured_proxies is None else _configured_proxies
if _configured_proxies is None and not DEBUG:
    logger.warning(
        '[Security] NUM_PROXIES is not set, so X-Forwarded-For is ignored. Behind a reverse '
        'proxy every client then shares the proxy address for login lockout and rate limits: '
        'set NUM_PROXIES to the number of reverse proxies in front of this app.'
    )

# What the server contacts on its own, without anyone asking. Both default to on; an operator
# who wants a quieter instance turns them off. A person asking for lyrics still gets them.
AUTO_FETCH_LYRICS = _env_bool('AUTO_FETCH_LYRICS', True)
UPDATE_CHECK_ENABLED = _env_bool('UPDATE_CHECK_ENABLED', True)

# Token expiry settings
TOKEN_EXPIRY_HOURS = int(os.environ.get('TOKEN_EXPIRY_HOURS', 24 * 7))  # Default: 7 days
# Limits on one download. Generous: long mixes are normal, and FLAC of one can reach gigabytes.
MAX_DOWNLOAD_BYTES = int(os.environ.get('MAX_DOWNLOAD_BYTES', 4 * 1024 ** 3))
MAX_DOWNLOAD_DURATION_SECONDS = int(os.environ.get('MAX_DOWNLOAD_DURATION_SECONDS', 24 * 60 * 60))
MIN_FREE_DISK_BYTES = int(os.environ.get('MIN_FREE_DISK_BYTES', 1024 ** 3))
# Queue rows one account may hold that have not completed, counting waiting, running, failed and
# dismissed ones. Links the account adds itself are refused past it; a subscription queues what
# fits and leaves the rest for a later sync.
MAX_UNFINISHED_DOWNLOADS_PER_USER = int(os.environ.get('MAX_UNFINISHED_DOWNLOADS_PER_USER', 10_000))
# Downloading and converting one track. A small server converts a long mix at about 6x real time,
# so a three-hour mix needs half an hour; the worker's ten-minute default applies to other tasks.
DOWNLOAD_TASK_SOFT_LIMIT_SECONDS = int(os.environ.get('DOWNLOAD_TASK_SOFT_LIMIT_SECONDS', 4 * 60 * 60))
TOKEN_EXPIRY_HOURS_EXTENDED = int(os.environ.get('TOKEN_EXPIRY_HOURS_EXTENDED', 24 * 30))  # Default: 30 days (for "remember me")
# REST Framework
RATELIMIT_ENABLED = _env_bool('RATELIMIT_ENABLED', True)
RATELIMIT_DEFAULT = os.environ.get('RATELIMIT_DEFAULT', '').strip()
MEDIA_RATE_LIMIT_ENABLED = _env_bool('MEDIA_RATE_LIMIT_ENABLED', RATELIMIT_ENABLED)
MEDIA_MAX_CONCURRENT_STREAMS_USER = int(os.environ.get('MEDIA_MAX_CONCURRENT_STREAMS_USER', '20'))
MEDIA_MAX_CONCURRENT_STREAMS_IP = int(os.environ.get('MEDIA_MAX_CONCURRENT_STREAMS_IP', '30'))
MEDIA_STREAM_SLOT_TTL = int(os.environ.get('MEDIA_STREAM_SLOT_TTL', '300'))
REST_FRAMEWORK = {
    # Without this DRF falls back to session + HTTP Basic, and a Basic header skips the login
    # lockout, two-factor sign-in and CSRF on every view that declares no classes of its own.
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'common.authentication.CsrfExemptTokenAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_THROTTLE_CLASSES': [
        'common.rate_limiter.SustainedRateThrottle',
    ] if RATELIMIT_ENABLED else [],
    'DEFAULT_THROTTLE_RATES': {
        'login': '10/minute',
        'burst': '60/minute',
        'sustained': '10000/hour',  # Increased from 1000 to prevent 429 on page load
    },
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 50,
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    # APP-08: trust X-Forwarded-For only when proxies are declared (anti-spoofing).
    'NUM_PROXIES': NUM_PROXIES,
}

# CORS settings
_cors_origins = _split_env_list('CORS_ORIGINS') or _split_env_list('CORS_ALLOWED_ORIGINS')
if _cors_origins:
    CORS_ALLOWED_ORIGINS = _cors_origins
else:
    CORS_ALLOWED_ORIGINS = [
        "http://localhost:8889",
        "http://127.0.0.1:8889",
    ]
CORS_ALLOW_CREDENTIALS = True

# CSRF settings for development cross-origin access
_csrf_trusted_origins = _split_env_list('CORS_ORIGINS') or _split_env_list('CORS_ALLOWED_ORIGINS')
if _csrf_trusted_origins:
    CSRF_TRUSTED_ORIGINS = _csrf_trusted_origins
else:
    CSRF_TRUSTED_ORIGINS = [
        "http://localhost:8889",
        "http://127.0.0.1:8889",
    ]

# Origins a passkey ceremony may run from; the relying party is derived per request from
# the one the browser reports, so one install can serve several public addresses.
PASSKEY_ALLOWED_ORIGINS = [
    origin.rstrip('/')
    for origin in [*CSRF_TRUSTED_ORIGINS, os.environ.get('SW_HOST', '')]
    if origin
]

# Compatibility flag for deployment templates that expect a CSRF toggle.
# Django's CSRF protection remains enabled via middleware.
WTF_CSRF_ENABLED = _env_bool('WTF_CSRF_ENABLED', True)

# SW_HOST describes the browser-facing scheme. Compose may supply localhost
# CORS defaults even when the public site is behind an HTTPS proxy.
_sw_scheme = urlparse(os.environ.get('SW_HOST', '').strip()).scheme.lower()
_USE_SECURE_COOKIES = os.environ.get('SECURE_COOKIES', 'auto').lower()
if _USE_SECURE_COOKIES == 'auto':
    if _sw_scheme in ('http', 'https'):
        USE_SECURE_COOKIES = _sw_scheme == 'https'
    else:
        USE_SECURE_COOKIES = any(
            origin.startswith('https://') and 'localhost' not in origin
            for origin in CSRF_TRUSTED_ORIGINS
        )
elif _USE_SECURE_COOKIES in ('true', '1', 'yes'):
    USE_SECURE_COOKIES = True
else:
    USE_SECURE_COOKIES = False

# Warn about both an explicit opt-out on HTTPS and mixed HTTP/HTTPS deployments.
_has_https_origin = _sw_scheme == 'https' or any(
    o.startswith('https://') and 'localhost' not in o and '127.0.0.1' not in o
    for o in CSRF_TRUSTED_ORIGINS
)
if _has_https_origin and not USE_SECURE_COOKIES and not DEBUG:
    logger.warning(
        '[Security] An HTTPS origin is configured but Secure cookies and HSTS are '
        'DISABLED (SECURE_COOKIES=%s, SW_HOST scheme=%s). Session/CSRF cookies are being sent '
        'without the Secure flag. Set SECURE_COOKIES=true (and SW_HOST=https://..., '
        'SSL_REDIRECT=True) so cookies are Secure and HSTS is emitted.',
        _USE_SECURE_COOKIES, _sw_scheme or '(unset)',
    )

# Cookie security settings
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SECURE = USE_SECURE_COOKIES
CSRF_COOKIE_HTTPONLY = False  # SPA must read csrf cookie to send X-CSRFToken header

SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_SECURE = USE_SECURE_COOKIES
SESSION_COOKIE_HTTPONLY = True  # Prevent JavaScript access to session cookie
SESSION_COOKIE_AGE = 60 * 60 * 24 * 7  # 7 days session expiry
SESSION_COOKIE_NAME = 'sw_session'  # Non-default name to reduce fingerprinting

# Additional security settings for production
if USE_SECURE_COOKIES:
    # HSTS - tell browsers to only use HTTPS
    SECURE_HSTS_SECONDS = 31536000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    
    # Redirect HTTP to HTTPS (if behind a proxy that handles SSL)
    SECURE_SSL_REDIRECT = os.environ.get('SSL_REDIRECT', 'False') == 'True'
    
    # Proxy SSL header (for nginx/reverse proxy setups)
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Security headers
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin'
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'

# Django admin is off unless explicitly enabled: it bypasses the login lockout,
# rate limiting and forced-password-change that user.views.LoginView enforces, so an
# exposed /admin/ is an unthrottled credential-brute-force surface.
ENABLE_DJANGO_ADMIN = _env_bool('DJANGO_ENABLE_ADMIN', False)

# Spectacular settings
SPECTACULAR_SETTINGS = {
    'TITLE': 'SoundWave API',
    # Only operations that are written out and checked are described. The hooks are named, not
    # imported: this file must load on its own. They also set the version, the description and
    # the API-key sign-in (see config/api_schema.py).
    'PREPROCESSING_HOOKS': ['config.api_schema.keep_documented_operations'],
    'POSTPROCESSING_HOOKS': [
        'drf_spectacular.hooks.postprocess_schema_enums',
        'config.api_schema.describe_scope_and_version',
    ],
    # APP-06: the OpenAPI schema and Swagger UI expose the full API surface, so they
    # must not be public. Restrict both /api/schema/ and /api/docs/ to admins.
    'SERVE_PERMISSIONS': ['common.permissions.CanManageUsers'],
}

# Email settings (APP-10: email-change verification)
# Encrypts two-factor secrets; empty means DJANGO_SECRET_KEY is used (see user/two_factor.py).
TOTP_ENC_KEY = os.environ.get('TOTP_ENC_KEY', '')

EMAIL_HOST = os.environ.get('EMAIL_HOST', '').strip()
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_TIMEOUT = 10  # Bound SMTP socket waits during a profile edit.
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = _env_bool('EMAIL_USE_TLS', True)
EMAIL_USE_SSL = _env_bool('EMAIL_USE_SSL', False)
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'SoundWave <no-reply@localhost>')

if EMAIL_HOST:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
elif DEBUG:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
else:
    # No mail server configured: a no-op backend so nothing silently hangs on :25.
    EMAIL_BACKEND = 'django.core.mail.backends.dummy.EmailBackend'

# Compose and direct installations use the same default, including a blank .env value.
_email_verification = os.environ.get('EMAIL_VERIFICATION_REQUIRED', '').strip().lower()
EMAIL_VERIFICATION_REQUIRED = (
    bool(EMAIL_HOST) if _email_verification in ('', 'auto') else _env_bool('EMAIL_VERIFICATION_REQUIRED')
)
EMAIL_CHANGE_TOKEN_TTL = int(os.environ.get('EMAIL_CHANGE_TOKEN_TTL', str(30 * 60)))  # 30 minutes

# Celery settings
CELERY_BROKER_URL = _redis_url(REDIS_HOST, REDIS_PASSWORD, REDIS_CELERY_DATABASE)
CELERY_RESULT_BACKEND = CELERY_BROKER_URL
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = TIME_ZONE
CELERY_RESULT_EXPIRES = int(os.environ.get('CELERY_RESULT_EXPIRES', str(60 * 60)))

# Exports. Scratch lives on the cache volume because /tmp is a small tmpfs in production.
EXPORT_MAX_BYTES = int(os.environ.get('EXPORT_MAX_BYTES', str(2 * 1024 ** 3)))
EXPORT_MIN_FREE_BYTES = int(os.environ.get('EXPORT_MIN_FREE_BYTES', str(1024 ** 3)))
# Above this a playlist export becomes a background job instead of holding a web thread.
EXPORT_SYNC_MAX_BYTES = int(os.environ.get('EXPORT_SYNC_MAX_BYTES', str(200 * 1024 ** 2)))
EXPORT_MAX_SYNC = int(os.environ.get('EXPORT_MAX_SYNC', '2'))
EXPORT_SLOT_LIFETIME_SECONDS = 900
EXPORT_JOB_SOFT_LIMIT_SECONDS = 1800

# SoundWave settings
SW_HOST = os.environ.get('SW_HOST', 'http://localhost:8889')

# .env.example used to ship these as sample values. A copied file must not switch the
# lookups on and send track titles out under a key that was never real.
_SAMPLE_INTEGRATION_KEYS = frozenset({'your-lastfm-api-key-here', 'your-fanart-api-key-here'})


def _integration_key(name):
    value = os.environ.get(name, '').strip()
    return '' if value in _SAMPLE_INTEGRATION_KEYS else value


# Last.fm API settings
# Register for API keys at: https://www.last.fm/api/account/create
LASTFM_API_KEY = _integration_key('LASTFM_API_KEY')
LASTFM_API_SECRET = _integration_key('LASTFM_API_SECRET')

# Fanart.tv API settings
# Register for API key at: https://fanart.tv/get-an-api-key/
FANART_API_KEY = _integration_key('FANART_API_KEY')

# Security logging — log auth events and security-relevant actions
# Avoids logging sensitive personal data; focuses on events for anomaly detection
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'security': {
            'format': '[{asctime}] {levelname} {name} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'security',
        },
    },
    'loggers': {
        'django.security': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
        'security.audit': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}
