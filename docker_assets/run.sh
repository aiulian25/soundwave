#!/bin/bash

# Don't exit on error - we handle errors ourselves
set +e

echo "Starting SoundWave..."

# On the read-only production rootfs, HOME (used by gunicorn's control server for
# ~/.gunicorn and by some libs for caches) must point at a writable tmpfs.
export HOME=/tmp

# Determine if running in production mode
IS_PRODUCTION="false"
if [ "${DJANGO_DEBUG}" = "False" ] || [ "${DJANGO_DEBUG}" = "false" ] || [ -z "${DJANGO_DEBUG}" ]; then
    IS_PRODUCTION="true"
fi

# Ensure data directories exist and are writable
echo "Checking data directories..."
for dir in /app/data /app/audio /app/cache; do
    if [ ! -d "$dir" ]; then
        echo "Creating $dir..."
        mkdir -p "$dir" 2>/dev/null || echo "Warning: Could not create $dir"
    fi
    if [ ! -w "$dir" ]; then
        echo "ERROR: $dir is not writable. Please run: sudo chown -R 1000:1000 $dir"
    fi
done

# An upload cut off by a restart leaves its partly written file behind. Nothing is uploading
# yet, so whatever is here is such a leftover.
find "${UPLOAD_TEMP_DIR:-/app/cache/upload-tmp}" -type f -delete 2>/dev/null

# Build Redis URL with optional password
REDIS_URL="redis://${REDIS_HOST}:6379"
if [ -n "${REDIS_PASSWORD}" ]; then
    REDIS_URL="redis://:${REDIS_PASSWORD}@${REDIS_HOST}:6379"
fi
export REDIS_URL

# Wait for Redis
echo "Waiting for Redis..."
# Secrets are read from the environment, never interpolated into the source: a quote in a
# password would otherwise break (or inject into) the generated Python.
until python -c "import os, redis; redis.Redis(host=os.environ.get('REDIS_HOST', 'localhost'), port=6379, password=os.environ.get('REDIS_PASSWORD') or None).ping()" 2>/dev/null; do
    echo "Redis is unavailable - sleeping"
    sleep 3
done
echo "Redis is up!"

# Wait for PostgreSQL when the app is configured to use it.
if [ -n "${DATABASE_URL}" ] || [ -n "${POSTGRES_HOST}" ]; then
    echo "Waiting for PostgreSQL..."
    PG_RETRIES=0
    PG_MAX_RETRIES=30
    while [ $PG_RETRIES -lt $PG_MAX_RETRIES ]; do
        python - <<'PY'
import os
import sys
from urllib.parse import unquote, urlparse

try:
    import psycopg
except Exception:
    sys.exit(1)

database_url = os.environ.get('DATABASE_URL', '').strip()
host = os.environ.get('POSTGRES_HOST', '').strip() or 'localhost'
port = os.environ.get('POSTGRES_PORT', '5432').strip() or '5432'
dbname = os.environ.get('POSTGRES_DB', 'soundwave').strip() or 'soundwave'
user = os.environ.get('POSTGRES_USER', 'soundwave').strip() or 'soundwave'
password = os.environ.get('POSTGRES_PASSWORD', '').strip()

if database_url:
    # Decoded the way config/settings.py decodes it.
    parsed = urlparse(database_url)
    host = parsed.hostname or host
    port = str(parsed.port or port)
    dbname = unquote(parsed.path.lstrip('/')) or dbname
    user = unquote(parsed.username or '') or user
    password = unquote(parsed.password or '') or password

# Separate arguments, so a space or quote in the password cannot end it early.
conn = psycopg.connect(
    host=host, port=port, dbname=dbname, user=user, password=password or None, connect_timeout=3,
)
conn.close()
PY
        if [ $? -eq 0 ]; then
            echo "PostgreSQL is up!"
            break
        fi
        echo "PostgreSQL is unavailable - sleeping"
        sleep 3
        PG_RETRIES=$((PG_RETRIES + 1))
    done

    if [ $PG_RETRIES -eq $PG_MAX_RETRIES ]; then
        echo "WARNING: PostgreSQL may not be fully ready, continuing anyway..."
    fi
fi

# Apply database migrations. Migrations are authored during development and committed
# to the image; production only APPLIES them — it never generates them at boot (which
# could create ad-hoc migrations from model drift). If a migration fails, FAIL LOUDLY
# and stop; never mutate django_migrations bookkeeping. Genuine data repair belongs in
# a reviewed, one-off management command, not the entrypoint.
echo "=== Running migrations ==="
python manage.py migrate --noinput
MIGRATE_EXIT=$?
if [ $MIGRATE_EXIT -ne 0 ]; then
    echo "FATAL: database migration failed (exit code: $MIGRATE_EXIT)."
    echo "Refusing to start with an unmigrated/partial schema. Migration history is left untouched."
    echo "Investigate the migration error above, fix it, then restart the container."
    exit 1
