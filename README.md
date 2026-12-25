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
- **Fast Search** - Find tracks, playlists and channels by title, artist or channel, one page at a time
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
- **Achievements System** - 37 unlockable achievements across 6 categories (Tracks, Hours, Streaks, Artists, Channels, Special)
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

### Export & Download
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
- **Audio Visualizer** - Multiple visualization themes (Classic, Neon, Minimal, etc.)
- **Responsive Grid** - 2-column layout on mobile, scales to 4 columns on desktop
- **Offline Fallbacks** - Album art fallback icons when offline

### Other Features
- **Statistics** - Track plays, downloads, and library stats
- **User Management** - Multi-user support with authentication
- **Background Tasks** - Celery-powered async downloads and updates
- **Persistent Storage** - Data survives container rebuilds
- **Smart Error Handling** - Automatically skips permanently unavailable videos (copyright blocked, private, removed)
- **Deleted Video Detection** - Detects `[Deleted video]` / `[Private video]` entries from YouTube, skips download attempts, and preserves locally-kept copies
- **Admin User Management** - Full user deletion with cascade cleanup of audio files, kept artwork, channels, playlists, and avatars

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
sudo chown -R 1000:1000 ./audio ./cache ./data ./cookies.txt
sudo chmod 600 ./cookies.txt
```

Or use the setup script:
```bash
wget https://raw.githubusercontent.com/aiulian25/soundwave/main/setup-dirs.sh
chmod +x setup-dirs.sh
./setup-dirs.sh
```

### Step 3: Create Environment File

```bash
# Generate all secrets
SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_urlsafe(50))")
SW_PASS=$(python3 -c "import secrets; print(secrets.token_urlsafe(16))")
REDIS_PASS=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
PG_PASS=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")

cat > .env << EOF
# Change SW_HOST to your server's IP/hostname if accessing from other machines
SW_HOST=http://localhost:8889
SW_USERNAME=admin
SW_PASSWORD=$SW_PASS
REDIS_HOST=soundwave-redis
REDIS_PASSWORD=$REDIS_PASS
# Change to your local timezone (e.g. Europe/London, America/New_York, Europe/Bucharest)
TZ=UTC
DJANGO_SECRET_KEY=$SECRET_KEY
# PostgreSQL
POSTGRES_DB=soundwave
POSTGRES_USER=soundwave
POSTGRES_PASSWORD=$PG_PASS
# Optional: uncomment and set to your server hostname/IP if getting 400 Bad Request errors
# DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,192.168.1.100
# Optional: API keys for lyrics and artwork enrichment
# LASTFM_API_KEY=
# LASTFM_API_SECRET=
# FANART_API_KEY=
EOF

