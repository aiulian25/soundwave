# SoundWave

![SoundWave Banner](https://img.shields.io/badge/SoundWave-Audio%20Archive-5C6BC0?style=for-the-badge)
[![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?style=for-the-badge&logo=docker)](https://www.docker.com/)
[![License](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)](LICENSE)

**SoundWave** is a self-hosted audio archiving and streaming platform inspired by TubeArchivist. Download, organize, and enjoy your YouTube audio collection offline through a beautiful dark-themed web interface.

## Screenshots

<p align="center">
  <img src="docs/screenshots/hero.png" alt="SoundWave — library, now-playing and live visualizer" width="900">
</p>

<table>
  <tr>
    <td width="33%"><img src="docs/screenshots/home.png" alt="Home"><br/><sub><b>Home</b></sub></td>
    <td width="33%"><img src="docs/screenshots/search.png" alt="Search"><br/><sub><b>Search</b></sub></td>
    <td width="33%"><img src="docs/screenshots/history.png" alt="Listening History"><br/><sub><b>Listening History</b></sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/smart.png" alt="Smart Playlists"><br/><sub><b>Smart Playlists</b></sub></td>
    <td><img src="docs/screenshots/analytics.png" alt="Analytics"><br/><sub><b>Analytics</b></sub></td>
    <td><img src="docs/screenshots/achievements.png" alt="Achievements"><br/><sub><b>Achievements</b></sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/channels.png" alt="Channels"><br/><sub><b>Channels</b></sub></td>
    <td><img src="docs/screenshots/playlists.png" alt="Playlists"><br/><sub><b>Playlists</b></sub></td>
    <td><img src="docs/screenshots/offline.png" alt="Offline Manager"><br/><sub><b>Offline (PWA)</b></sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/lyrics_synced.png" alt="Synced lyrics with timestamps"><br/><sub><b>Synced lyrics</b></sub></td>
    <td><img src="docs/screenshots/lyrics_fetch.png" alt="Fetching lyrics"><br/><sub><b>Lyrics fetch</b></sub></td>
    <td><img src="docs/screenshots/settings.png" alt="Settings"><br/><sub><b>Settings</b></sub></td>
  </tr>
</table>

<sub>UI previews shown with placeholder data only (no real titles, artwork, or personal data).</sub>

## Features

### Core Features
- **Audio-Only Downloads** - Extract high-quality audio from YouTube using yt-dlp
- **Original Quality, No Conversion** - Downloads keep the audio exactly as YouTube supplies it (usually Opus), so they finish quickly and lose nothing. Converting to AAC, Opus 96 kbps or FLAC is a setting; it takes longer and cannot improve the sound. Opus plays in Chrome, Edge, Firefox and Safari 18.4 or newer
- **Smart Organization** - Index audio files with full metadata (title, artist, duration, etc.)
- **Fast Search** - Find tracks, playlists and channels by title, artist or channel. Tracks and channels load one page at a time; a playlist search shows the first 50 matches, so narrow the search if yours is missing
- **Built-in Player** - Stream your collection directly in the browser
- **Auto-Play / Continuous Playback** - Automatically plays next track in queue
- **Repeat Modes** - Repeat one track, repeat all, or normal playback
- **Shuffle** - Smart shuffle and regular shuffle modes
- **Channel Subscriptions** - Subscribe to YouTube channels and automatically download new audio
- **Playlists** - Create custom playlists or sync YouTube playlists
- **Force Recheck** - Verify missing files in a playlist and repair playable tracks left without a file by a restore. Ignored restore entries and private or deleted videos stay untouched.
- **Smart Playlists** - Dynamic auto-updating playlists based on rules (Most Played, Recently Added, Genre filters, and more)
- **Ratings** - Give a track one to five stars from its menu or from the player's details; smart playlists can use them ("rating is at least 4")
- **Multi-Language UI** - Full English and Romanian translations across all pages

### Analytics & Achievements
- **Achievements System** - 36 unlockable achievements across 6 categories (Tracks, Hours, Streaks, Artists, Channels, Special)
- **Listening Streaks** - Track daily listening streaks with visual weekly activity grid
- **Yearly Wrapped** - Spotify-style year-in-review with top artists, tracks, and personalized insights
- **Achievement Notifications** - Real-time celebration popup with confetti when unlocking achievements
- **Listening History** - Complete history of played tracks with "On This Day" memories
- **Analytics Dashboard** - Detailed listening insights, genre breakdown, peak hours, and more

### Lyrics Features
- **Synced Lyrics** - Display lyrics in sync with music playback (online & offline)
- **LRC Upload** - Upload your own .lrc files for synced lyrics
- **Lyrics Search** - Search and apply lyrics from LRCLIB database
- **Persistent Lyrics** - Uploaded lyrics are saved permanently with the track

Manual lyrics edits at `/api/audio/{id}/lyrics/` and `/api/audio/lyrics/{id}/` accept text fields up to 1,048,576 characters each, an instrumental flag and a language of up to 10 characters. PATCH preserves omitted values. The server records the source and upload filename. Empty suggestions require an explicit instrumental selection. LRC uploads need at least one timestamp with text. Invalid replacements return HTTP 400 and leave saved lyrics intact.

Clearing listening history removes the selected plays and recalculates daily totals. Lifetime play counts and existing awards remain. To recognize lost replies, the server retains only the account and event UUID as a receipt until the account is deleted. Retrying an already cleared play returns HTTP 200 with `{"cleared": true}` when the track exists. A genuinely unsent offline play still counts on first delivery, even if it predates a clear. Clients without an event UUID count on each submission.

Before applying stats migration 0006, pause listening writes and history or track deletion until all processes use the new version. It copies existing event identities. Previously deleted identities cannot be reconstructed. Keep the additive table on code rollback, since reversing the schema discards receipts.

### Export & Download

Track exports preview stored pictures from this server. Select a picture with its track-specific `artwork_id` or omit the ID for the best available copy. Legacy `artwork_url` requests reuse matching local images before trying a permitted remote URL.

Queued playlist exports use the downloaded tracks and order present when the worker starts. Changes made while waiting can change the contents and progress total. The worker checks ownership, the 50-track limit, estimated size and available space again, including room for the largest temporary conversion. If the playlist no longer fits, reduce it or free space and request a new export.

- **Export Dialog** - Export tracks as MP3 or FLAC with embedded metadata
- **Embedded Lyrics** - Export with synced lyrics (SYLT for MP3, LRC for FLAC)
- **Embedded Artwork** - Include album art in exported files
- **Quality Selection** - Export the audio as it is stored, or re-encode MP3 at 320, 192 or 128 kbps

### PWA & Offline Features
- **PWA Support** - Install as mobile/desktop app with rounded app icon
- **Full Offline Playback** - Cache playlists with audio, lyrics, and metadata for offline use
- **Background Caching** - Non-blocking progress indicator while caching
- **Media Session Artwork** - Album art in system notifications (all browsers)
- **Battery Efficient** - The server does the heavy work, and the frontend asks only for what is on screen: playback position every 15 seconds while something is playing here or on another device, and download activity only while its panel is open
- **Configurable Sync** - Optional cross-device playback sync (can be disabled in settings)

### Visual & UI
- **Dark Theme** - Beautiful Material Design dark UI
- **Audio Visualizer** - Choose from 16 themes including Radial Metallic (default), Bars Classic, Flower and Oscilloscope. Previews illustrate the palette and shape. Live canvas glow is disabled on small screens, and reduced motion stops animation.
- **Responsive Grid** - 2-column layout on mobile, scales to 4 columns on desktop
- **Offline Fallbacks** - Album art fallback icons when offline

### Other Features
- **Statistics** - Track plays, downloads, and library stats
- **User Management** - Multi-user support with authentication
- **Background Tasks** - Celery-powered async downloads and updates
- **Persistent Storage** - Data survives container rebuilds
- **Smart Error Handling** - Automatically skips permanently unavailable videos (copyright blocked, private, removed)
- **Deleted Video Detection** - Detects `[Deleted video]` / `[Private video]` entries from YouTube, skips download attempts, and preserves locally-kept copies
- **Admin User Management** - Account deletion preserves shared files and warns about incomplete [file cleanup](backend/user/README_MULTI_TENANT.md#reconcile-incomplete-cleanup)
- **Last login** - After user migration 0019, only sign-ins set this date. Earlier values could reflect ordinary edits and are archived for rollback. Reversing restores the archived date for existing accounts and uses the recorded login or creation date for accounts added since the upgrade.

## Architecture

- **Backend**: Django REST Framework (Python)
- **Frontend**: React + TypeScript + Material-UI
- **Database**: PostgreSQL (SQLite fallback for local development)
- **Search**: database queries, with no separate search engine to run
- **Task Queue**: Celery + Redis
- **Audio Extraction**: yt-dlp + FFmpeg
- **Containerization**: Docker

## Prerequisites

**New SoundWave Docker releases support Linux AMD64 (x86-64) only.** This requirement applies to the server running the published image. You can still listen from a phone, tablet or desktop browser.

- **Docker** (version 20.10+) and **Docker Compose V2** (`docker compose`, not the old `docker-compose`)
- **Python 3** on the host (for generating secrets in Step 3 — usually pre-installed)
- 2-4GB available RAM (the idle stack measured about 580 MiB, on a small library with nothing downloading)
- Dual-core CPU (quad-core recommended)
- Storage space for your audio library
- **YouTube cookies** from a signed-in browser session, ideally a secondary Google account. Downloads need them: see [YouTube Cookies](#youtube-cookies-required-for-downloads)

## Quick Start

### Step 1: Download Files

```bash
# Create a directory for SoundWave
mkdir soundwave && cd soundwave

# Download docker-compose.yml
wget https://raw.githubusercontent.com/aiulian25/soundwave/main/docker-compose.prod.yml -O docker-compose.yml
```

### Step 2: Create Data Directories

**Important:** Docker needs these directories and files to exist before starting.

```bash
# Create directories
mkdir -p ./audio ./cache ./data

# cookies.txt holds the YouTube session that downloads need. An empty file lets
# SoundWave start; add real cookies before downloading (see "YouTube Cookies" below).
touch ./cookies.txt

# Set permissions for container user (1000:1000); cookies.txt must stay private and writable
sudo chown 1000:1000 ./audio ./cache ./data ./cookies.txt
sudo chmod 600 ./cookies.txt
```

For new or existing installations, the setup script checks the mount types and verifies permissions. It adjusts only the mount roots and the cookie file. Review existing nested files separately if their ownership differs. Stop if setup reports any error.
```bash
wget https://raw.githubusercontent.com/aiulian25/soundwave/main/setup-dirs.sh
chmod +x setup-dirs.sh
./setup-dirs.sh
```

### Step 3: Create Environment File

Run this as the account that manages SoundWave, in a directory only trusted users can modify. It creates a private `.env` for a new installation. On an existing installation it sets owner-only permissions without changing any values. Stop if the check fails.

```bash
python3 -I - <<'PY'
import os
import stat
from secrets import token_urlsafe

try:
    fd = os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    created = True
except FileExistsError:
    if not stat.S_ISREG(os.lstat(".env").st_mode):
        raise SystemExit("Refusing a link or special file at .env")
    fd = os.open(".env", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    created = False

with os.fdopen(fd, "w" if created else "r") as env:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
        raise SystemExit(".env must be a regular file you own with no other links")
    os.fchmod(fd, 0o600)
    if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
        raise SystemExit("Could not verify private permissions on .env")
    if created:
        env.write(f"""SW_HOST=http://localhost:8889
SW_USERNAME=admin
SW_PASSWORD={token_urlsafe(16)}
REDIS_HOST=soundwave-redis
REDIS_PASSWORD={token_urlsafe(24)}
TZ=UTC
DJANGO_SECRET_KEY={token_urlsafe(50)}
POSTGRES_DB=soundwave
POSTGRES_USER=soundwave
POSTGRES_PASSWORD={token_urlsafe(32)}
""")
print("Created .env (600)" if created else "Existing .env values preserved (600)")
PY
```

Review the file privately before starting. Set `SW_HOST` to the address you use to reach the server and adjust `TZ` as needed. See [Environment Variables](#environment-variables) for `DJANGO_ALLOWED_HOSTS` and optional integration keys. If an existing file is incomplete, recover the missing values from your private records.

**Already installed with earlier instructions?** Rerun Step 3 to restrict the existing `.env` to its owner (mode `600`). If someone else could read the file or a terminal transcript, rotate the affected credentials.

- Change an exposed admin password in Settings. Editing `SW_PASSWORD` does not change an existing account.
- For PostgreSQL and Redis, keep [rotate-secrets.sh](scripts/rotate-secrets.sh) and [rotate_secrets.py](scripts/rotate_secrets.py) together in the installation's `scripts/` directory. Follow [Rotating service passwords](docs/BACKUP_RESTORE.md#rotating-service-passwords) with `-f docker-compose.yml`. Editing `.env` alone cannot change an existing database password.
- Plan recovery for two-factor accounts before replacing `DJANGO_SECRET_KEY` or `TOTP_ENC_KEY`. A key change can make their secrets unreadable.

### Step 4: Start SoundWave

```bash
docker compose up -d
```

Docker will automatically create the `pg_data` volume for PostgreSQL data. No manual volume creation is needed.

### Step 5: Access the Application

- **URL:** http://localhost:8889
- **Username:** `admin`
- **Initial password:** open `.env` privately in a local editor and use `SW_PASSWORD` for the first login. Keep it out of terminal output, logs and screenshots.

> **First login:** You'll be **required to set a new admin password** before you can use the app — the initial `SW_PASSWORD` cannot remain in use. Choose something strong and memorable.

Wait about a minute on first start — PostgreSQL needs time to initialize before SoundWave starts.

**Upgrading from a version with Elasticsearch:** nothing used it, so it is no longer part of the stack, and `ELASTIC_PASSWORD` can go from your `.env`. Its old container and `es_data` volume stay on your host until you choose to remove them; `docker compose up -d --remove-orphans` removes the container, and `docker volume ls` shows the volume.

## Backups and Recovery

Settings > Backup exports one account's library definition and downloads the audio again, so it cannot bring back deleted or private videos, your own lyrics or your history. For a real backup of everything, use `scripts/backup-instance.sh`. [docs/BACKUP_RESTORE.md](docs/BACKUP_RESTORE.md) covers what is included, restoring, upgrading and going back.

Restore saves download jobs together with the library. If Settings reports a delay, the scheduler retries pending work every 15 minutes in batches of up to 50. You can leave the page without importing again.

Restore preview checks how many new channels, playlists and download jobs will fit in the destination account. Matching channel and playlist IDs use no extra slots. Apply checks again before saving anything. If the import would exceed a limit, SoundWave refuses the whole transfer. Ask an administrator to review the channel or playlist limit, or wait for downloads to finish if the queue is full, then preview again.

For an older interrupted restore, replace `USERNAME` below with the destination username. Preview the count first. Applying the command queues tracks with an empty file path and no matching job for the scheduler. It skips known private and deleted titles, ignored tracks and existing files. It queues only what fits and reports how many jobs were deferred by the account limit. Run it again after space becomes available. Older entries do not record why a job is missing, so review the account before applying. Omitting `--owner` checks all accounts.

```bash
docker exec soundwave python manage.py reconcile_restore_downloads --owner USERNAME
docker exec soundwave python manage.py reconcile_restore_downloads --owner USERNAME --apply
```

If an older restore shows the wrong number of downloaded tracks, preview a recount first. The command reports links between a playlist and a track from different accounts before checking files. Each warning gives the database IDs of the link, playlist, track and both owners. `--owner` selects the playlist owner. Omit it to check every account.

```bash
docker exec soundwave python manage.py rebuild_playlist_counts --owner USERNAME
docker exec soundwave python manage.py rebuild_playlist_counts --owner USERNAME --apply
```

Review any warnings before applying the recount. `--apply` updates local counts and file availability for matching tracks in batches of 100 playlists. It preserves YouTube scan totals, leaves mismatched links and audio files untouched and starts no downloads. Browsing and playlist exports skip mismatched links. Settings backup still refuses them until an administrator reviews and corrects the links. Django admin requires the same owner for both sides and keeps the owner read-only while a playlist or track has memberships.

## Administrator API reference

Sign in as an administrator and open `/api/docs/` or `/api/v1/docs/`. Both load Swagger UI from the local frontend build and use the matching `schema/` endpoint. Only documented operations appear. Rebuild the frontend when updating the pinned Swagger package. No external validator is used.

The track recommendations API returns target percentages in `algorithm_weights`. For ten slots, SoundWave selects five same-channel tracks, three title matches, one duration match and one contextual favorite. Title wins the rounding tie. The last three categories use other channels, with the favorite reserved first. Unfilled slots draw from the remaining library without repeats.

## Building Your Own Image

Secrets, cookies and your library are runtime inputs, passed as environment variables and mounts, and never go into an image. `.dockerignore` keeps `.env` files, `cookies.txt`, the `audio`, `data` and `cache` folders, database dumps and backups out of the build context, including for a remote builder. `scripts/check-build-context.sh` proves it with harmless stand-in files and also fails if a source file is left out.

### Local release checks

Run `make security-scan ARGS="--image soundwave:dev"` with your build tag. The runner inspects the image locally and tries a pull if absent. Without a tag it uses `ghcr.io/aiulian25/soundwave:main`. Gitleaks, Trivy filesystem and Trivy image must all finish cleanly. Use `--no-image` explicitly for a source-only check. Trivy gates on fixable HIGH and CRITICAL issues by default. Add `--strict` to include unfixed issues.

For automation invoke `bash scripts/security-scan.sh` directly. Exit 0 means clean, 1 means findings, and 2 now includes any missing or errored required check, even alongside findings. Invalid arguments and setup failures also return 2. With `--report-only`, scan outcomes always return 0 and the summary gives no verdict. Never use that mode as a release gate.

Install tools separately. Hadolint, Trivy config, extra report exports, pip-audit, Syft and Grype are advisory. Check the current run's output before using files under `security-reports/`, which can include older results. Hosted publication checks run separately.

## Health, Logs and Stopping

Before upgrading from Boolean export locks to owner-specific leases, pause export requests and drain active web downloads and export workers. Stop old processes before starting the new version. Existing reservations expire normally. Do not clear the shared cache.

- `GET /api/ping/` only says the web server answers, and Docker's health check uses it.
- Run `scripts/check-readiness.sh` or, as an admin, call `GET /api/ready/` to check the database, Redis, the background workers, the scheduler and the email verification configuration. The endpoint returns 503 with details when a check fails. It also shows how many tasks are queued and whether Redis is near its memory limit.
- The worker, the scheduler and the web server run together in one container. If any of them stops, the container restarts as a whole. Run one copy of it, because each copy brings its own scheduler.
- Scheduled jobs are defined in code (`backend/config/celery.py`) and cannot be changed from the database. The `django-celery-beat` tables exist, but the scheduler does not read them, so the optional Django admin does not offer a schedule editor.
- All three log to `docker compose logs soundwave`, and Docker rotates those logs.
- `docker compose stop` gives running tasks up to 60 seconds. After restart, once the worker lease expires, interrupted automatic downloads return to the pending queue if they have retries left. Each interruption uses one of the three automatic retries, even for older queue entries. Parked downloads stay parked.

### Maintenance commands

These run inside the container and are for the operator. None of them is needed in normal use. Add `--help` to see every option.

```bash
docker exec soundwave python manage.py sync_diagnostics                         # read-only report on subscriptions and the download queue
docker exec soundwave python manage.py channel_failure_report --only-disabled   # channels the sync has paused, and why
docker exec soundwave python manage.py backfill_chapters --limit 100            # chapter markers for tracks downloaded before chapters existed (asks YouTube)
docker exec soundwave python manage.py backfill_loudness --limit 100            # loudness for tracks downloaded before volume normalization
docker exec soundwave python manage.py backfill_features --limit 500            # sonic features for radio; manual retry even after the hourly job’s three attempts per track
```

`sync_diagnostics` only reports unless you pass `--fix-stuck` or `--clear-redis`. The report separates active worker tasks, Redis message counts for `celery` and `downloads`, and durable database rows. `--fix-stuck` resets expired leases. Only legacy downloads without a lease use the 30-minute cutoff from their start time.

Use `--clear-redis` only when instructed. It reports the purge count for the command’s Celery consumer queues (only `celery` in a fresh default invocation). It leaves the separate `downloads` queue, running jobs and database rows alone. Pending rows can dispatch again. A purge exception now exits nonzero.

Periodic subscription sync reports attempted, accepted and failed sends per subscription type. Acceptance means the dispatch call returned successfully. Workers may still fail later. Individual send failures do not interrupt other sends. A failure of the cycle itself now fails the Celery task.

Earlier releases had a `fix_audio_extensions` command that assumed every track was an M4A file. It is gone: tracks are kept in the format YouTube supplies, and mixed formats are correct as they are.

## YouTube Cookies (Required for Downloads)

YouTube blocks most anonymous downloads with *"Sign in to confirm you're not a bot"*. SoundWave downloads with the YouTube session stored in `cookies.txt`, so until that file holds real cookies, downloads and channel syncs fail. When YouTube rejects the cookies, the failed item says so and points back here, the activity panel shows a notice, and Settings shows the state of the YouTube sign-in; all three clear after the next download that goes through.

> **Treat `cookies.txt` like a password.** It gives access to the Google account it came from. Use a **secondary** Google account (YouTube can restrict accounts used for automated downloads), keep the file `chmod 600`, and never commit or share it.

### Export the cookies

1. **Install a local cookies exporter.** yt-dlp's wiki recommends **Get cookies.txt LOCALLY** for Chrome and **cookies.txt** for Firefox. Check the name: a lookalike called "Get cookies.txt", without "LOCALLY", was removed from the Chrome Web Store for sending cookies to a remote server.
2. **Allow the extension in private windows.** In Chrome: `chrome://extensions` → **Details** → **Allow in Incognito**.
3. **Open a private window** and sign in to YouTube with the secondary account. Play a few seconds of any video so the session is fully set up.
4. **Export the cookies for the current site only**, in Netscape format. Don't export all cookies: that file would carry every login in the browser.
5. **Close the private window straight away.** YouTube rotates the cookies of a session that stays open, which invalidates the exported copy.

The exported file's first line should be `# Netscape HTTP Cookie File`.

### Install them

Copy the export over the `cookies.txt` next to your `docker-compose.yml` (on the server SoundWave runs on), then keep it private and writable by the container user:

```bash
cp /path/to/exported-cookies.txt ./cookies.txt
sudo chown 1000:1000 ./cookies.txt
sudo chmod 600 ./cookies.txt
```

No restart is needed: every download reads the file fresh. Replace it with `cp` as above. If you `mv` a new file into place instead, the container keeps reading the old one until `docker compose restart soundwave`.

The file must stay **writable**: yt-dlp saves YouTube's refreshed session back into it after each download, so never mount it with `:ro`.

### When downloads start failing

Cookies expire, and YouTube can invalidate them at any time. When a failed download or channel sync says *YouTube asked to sign in*, repeat **Export** and **Install** above, then retry (the Activity panel has **Retry all failed**). If it says *SoundWave can't access cookies.txt*, fix the file's owner (`1000:1000`) or remove `:ro` from its line in `docker-compose.yml`.

## Configuration

### Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `SW_HOST` | Application URL | `http://localhost:8889` |
| `SW_USERNAME` | Initial admin username | `admin` |
| `SW_PASSWORD` | Initial admin password (**change after first login**) | — |
| `REDIS_HOST` | Redis hostname | `soundwave-redis` |
| `TZ` | Timezone | `UTC` |
| `CORS_ALLOWED_ORIGINS` | Comma-separated allowed origins | `http://localhost:8889` |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated allowed hosts | Auto-detected from `SW_HOST` |
| `DJANGO_SECRET_KEY` | Django secret key (**required** in production) | — |
| `REDIS_PASSWORD` | Redis authentication password (**required** in production) | — |
| `POSTGRES_DB` | PostgreSQL database name | `soundwave` |
| `POSTGRES_USER` | PostgreSQL username | `soundwave` |
| `POSTGRES_PASSWORD` | PostgreSQL password (**required** in production) | — |
| `DATABASE_URL` | Optional full PostgreSQL URL, used in place of the `POSTGRES_*` values when set. Percent-encode reserved characters in its user name and password (`/` as `%2F`, `@` as `%40`). The Compose files do not set it | — |
| `DJANGO_DEBUG` | Use debug mode and the development server only with `true` or `1`. Unset, empty, `false` and `0` select production. Words ignore case. Before upgrading replace other spellings, which now stop startup. Previously `0` could start the development server and lowercase `true` left Django debug off. | `False` |
| `ALLOW_LOCAL_NETWORK` | Include host.docker.internal and explicitly listed LOCAL_NETWORK_IPS in allowed hosts | `false` |
| `SECURE_COOKIES` | [Session and CSRF cookies](#https-and-cookies) · `auto`, `true` or `false` | `auto` in production Compose and Django, `False` in source Compose |
| `SSL_REDIRECT` | Redirect HTTP→HTTPS (set behind an HTTPS proxy) | `False` |
| `NUM_PROXIES` | Number of reverse proxies in front of the app, usually `1`. Unset, `X-Forwarded-For` is ignored and all clients behind a proxy share one address for login lockout and rate limiting | — (no proxy) |
| `SW_BIND_ADDRESS` | Host address port 8889 is published on. Set `127.0.0.1` when a reverse proxy on the same host is the only way in, so no client can reach the application directly and send its own `X-Forwarded-For` | `0.0.0.0` (every interface) |
| `TOKEN_EXPIRY_HOURS` | API token lifetime in hours | `168` (7 days) |
| `EMAIL_HOST` | SMTP host for email change confirmations | — (off) |
| `EMAIL_PORT` | SMTP port | `587` |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | SMTP credentials | — |
| `EMAIL_USE_TLS` | Use STARTTLS for SMTP | `true` |
| `DEFAULT_FROM_EMAIL` | From-address for confirmation emails | `SoundWave <no-reply@localhost>` |
| `EMAIL_VERIFICATION_REQUIRED` | Require a confirmation link for email changes. Accepts `auto`, `true` or `false` | `auto` |
| `TOTP_ENC_KEY` | Key for two-factor secrets; defaults to `DJANGO_SECRET_KEY` | — |
| `LASTFM_API_KEY` | Last.fm API key for artist/track metadata | — |
| `LASTFM_API_SECRET` | Last.fm API secret | — |
| `FANART_API_KEY` | Fanart.tv API key for high-res artwork | — |
| `MAX_DOWNLOAD_DURATION_SECONDS` | Longest track a download accepts, in seconds | `86400` |
| `MAX_UNFINISHED_DOWNLOADS_PER_USER` | Queue rows one account may hold that have not completed | `10000` |
| `EXPORT_MAX_SYNC` | Exports that may run at once inside web requests | `2` |
| `EXPORT_SCRATCH_DIR` | Dedicated, writable export directory inside the container. Use a subdirectory of the cache volume. | `/app/cache/export-scratch` |

Email changes always require the current password. With `EMAIL_VERIFICATION_REQUIRED` omitted, blank or set to `auto`, a configured `EMAIL_HOST` keeps the old address active until the new address is confirmed. Without a host, changes apply immediately. Explicit `false` keeps immediate changes even with SMTP configured.

Setting `true` without `EMAIL_HOST` fails readiness. In production, email changes then return `email_send_failed` and leave the address unchanged. Readiness checks the configuration only. Verify delivery separately after configuring SMTP.

### HTTPS and cookies

Both Compose files use `CORS_ALLOWED_ORIGINS` first, then `CORS_ORIGINS` when empty or absent. Without either, source Compose uses `SW_HOST` and production uses `http://localhost:8889`. Standalone Django reads `CORS_ORIGINS` first. Set just one spelling and retain every trusted address when upgrading. These origins also affect CSRF and passkeys.

Source Compose fixes both database name and user at `soundwave` and timezone at UTC. Production accepts overrides. Keep existing database identities. Set `LOCAL_NETWORK_IPS` to a comma-separated list of hosts when opting into LAN support. Both Compose variants retain the default rate limits and CSRF protection.

Set `SW_HOST` to the URL users open. In `auto` mode, `https://` enables Secure session and CSRF cookies even with the default localhost CORS list. An explicit `http://` keeps HTTP development sign-in working. Without either scheme, Django falls back to the configured origins. Explicit `true` or `false` overrides detection. For an HTTPS deployment using the source `docker-compose.yml`, set `SECURE_COOKIES=auto` or `true`.

**Before upgrading an HTTPS site**, make sure users can reach it over HTTPS and switch any plain HTTP LAN bookmarks to the HTTPS URL. Secure cookies require HTTPS for normal network sign-in. SoundWave also sends a one-year HSTS policy covering subdomains on secure responses. Check that those subdomains support HTTPS too. Browsers can remember this policy after a rollback.

Have the trusted reverse proxy preserve the public Host and overwrite `X-Forwarded-Proto` with the actual client scheme. Restrict direct access to the backend. Verify that HTTPS sign-in returns `Secure` on both `sw_session` and `csrftoken` and includes `Strict-Transport-Security`. HTTP redirection is separate. Configure it at the proxy or set `SSL_REDIRECT=True` after confirming forwarding works.

### Data Directories

| Directory / Volume | Purpose |
|-------------------|--------|
| `./audio` | Downloaded audio files |
| `./cache` | Temporary cache files |
| `./data` | App data (avatars, migration scripts) |
| `./cookies.txt` | YouTube session cookies: required for downloads, must be writable by user 1000 (see [YouTube Cookies](#youtube-cookies-required-for-downloads)) |
| `pg_data` (Docker volume) | PostgreSQL database — created automatically by Docker Compose |
| `redis_data` (Docker volume) | Redis persistence — created automatically by Docker Compose |

### Temporary exports and uploads

Reserve separate directories for this installation. The supplied Compose files use `/app/cache/export-scratch` for exports and `/app/cache/upload-tmp` for large uploads. A direct container launch can override the latter with `UPLOAD_TEMP_DIR`. Use absolute paths without symlinks or `..`. Startup rejects overlapping scratch paths, media paths, the data root and shared roots such as `/app/cache` or `/tmp`. Standalone development uses two separate folders under `data/standalone/`.

Each export and each container boot gets a private, marked directory. Cleanup checks the installation's signature and directory identity. The export sweeper only collects unclaimed work after six hours. The single-replica container checks for interrupted uploads before starting the web server.

**Release tags.** Full versions are immutable. A rebuild with a different digest needs a new version. Major and major.minor tags follow the highest stable release in each line. A backport can advance its minor line without moving the major tag backward. Prereleases never move these aliases. For an explicit rollback, pin the previous full version or digest in your deployment and follow the data compatibility steps below. Leave shared tags unchanged.

**Upgrading or rolling back.** Stop old workers before switching versions. Let running exports finish and keep the old paths mounted until ready downloads expire. If you used a shared root, drain those jobs before switching to dedicated paths. Older versions may clear everything under a configured root, so use dedicated paths for rollback too. Unmarked files and directories, including legacy uploads and exports, and markers that can no longer be verified after a key change are left for manual review. Check ownership and outstanding jobs before reclaiming that space.

## Passkeys

Add a passkey under **Settings → Passkeys** to sign in with your fingerprint, face or device PIN. Adding one asks for your current password (and two-factor code, when enabled); signing in with one replaces both, because the authenticator has already verified you.

Browsers only allow passkeys on a secure address with a name, so the app must be opened from either:

- an `https://` address with a domain name, listed in `SW_HOST` or `CORS_ALLOWED_ORIGINS`, or
- `http://localhost`.

Passkeys do not work over plain HTTP on a LAN or from an IP address. If Settings cannot check whether you can add a passkey, select **Check again**. You can still manage existing passkeys while the check runs. A passkey belongs to the exact hostname it was made on, so changing your domain means adding new ones.

In the user editor, **Reset 2FA and remove passkeys** asks administrators to confirm the account first. Confirming immediately disables authenticator app sign-in, invalidates all backup codes and removes every registered passkey, even if 2FA is off. Cancelling profile edits cannot undo a confirmed reset.

## Media Storage

Each download attempt writes to a new directory under `users/<owner id>/`. Only a successful database commit makes its file the track's current copy. Failed retries cannot overwrite the previous file. Existing flat paths and shared tracks keep working without migration. An owner gets a private copy the first time their tags change. To separate all shared files at once, run the dry run first.

```bash
docker exec soundwave python manage.py migrate_media_paths          # dry run: counts and space needed
docker exec soundwave python manage.py migrate_media_paths --apply  # use the same positive --limit N for preview and apply
```

Each batch needs space for its planned copies plus 1 GiB. Insufficient space or a failed copy returns a nonzero exit status. Successful copies stay journaled. Resolve the error and rerun to continue.

Safe to stop and re-run. No file is moved or deleted; the last owner of each shared file keeps the original.

After a hard stop, check for unfinished download directories that remain on disk outside the stored track totals. Let the scheduler recover interrupted jobs first. Run the following report and review each listed path and size.

```bash
docker exec soundwave python manage.py review_download_orphans
```

To remove one confirmed leftover, replace `PATH` with its exact relative directory from the report.

```bash
docker exec soundwave python manage.py review_download_orphans --remove PATH
```

The command checks the installation's ownership marker, the current queue and media references again before removal. It skips active jobs, links, unmarked directories and recent writes. The waiting period is at least 24 hours and at least one hour longer than the configured download time limit. Legacy files and attempts whose markers no longer verify after a restore or key rotation require manual review. The command never removes them.

Metadata edits save the catalog first. A successful apply or automatic match includes `tag_status` with `written`, `no_file` or `failed`. File updates use a private copy, check quota and record the resulting size. If the editor warns that only the catalog changed, check space and quota, refresh the track and save again. Exports use the edited catalog, including cleared text and numeric fields. Reconcile historical file sizes separately.

Storage quotas count downloads and uploads from their stored sizes. Older downloads may have recorded a size of 0, so correct them once after upgrading:

```bash
docker exec soundwave python manage.py reconcile_media_sizes          # dry run
docker exec soundwave python manage.py reconcile_media_sizes --apply  # update stored sizes
```

Artwork kept on the server counts too. Artwork downloaded through the API by an older version has no recorded size; add `--artwork` to the same commands to fill it in.

Saving an image and embedding it in a track each use space. SoundWave checks the additional bytes of each operation separately, including space reserved for downloads. An image may fit while the embedded copy does not. In that case the image remains available and the audio stays unchanged. Successful embedding publishes a new file path, so refresh the track to obtain its current playback URL.

After upgrading, also check covers on server uploads and local playlists. Preview both passes before applying them.

```bash
docker exec soundwave python manage.py reconcile_media_sizes --local-covers tracks
docker exec soundwave python manage.py reconcile_media_sizes --local-covers playlists
docker exec soundwave python manage.py reconcile_media_sizes --local-covers tracks --apply
docker exec soundwave python manage.py reconcile_media_sizes --local-covers playlists --apply
```

Keep a separate `last_pk` for each pass. The applied total `local_stored_bytes` includes all accounts’ server uploads and both kinds of covers. Missing files retain their recorded sizes. Repeat the pass for covers that changed during the scan. Correcting usage may put an account over quota and prevent further uploads. Existing media stays in place.

For a large library, preview one batch at a time. If the first batch prints `last_pk=812`, resume after that key.

```bash
docker exec soundwave python manage.py reconcile_media_sizes --limit 500
docker exec soundwave python manage.py reconcile_media_sizes --limit 500 --start-after 812
```

Repeat the second command with the latest `last_pk` until it prints `last_pk=none`. The key advances even when every file in a batch is missing or already has the correct size. Missing files keep their stored sizes.

To apply the corrections, start again without `--start-after` and add `--apply` to every batch. If interrupted, resume from the last completed batch of that pass.

The optional Django admin removes media after track or account deletion commits. A file shared with another track or upload stays until its last reference is gone. Review older leftovers separately. Deleting new selections does not sweep existing files.

Deleting a track, playlist, channel or user removes the artwork kept for it. Pause artwork writers before repairing old orphans, especially during an upgrade. Older workers do not participate in the publication lock. Preview first, then apply while writers are still paused. Resume them after the command exits.

```bash
docker exec soundwave python manage.py remove_orphan_artwork          # dry run: how many files, how much space
docker exec soundwave python manage.py remove_orphan_artwork --apply
```

One download is limited by `MAX_DOWNLOAD_BYTES` (4 GiB), `MAX_DOWNLOAD_DURATION_SECONDS` (24 hours) and `MIN_FREE_DISK_BYTES` (1 GiB must stay free); all three can be set in the environment. While it runs, a download reserves the most it can hold on disk at once, against both the account's quota and the free space left after other downloads' reservations: the source, plus the converted file written beside it. Converting to FLAC (Best quality) reserves the track's uncompressed size, several times what the finished file takes, so a long FLAC download needs that much room until it finishes; its quota is then settled at the real size. Downloading and converting one track may take up to `DOWNLOAD_TASK_SOFT_LIMIT_SECONDS` (4 hours): converting a long mix is slow on a small server, about 30 minutes for three hours of audio; the default Original quality does not convert. Downloads run in their own worker, `DOWNLOAD_WORKER_CONCURRENCY` (2) at a time, so lyrics, artwork and syncs never wait behind them. An account can hold up to `MAX_UNFINISHED_DOWNLOADS_PER_USER` (10,000) queued downloads that have not completed; past that, links it adds itself are refused until the queue is cleared or drains, and its subscriptions queue only what fits, picking up the rest on later syncs. Admin accounts are not limited. However long the queue is, only about 100 downloads at a time are handed to the workers; every five minutes more follow, with accounts taking turns.

Each pending, running, failed or dismissed download uses one slot. A completed download uses a slot again when restarted for missing audio. Lowering the limit leaves existing rows intact. You can still retry a failed row or start a parked one. A track request preserves a dismissal. Submit the link again to request it explicitly. Deleting a track can require a slot to record the dismissal that prevents automatic downloads. If that record cannot fit, the track stays intact.

Finished downloads stay in the queue's history; nothing removes them after a set time. The history is what the cookie check, the download counts and the "already downloaded" decisions read. An account can clear its own history through the API: `DELETE /api/download/?filter=completed` (or `failed`, `pending`, `all`); the app itself has no button for it.

Use `POST /api/download/retry/` to retry failed downloads or `POST /api/download/ignore/` to dismiss them. Dismissal keeps an ignored record so routine syncs skip the item. Send `{"id": 42}` for one failed download. Send `{}` or an empty body only when you intend to act on **all your failed downloads**.

The API now requires a positive integer in the JSON body when selecting one download. A single decimal form field named `id` is also accepted. Null, zero, negative numbers, booleans, JSON strings, fractions, repeated form IDs, unexpected body fields and an `id` in the query string return HTTP 400 without changing the queue. A valid ID that is missing, belongs to another account or is no longer failed returns HTTP 404. Bulk counts include only rows that changed.

Artwork requests made through the API share the general worker with everything else, so an account can have one artwork download pending at a time and can queue 60 artwork and metadata jobs an hour. The web interface does not use these endpoints.

### Files you add yourself

There are two separate places for your own audio files. They do not synchronize with each other.

| | Local Files (in the app) | Server uploads (API only) |
|---|---|---|
| Used by | The **Local Files** page | Your own scripts or clients; no page in the app uses it |
| Stored in | The browser on that device (IndexedDB) | The media folder on the server: `local_audio/`, `local_audio_covers/`, `local_playlist_covers/` |
| Available on | That browser only, including after reopening it | Any signed-in client of the owning account |
| Counts toward the storage quota | No | Yes: files and covers. An upload that would exceed the quota is refused |
| Limits | The browser's own storage | 500 MB per file; mp3, flac, m4a, ogg, opus, wav, wma, aac or webm |
| Settings > Backup (JSON) | Not included | Not included |
| `scripts/backup-instance.sh` | Not included | Included, with the rest of the media folder and the database |

The server upload API is at `/api/audio/local-audio/` and `/api/audio/local-playlists/`. It is kept and supported for clients that already use it, an ordinary account sees only its own uploads, and an administrator sees every account's. Clearing a browser's site data removes that browser's Local Files, so keep the original files.

Even administrators can add only uploads belonging to the playlist owner. Historical mismatches are hidden. Run `docker exec soundwave python manage.py report_local_playlist_mismatches` to review membership, playlist, upload and owner IDs. This report leaves all memberships and files intact.

## What SoundWave contacts

Your browser only ever talks to your own server: artwork, audio and lyrics are served from it. The server itself contacts these services, all over HTTPS.

| Service | When | What is sent | How to turn it off |
|---|---|---|---|
| YouTube, through yt-dlp | When you add a link, and every 15 minutes for each playlist and channel you subscribe to | The video, playlist or channel address, with your `cookies.txt` | Unsubscribe; with no subscriptions nothing is sent |
| YouTube and Google image hosts | Once per downloaded track, playlist and channel, to keep its picture | The image address | Cannot be turned off; nothing is sent once the picture is kept |
| LRCLIB (`lrclib.net`) | Hourly for tracks without lyrics, weekly for earlier misses, and when you open or search lyrics | Track title, artist and length | `AUTO_FETCH_LYRICS=false` stops the hourly and weekly lookups |
| GitHub (`api.github.com`) | On app open, cached for 6 hours after success or 30 minutes after failure. Skipped if the cache cannot reserve a lookup. | Nothing about you or your library | `UPDATE_CHECK_ENABLED=false` |
| MusicBrainz and the Cover Art Archive | When you search metadata for a track in the editor | Track title and artist | Do not use the metadata search |
| Last.fm | Every 2 hours for tracks without metadata, daily for channels | Track title and artist, with your API key | Leave `LASTFM_API_KEY` unset |
| Fanart.tv | With the Last.fm lookups, for artist and album art | A MusicBrainz ID, with your API key | Leave `FANART_API_KEY` unset |

With no subscriptions, no API keys and both switches off, an idle server contacts nothing.

Artwork fetches validate every redirect, refuse private and internal addresses, and cap size and time. Production Compose keeps PostgreSQL and Redis on an internal network. Source Compose uses the default shared network. Neither publishes store ports, but the app must reach them, so it can still reach anything else on its own networks. If other private services share those networks or your LAN, restrict the app container's egress with a firewall as well. Environment proxies (`HTTP_PROXY`) are ignored for these fetches.

## Dashboard Integration (Homepage)

SoundWave provides a TubeArchivist-compatible API for integration with [Homepage](https://gethomepage.dev/) and other dashboard applications.

### Setup

1. **Generate an API Key** in SoundWave: Settings → API Keys → Create
2. **Add to your Homepage services.yaml:**

```yaml
- SoundWave:
    icon: http://your-soundwave-host:8889/img/logo.png
    href: http://your-soundwave-host:8889
    description: Self-Hosted Audio
    widget:
      type: tubearchivist
      url: http://your-soundwave-host:8889
      key: YOUR_API_KEY_HERE
      fields: ["downloads", "videos", "channels", "playlists"]
```

### Widget Fields

| Field | Description |
|-------|-------------|
| `downloads` | Pending downloads |
| `videos` | Total audio files |
| `channels` | Subscribed channels |
| `playlists` | Total playlists |

For detailed API documentation, see [docs/WIDGET_API.md](docs/WIDGET_API.md).

## Usage

### Adding Music

1. Click **Add music** at the top of any page
2. Paste a YouTube link
3. Click **Download** for a video, or **Subscribe** for a playlist or channel

A video downloads as one audio-only track; progress shows in the activity panel beside the button. A playlist or channel is subscribed to: its tracks download in the background and SoundWave keeps checking it for new ones. A link to a video opened inside a playlist offers both.

With the app installed on a phone, sharing a video from another app to SoundWave opens the same dialog with the link filled in.

### Subscribing to Channels

1. Use **Add music** with a channel link, or go to **Channels** and add it there
2. SoundWave will periodically check for new uploads

### Creating Playlists

For a custom playlist, open a track’s menu in your library or player. Choose **Add to Playlist**, then **Create New Playlist**. Enter the name and choose **Create & Add**. If the playlist was created but adding the track failed, retry the add in the same dialog or select the existing playlist when you reopen it.

For a YouTube playlist, open **Playlists**, choose **Add Playlist** and enter its URL.

#### Playlist IDs and legacy recovery

For custom playlists, POST a title (or `name`) and optional description to `/api/playlist/` or `/api/v1/playlist/`. You can include `playlist_type` set to `custom`. Omit `playlist_id` to generate one, or supply 1–100 ASCII letters, digits, underscores or hyphens. The names `smart` and `containing` are reserved. Invalid fields or IDs return 400, and a duplicate ID for the same owner returns 409.

Before restoring an old library with conflicting IDs, take a full instance backup and pause writes. Run `python manage.py recover_playlist_ids --owner ACCOUNT_NUMBER` on the source installation. Save the JSON mapping privately and review it. Repeat with `--apply-custom` to rename only affected custom lists, preserving memberships and updating matching download references and saved order. A null replacement flags a remote list whose provider identity needs manual verification. Do not rename that provider ID automatically. Recheck the map, export a fresh backup, update bookmarks and refresh offline copies on each device.

### Using Smart Playlists

Smart Playlists automatically update based on rules you define:

1. Go to **Smart Playlists** in the sidebar
2. **Auto Playlists** (system presets) are created automatically. If a custom or restored list already uses a preset name, the preset gets a numbered suffix.
   - **Most Played** - Your top 50 most played tracks
   - **Recently Added** - Tracks added in the last 30 days
   - **Rediscover** - Tracks not played in over 60 days
   - **Never Played** - Tracks you haven't listened to yet
   - **Quick Hits** - Tracks under 3 minutes
   - **Epic Tracks** - Tracks over 6 minutes
3. **Create Custom Smart Playlists**:
   - Click "Create" to make a new smart playlist
   - Add rules like "Genre contains Rock", "Play count > 10" or "Rating is at least 4" (the **Top Rated** preset)
   - Combine rules with AND/OR logic
   - Set ordering (most played, random, etc.) and track limits
   - Preview matches before saving

The open smart playlist refreshes after a confirmed rating, favorite change or deletion from its track menu. This can bring another matching track into a limited list. The current playback queue stays intact. The next card read recalculates affected rating and favorite counts and all counts after a track deletion. Other changes, such as play history, can take up to five minutes to appear in cached card counts.

### Offline Playback (PWA)

1. Install SoundWave as a PWA (click install icon in browser)
2. Open a playlist and tap **Save Offline**
3. Wait for caching to complete (progress shown in snackbar)
4. Playlist is now available offline with audio, lyrics, and metadata!

### Playing Audio

A library entry may outlive its file. The player API returns 404 while the file is missing. Request the track again to queue a download within your account limit. An offline copy already saved on your device can still play.

- Click any audio file to start playback
- Use the player controls at the bottom
- Tap the album art to open the visualizer
- Swipe up/down on album art to show/hide lyrics
- Track your listening progress automatically

### Achievements & Streaks

1. Go to **Achievements** in the sidebar (trophy icon)
2. View your **current streak** and weekly activity at the top
3. Browse achievements by category using the tabs:
   - **All** - View all 36 achievements
   - **Tracks** - Song milestones (10 tracks to 10,000 tracks)
   - **Time** - Listening hour milestones
   - **Streaks** - Consecutive day achievements
   - **Variety** - Artist and channel diversity
   - **Special** - Night Owl, Weekend Warrior, etc.
4. Progress bars show how close you are to unlocking each achievement
5. Achievements unlock automatically as you listen - watch for the confetti celebration!

The celebration is live only. It appears on the device that recorded the play that earned the achievement, when the server confirms that play (for plays made offline, when they are sent). A celebration you miss is not shown again later or on another device; the achievement itself always appears as unlocked on the Achievements page. Closing the popup only closes it: the app records nothing.

For your own clients, each unlocked achievement also carries a `seen` flag that only the API changes; the app neither reads nor writes it, so it stays `false` unless a client sets it. `GET /api/stats/achievements/?unseen=true` lists the account's achievements not yet marked, and `PATCH /api/stats/achievements/` marks them, with `{"ids": [...]}` or `{"all": true}`.

### Yearly Wrapped

1. Click **Yearly Wrapped** in the sidebar (gift icon)
2. View your listening summary for the year:
   - Your **Listening Personality** type
   - **Monthly breakdown** of listening activity
   - **Top 5 Artists** and **Top 5 Tracks** with artwork
   - Total **hours, tracks, artists, and channels**
3. Use the year dropdown to view previous years' summaries

## Development

Choose one of the two paths below. Start in a clean Bash shell on Linux, without settings from another installation. Both paths use Node.js `^22.13.0 || ^24.0.0 || >=26.0.0` (`frontend/.node-version` pins the version used by CI) and npm. Run commands from the checkout root unless shown otherwise.

```bash
git clone https://github.com/aiulian25/soundwave.git
cd soundwave
```

### Build From Source with Docker Compose

Install Python 3 and Docker with Compose V2 supporting `up --wait` and `--wait-timeout`. Run as your normal user with Docker access. Setup uses sudo for mount ownership if your user or group ID differs from 1000.

```bash
./setup.sh
curl -fsS http://localhost:8889/api/ping/
```

On a new checkout, setup generates `DJANGO_SECRET_KEY`, `SW_PASSWORD`, `POSTGRES_PASSWORD` and `REDIS_PASSWORD` in a private `.env`. It prepares `audio`, `cache`, `data`, `backend/staticfiles` and an empty, writable `cookies.txt` for UID and GID 1000. Both credential files have mode 600. Before downloading, follow [YouTube Cookies](#youtube-cookies-required-for-downloads). If your user ID differs from 1000, use `sudo cp` to copy the export over the existing file.

Setup builds the mounted frontend with `npm ci` and `npm run build`, builds the image and waits for health checks. The container applies migrations and creates the initial account. Open the URL printed by setup (normally `http://localhost:8889`, mapped to container port 8888). Read `SW_USERNAME` and `SW_PASSWORD` privately from `.env` for the first login and choose a new password when prompted.

Use `docker compose restart soundwave` to restart. Rerun `./setup.sh` to rebuild. It preserves existing configuration and cookies. If you already have an `.env`, fill in any missing required values before starting. Do not replace credentials for an existing database.

### Standalone development with Django and Vite

Use Python 3.11 with venv support, FFmpeg, libsndfile and a dedicated local Redis server on `127.0.0.1:6379`. Redis must be running for login and throttling. Use an empty development instance, separate from any deployed service. SQLite stores the library. No Docker services are needed.

Writable SQLite files use WAL on first connection and a 30-second lock timeout. Importing settings leaves files untouched. For a specific local file use `DATABASE_URL=sqlite:///absolute/path/library.sqlite3`. Read-only connections (`?mode=ro`) and in-memory databases (`sqlite:///:memory:`) skip journal configuration.

Install dependencies and build the static assets once.

```bash
python3.11 -m venv venv
source venv/bin/activate
python -m pip install --require-hashes -r backend/requirements.txt
(cd frontend && npm ci && npm run build)
```

In the backend terminal, load the environment each time you start. This creates a private key once and sets writable paths for SQLite, audio, export scratch space and `cookies.txt` under the ignored `data/standalone/` directory. Keep the key across restarts. If your local Redis requires authentication, also supply `REDIS_PASSWORD` in this shell.

```bash
source venv/bin/activate
source scripts/dev-env.sh
python backend/manage.py migrate --noinput
python backend/manage.py createsuperuser  # first start only, choose your own credentials
python backend/manage.py runserver 127.0.0.1:8000
```

In a second terminal, start Vite.

```bash
cd frontend
npm run dev
```

Open `http://127.0.0.1:3000` and sign in with the account you created. Check `http://127.0.0.1:3000/api/ping/` through Vite. It forwards both `/api` and `/media` to `http://127.0.0.1:8000`. To use a different backend, set one target when starting Vite, for example `SW_PROXY_TARGET=http://127.0.0.1:8889 npm run dev` for the source Compose service.

This starts the web application only. For scheduled jobs and downloads, use the Compose path with its two workers and scheduler. On a standalone restart, repeat the two terminal sequences, skipping `createsuperuser`.

To change a Python dependency, edit `backend/requirements.in` and regenerate the hashed lock with the command at the top of that file.

## Project Structure

```
soundwave/
├── backend/                # Django backend
│   ├── audio/             # Audio file management
│   ├── channel/           # Channel subscriptions
│   ├── playlist/          # Playlist management
│   ├── download/          # Download queue
│   ├── task/              # Background tasks
│   ├── user/              # User authentication
│   ├── stats/             # Statistics
│   ├── appsettings/       # App configuration
│   └── common/            # Shared utilities
├── frontend/              # React frontend
│   ├── src/
│   │   ├── components/    # Reusable components
│   │   ├── pages/         # Page components
│   │   ├── api/           # API client
│   │   ├── context/       # React contexts (PWA, Settings)
│   │   ├── hooks/         # Custom React hooks
│   │   ├── theme/         # Material-UI theme
│   │   ├── utils/         # Utilities (offline storage, caching)
│   │   └── types/         # TypeScript types
├── docker_assets/         # Docker helper scripts
├── docs/                  # Backup and restore guide, widget API, screenshots
├── docker-compose.yml     # Docker orchestration (development)
├── docker-compose.prod.yml # Docker orchestration (production)
├── Dockerfile            # Application container
├── setup-dirs.sh         # Directory setup script
└── README.md             # This file
```

## Troubleshooting

### Permission Denied Errors

```bash
# Re-run directory setup
sudo chown 1000:1000 ./audio ./cache ./data
```

### Container Won't Start

```bash
# Check logs
docker compose logs soundwave

# Check PostgreSQL
docker compose logs soundwave-pg

# Restart services
docker compose restart
```

### PostgreSQL Won't Start

Ensure `POSTGRES_PASSWORD` is set in your `.env` file — it is required in production.

```bash
# Check PostgreSQL health
docker inspect --format='{{.State.Health.Status}}' soundwave-pg

# View PostgreSQL logs
docker compose logs soundwave-pg
```

If the `pg_data` volume is corrupted, you can reset it ( **this deletes all data**):

```bash
docker compose down
docker volume rm soundwave_pg_data
docker compose up -d
```

### Download Failures

- Ensure yt-dlp is up to date: it ships inside the image, so pull the latest image (`docker compose pull`, then `up -d`)
- Check FFmpeg is installed in the container
- Open **Activity** (the "Download activity" button in the top bar): each failed download is listed there with its reason, and can be retried or dismissed
- For the full error, read the worker's log: `docker compose logs soundwave` (see [Health, Logs and Stopping](#health-logs-and-stopping))

### Offline Playback Not Working

- Ensure you cached the playlist while online
- Check that Service Worker is registered (Settings > PWA)
- Clear browser cache and re-cache the playlist

### Port Already in Use

Change the port in `docker-compose.yml`:
```yaml
ports:
  - "YOUR_PORT:8888"
```
## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Acknowledgments

- Inspired by [TubeArchivist](https://github.com/tubearchivist/tubearchivist)
- Built with [yt-dlp](https://github.com/yt-dlp/yt-dlp)
- UI designed with [Material-UI](https://mui.com/)

## Support

- [Issue Tracker](https://github.com/aiulian25/soundwave/issues)

---

Made by the SoundWave team