fi
echo "=== Migrations complete ==="

# Create superuser if it doesn't exist
python manage.py shell <<'END'
import os
from user.models import Account

# Quoted heredoc + os.environ: the shell never substitutes secrets into this source.
username = os.environ.get('SW_USERNAME', 'admin')
password = os.environ.get('SW_PASSWORD', '')
if not password:
    print('SW_PASSWORD not set; skipping superuser bootstrap')
elif not Account.objects.filter(username=username).exists():
    user = Account.objects.create_superuser(username, 'admin@soundwave.local', password)
    # APP-01: force the bootstrap admin to set a new password on first login so the
    # default SW_PASSWORD cannot remain in use on an internet-exposed instance.
    user.password_change_required = True
    user.save(update_fields=['password_change_required'])
    print('Superuser created (password change required on first login)')
else:
    print('Superuser already exists')
END

# Collect static files. These are already collected into the image at build time;
# on the read-only production rootfs this re-run cannot write, so never fail on it.
python manage.py collectstatic --noinput 2>/dev/null \
    || echo "Static collection skipped (assets baked at build / read-only rootfs)"

# Run the workers, the scheduler and the web server side by side, and treat them as one unit.
# If any of them stops, stop the rest and exit, so the container's restart policy brings the
# whole thing back clean rather than leaving a healthy web server with nothing doing the work.
# Their logs go to stdout, where Docker rotates them, so they cannot fill the small /tmp.
stop_all() {
    echo "Stopping workers, scheduler and web server..."
    kill -TERM "$WORKER_PID" "$DOWNLOAD_WORKER_PID" "$BEAT_PID" "$WEB_PID" 2>/dev/null
    wait "$WORKER_PID" "$DOWNLOAD_WORKER_PID" "$BEAT_PID" "$WEB_PID" 2>/dev/null
}
trap 'stop_all; exit 0' TERM INT

# Two workers, one per queue (the routing is in backend/config/celery.py). Downloads can run
# for hours, so they get their own: everything else keeps moving while they do.
echo "Starting Celery worker..."
celery -A config worker \
    --hostname=general@%h \
    --queues=celery \
    --loglevel=info \
    --concurrency=2 \
    --max-tasks-per-child=100 \
    --time-limit=600 \
    --soft-time-limit=580 &
WORKER_PID=$!
echo "Celery worker started (PID: $WORKER_PID)"

# The download task sets its own time limits. Taking one task at a time keeps a queued
# download available to whichever process is free instead of reserved behind a long one.
echo "Starting Celery download worker..."
celery -A config worker \
    --hostname=downloads@%h \
    --queues=downloads \
    --loglevel=info \
    --concurrency="${DOWNLOAD_WORKER_CONCURRENCY:-2}" \
    --prefetch-multiplier=1 \
    --max-tasks-per-child=100 &
DOWNLOAD_WORKER_PID=$!
echo "Celery download worker started (PID: $DOWNLOAD_WORKER_PID)"

# Exactly one scheduler per container: running a second copy of this container would mean a
# second scheduler, so this deployment is single-replica by design.
echo "Starting Celery beat scheduler..."
celery -A config beat \
    --loglevel=info \
    --schedule=/tmp/celerybeat-schedule \
    --pidfile=/tmp/celerybeat.pid &
BEAT_PID=$!
echo "Celery beat started (PID: $BEAT_PID)"

# Use gunicorn in production for security and performance; runserver in development
echo "Starting Django application..."
if [ "$IS_PRODUCTION" = "true" ]; then
    echo "→ Production mode: Gunicorn"
    gunicorn config.wsgi:application \
        --bind 0.0.0.0:8888 \
        --workers 3 \
        --threads 2 \
        --timeout 120 \
        --max-requests 1000 \
        --max-requests-jitter 100 \
        --access-logfile - \
        --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(m)s %(U)s" %(s)s %(b)s' \
        --error-logfile - \
        --log-level info &
else
    echo "→ Development mode: Django runserver"
    python manage.py runserver 0.0.0.0:8888 &
fi
WEB_PID=$!

wait -n "$WORKER_PID" "$DOWNLOAD_WORKER_PID" "$BEAT_PID" "$WEB_PID"
echo "A SoundWave process stopped unexpectedly (exit code $?); restarting the container."
stop_all
exit 1