# Show your generated admin password — save this somewhere safe!
echo "Admin password: $SW_PASS"
```

### Step 4: Start SoundWave

```bash
docker compose up -d
```

Docker will automatically create the `pg_data` volume for PostgreSQL data. No manual volume creation is needed.

### Step 5: Access the Application

- **URL:** http://localhost:8889
- **Username:** `admin`
- **Password:** the value of `SW_PASSWORD` from your `.env` (generated in Step 3)

```bash
# Retrieve your admin password
grep SW_PASSWORD .env
```

> **First login:** You'll be **required to set a new admin password** before you can use the app — the initial `SW_PASSWORD` cannot remain in use. Choose something strong and memorable.

Wait about a minute on first start — PostgreSQL needs time to initialize before SoundWave starts.

**Upgrading from a version with Elasticsearch:** nothing used it, so it is no longer part of the stack, and `ELASTIC_PASSWORD` can go from your `.env`. Its old container and `es_data` volume stay on your host until you choose to remove them; `docker compose up -d --remove-orphans` removes the container, and `docker volume ls` shows the volume.

## Backups and Recovery

Settings > Backup exports one account's library definition and downloads the audio again, so it cannot bring back deleted or private videos, your own lyrics or your history. For a real backup of everything, use `scripts/backup-instance.sh`. [docs/BACKUP_RESTORE.md](docs/BACKUP_RESTORE.md) covers what is included, restoring, upgrading and going back.

Restore saves download jobs together with the library. If Settings reports a delay, the scheduler retries pending work every 15 minutes in batches of up to 50. You can leave the page without importing again.

For an older interrupted restore, replace `USERNAME` below with the destination username. Preview the count first. Applying the command queues tracks with an empty file path and no matching job for the scheduler. It skips known private and deleted titles, ignored tracks and existing files. Older entries do not record why a job is missing, so review the account before applying. Omitting `--owner` checks all accounts.

```bash
docker exec soundwave python manage.py reconcile_restore_downloads --owner USERNAME
docker exec soundwave python manage.py reconcile_restore_downloads --owner USERNAME --apply
```

If an older restore shows the wrong number of downloaded tracks, preview a recount and then apply it. This checks files on disk in batches of 100 playlists. It preserves YouTube scan totals and starts no downloads. Omit `--owner` to check every account.

```bash
docker exec soundwave python manage.py rebuild_playlist_counts --owner USERNAME
docker exec soundwave python manage.py rebuild_playlist_counts --owner USERNAME --apply
```

## Building Your Own Image

Secrets, cookies and your library are runtime inputs, passed as environment variables and mounts, and never go into an image. `.dockerignore` keeps `.env` files, `cookies.txt`, the `audio`, `data` and `cache` folders, database dumps and backups out of the build context, including for a remote builder. `scripts/check-build-context.sh` proves it with harmless stand-in files and also fails if a source file is left out.

## Health, Logs and Stopping

- `GET /api/ping/` only says the web server answers, and Docker's health check uses it.
- Run `scripts/check-readiness.sh` or, as an admin, call `GET /api/ready/` to check the database, Redis, the background workers, the scheduler and the email verification configuration. The endpoint returns 503 with details when a check fails. It also shows how many tasks are queued and whether Redis is near its memory limit.
- The worker, the scheduler and the web server run together in one container. If any of them stops, the container restarts as a whole. Run one copy of it, because each copy brings its own scheduler.
- All three log to `docker compose logs soundwave`, and Docker rotates those logs.
- `docker compose stop` gives running tasks up to 60 seconds. A download cut off by that is picked up again after the next start.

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
| `DJANGO_DEBUG` | Enable Django debug mode | `False` |
| `ALLOW_LOCAL_NETWORK` | Allow access from 192.168.x.x local network IPs | `false` |
| `SECURE_COOKIES` | Cookie security: `auto`, `true`, or `false` | `auto` |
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

Email changes always require the current password. With `EMAIL_VERIFICATION_REQUIRED` omitted, blank or set to `auto`, a configured `EMAIL_HOST` keeps the old address active until the new address is confirmed. Without a host, changes apply immediately. Explicit `false` keeps immediate changes even with SMTP configured.

Setting `true` without `EMAIL_HOST` fails readiness. In production, email changes then return `email_send_failed` and leave the address unchanged. Readiness checks the configuration only. Verify delivery separately after configuring SMTP.

### Data Directories

| Directory / Volume | Purpose |
|-------------------|--------|
| `./audio` | Downloaded audio files |
| `./cache` | Temporary cache files |
| `./data` | App data (avatars, migration scripts) |
| `./cookies.txt` | YouTube session cookies: required for downloads, must be writable by user 1000 (see [YouTube Cookies](#youtube-cookies-required-for-downloads)) |
| `pg_data` (Docker volume) | PostgreSQL database — created automatically by Docker Compose |
| `redis_data` (Docker volume) | Redis persistence — created automatically by Docker Compose |

## Passkeys

Add a passkey under **Settings → Passkeys** to sign in with your fingerprint, face or device PIN. Adding one asks for your current password (and two-factor code, when enabled); signing in with one replaces both, because the authenticator has already verified you.

Browsers only allow passkeys on a secure address with a name, so the app must be opened from either:

- an `https://` address with a domain name, listed in `SW_HOST` or `CORS_ALLOWED_ORIGINS`, or
- `http://localhost`.

They do not work over plain HTTP on a LAN or from an IP address; Settings says so when that is the case. A passkey belongs to the exact hostname it was made on, so changing your domain means adding new ones. Administrators can clear a user's passkeys with **Reset 2FA**.

## Media Storage

New downloads are stored per owner as `users/<owner id>/<video id>.<ext>` under the media folder, so one owner's delete or tag edit never affects another's copy. Older installs may have files shared between owners of the same video. They keep working, and an owner gets a private copy the first time their tags change. To separate them all at once:

```bash
docker exec soundwave python manage.py migrate_media_paths          # dry run: counts and space needed
docker exec soundwave python manage.py migrate_media_paths --apply  # add --limit N to work in batches
```

Safe to stop and re-run. No file is moved or deleted; the last owner of each shared file keeps the original.

Storage quotas count downloads and uploads from their stored sizes. Older downloads may have recorded a size of 0, so correct them once after upgrading:

```bash
docker exec soundwave python manage.py reconcile_media_sizes          # dry run
docker exec soundwave python manage.py reconcile_media_sizes --apply  # update stored sizes
```

Artwork kept on the server counts too. Artwork downloaded through the API by an older version has no recorded size; add `--artwork` to the same commands to fill it in.

For a large library, preview one batch at a time. If the first batch prints `last_pk=812`, resume after that key.

```bash
docker exec soundwave python manage.py reconcile_media_sizes --limit 500
docker exec soundwave python manage.py reconcile_media_sizes --limit 500 --start-after 812
```

Repeat the second command with the latest `last_pk` until it prints `last_pk=none`. The key advances even when every file in a batch is missing or already has the correct size. Missing files keep their stored sizes.

To apply the corrections, start again without `--start-after` and add `--apply` to every batch. If interrupted, resume from the last completed batch of that pass.

Deleting a track, playlist, channel or user removes the artwork kept for it. Images left behind by deletions made before that was so can be cleared once:

```bash
docker exec soundwave python manage.py remove_orphan_artwork          # dry run: how many files, how much space
docker exec soundwave python manage.py remove_orphan_artwork --apply
```

One download is limited by `MAX_DOWNLOAD_BYTES` (4 GiB), `MAX_DOWNLOAD_DURATION_SECONDS` (24 hours) and `MIN_FREE_DISK_BYTES` (1 GiB must stay free); all three can be set in the environment. While it runs, a download reserves the most it can hold on disk at once, against both the account's quota and the free space left after other downloads' reservations: the source, plus the converted file written beside it. Converting to FLAC (Best quality) reserves the track's uncompressed size, several times what the finished file takes, so a long FLAC download needs that much room until it finishes; its quota is then settled at the real size. Downloading and converting one track may take up to `DOWNLOAD_TASK_SOFT_LIMIT_SECONDS` (4 hours): converting a long mix is slow on a small server, about 30 minutes for three hours of audio; the default Original quality does not convert. Downloads run in their own worker, `DOWNLOAD_WORKER_CONCURRENCY` (2) at a time, so lyrics, artwork and syncs never wait behind them. An account can hold up to `MAX_UNFINISHED_DOWNLOADS_PER_USER` (10,000) queued downloads that have not completed; past that, links it adds itself are refused until the queue is cleared or drains, and its subscriptions queue only what fits, picking up the rest on later syncs. Admin accounts are not limited. However long the queue is, only about 100 downloads at a time are handed to the workers; every five minutes more follow, with accounts taking turns.

Artwork requests made through the API share the general worker with everything else, so an account can have one artwork download pending at a time and can queue 60 artwork and metadata jobs an hour. The web interface does not use these endpoints.

## What SoundWave contacts

Your browser only ever talks to your own server: artwork, audio and lyrics are served from it. The server itself contacts these services, all over HTTPS.

| Service | When | What is sent | How to turn it off |
|---|---|---|---|
| YouTube, through yt-dlp | When you add a link, and every 15 minutes for each playlist and channel you subscribe to | The video, playlist or channel address, with your `cookies.txt` | Unsubscribe; with no subscriptions nothing is sent |
| YouTube and Google image hosts | Once per downloaded track, playlist and channel, to keep its picture | The image address | Cannot be turned off; nothing is sent once the picture is kept |
| LRCLIB (`lrclib.net`) | Hourly for tracks without lyrics, weekly for earlier misses, and when you open or search lyrics | Track title, artist and length | `AUTO_FETCH_LYRICS=false` stops the hourly and weekly lookups |
| GitHub (`api.github.com`) | At most every 6 hours, when someone opens the app | Nothing about you or your library | `UPDATE_CHECK_ENABLED=false` |
| MusicBrainz and the Cover Art Archive | When you search metadata for a track in the editor | Track title and artist | Do not use the metadata search |
| Last.fm | Every 2 hours for tracks without metadata, daily for channels | Track title and artist, with your API key | Leave `LASTFM_API_KEY` unset |
| Fanart.tv | With the Last.fm lookups, for artist and album art | A MusicBrainz ID, with your API key | Leave `FANART_API_KEY` unset |

With no subscriptions, no API keys and both switches off, an idle server contacts nothing.

Artwork fetches validate every redirect, refuse private and internal addresses, and cap size and time. The compose files keep PostgreSQL and Redis on an internal network with no internet access, but the app must reach them, so it can still reach anything else on its own networks. If other private services share those networks or your LAN, restrict the app container's egress with a firewall as well. Environment proxies (`HTTP_PROXY`) are ignored for these fetches.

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

1. Visit **Playlists**
2. Create a new custom playlist or add a YouTube playlist URL
3. Add audio files from your library

### Using Smart Playlists

Smart Playlists automatically update based on rules you define:

1. Go to **Smart Playlists** in the sidebar
2. **Auto Playlists** (system presets) are created automatically:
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
4. Smart playlists update automatically as your library changes

### Offline Playback (PWA)

1. Install SoundWave as a PWA (click install icon in browser)
2. Open a playlist and tap **Save Offline**
3. Wait for caching to complete (progress shown in snackbar)
4. Playlist is now available offline with audio, lyrics, and metadata!

### Playing Audio

- Click any audio file to start playback
- Use the player controls at the bottom
- Tap the album art to open the visualizer
- Swipe up/down on album art to show/hide lyrics
- Track your listening progress automatically

### Achievements & Streaks

1. Go to **Achievements** in the sidebar (trophy icon)
2. View your **current streak** and weekly activity at the top
3. Browse achievements by category using the tabs:
   - **All** - View all 37 achievements
   - **Tracks** - Song milestones (First Song to 50,000 songs)
   - **Time** - Listening hour milestones
   - **Streaks** - Consecutive day achievements
   - **Variety** - Artist and channel diversity
   - **Special** - Night Owl, Weekend Warrior, etc.
4. Progress bars show how close you are to unlocking each achievement
5. Achievements unlock automatically as you listen - watch for the confetti celebration!

### Yearly Wrapped

1. Click **Yearly Wrapped** in the sidebar (gift icon)
2. View your listening summary for the year:
   - Your **Listening Personality** type
   - **Monthly breakdown** of listening activity
   - **Top 5 Artists** and **Top 5 Tracks** with artwork
   - Total **hours, tracks, artists, and channels**
3. Use the year dropdown to view previous years' summaries

## Development

Choose one of the two paths below. Start in a clean Bash shell on Linux, without settings from another installation. Both paths use Node.js 22.12 or newer (`frontend/.node-version` pins the version used by CI) and npm. Run commands from the checkout root unless shown otherwise.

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
sudo chown -R 1000:1000 ./audio ./cache ./data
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
- Review download logs in the admin panel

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
