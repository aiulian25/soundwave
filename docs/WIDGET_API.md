# SoundWave Widget API

SoundWave provides a TubeArchivist-compatible widget API for integration with dashboard applications like Homepage.

## Overview

The widget API allows external dashboards to display SoundWave statistics. It uses API key authentication identical to TubeArchivist, making it fully compatible with the Homepage TubeArchivist widget.

## TubeArchivist-Compatible Endpoints (for Homepage)

These endpoints are fully compatible with the Homepage dashboard's TubeArchivist widget:

| Endpoint | Response | Description |
|----------|----------|-------------|
| `GET /api/stats/download` | `{"pending": N}` | Pending downloads |
| `GET /api/stats/video` | `{"doc_count": N}` | Total audio files |
| `GET /api/stats/channel` | `{"doc_count": N}` | Subscribed channels |
| `GET /api/stats/playlist` | `{"doc_count": N}` | Total playlists |

### Authentication

Send the key in a **request header**. Either form is accepted:

```
Authorization: ApiKey YOUR_API_KEY
Authorization: Token YOUR_API_KEY
```

`Token` is the TubeArchivist-compatible spelling, so Homepage's TubeArchivist widget
works unchanged.

#### Query parameter (discouraged)

`?key=YOUR_API_KEY` still works for clients that cannot set headers, but prefer a header
wherever you can: a key in the URL leaks into browser history, `Referer` headers sent to
third parties, bookmarks, and any reverse proxy's access log. SoundWave's own gunicorn
access log records the path without the query string, but an upstream proxy you put in
front of it may not. If you must use `?key=`, issue that key a dedicated, least-privilege
API key you can revoke on its own.

## Homepage Dashboard Configuration

Add SoundWave to your Homepage dashboard using the TubeArchivist widget type:

```yaml
- SoundWave:
    icon: http://your-soundwave-host:8889/img/logo.png
    href: http://your-soundwave-host:8889
    statusStyle: "dot"
    description: Self-Hosted Music
    widget:
      type: tubearchivist
      url: http://your-soundwave-host:8889
      key: YOUR_API_KEY_HERE
      fields: ["downloads", "videos", "channels", "playlists"]
```

### Widget Fields

Available fields (these map to the TubeArchivist widget fields):
- `downloads` - Pending downloads count
- `videos` - Total audio files (uses "videos" field name for compatibility)
- `channels` - Subscribed channels
- `playlists` - Total playlists

## Combined Stats Endpoint (Alternative)

For custom integrations, a combined endpoint is also available:

```
GET /api/stats/widget/
Authorization: ApiKey YOUR_API_KEY
```

Response:
```json
{
  "downloads": 150,
  "audio": 500,
  "channels": 10,
  "playlists": 25,
  "pending_downloads": 5,
  "total_duration": 3600000,
  "total_size_bytes": 5368709120,
  "storage_used_gb": 5.0
}
```

## Managing API Keys

### Via Web UI

Navigate to **Settings > API Keys** to create, view, and manage your API keys.

### Via API

**List API Keys:**
```bash
curl -H "Authorization: Token YOUR_AUTH_TOKEN" \
  https://soundwave.example.com/api/user/api-keys/
```

**Create API Key:**
```bash
curl -X POST \
  -H "Authorization: Token YOUR_AUTH_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "Homepage Widget", "permission": "read"}' \
  https://soundwave.example.com/api/user/api-keys/
```

Response:
```json
{
  "id": 1,
  "name": "Homepage Widget",
  "key": "8f6a3932a40685a6eae271d483aa7f4bfdbff60b",
  "key_prefix": "8f6a3932",
  "permission": "read",
  "created_at": "2026-02-23T12:00:00Z",
  "message": "Save this API key! It will only be shown once."
}
```

**Delete API Key:**
```bash
curl -X DELETE \
  -H "Authorization: Token YOUR_AUTH_TOKEN" \
  https://soundwave.example.com/api/user/api-keys/1/
```

## API Key Scopes

Widget keys support these GET requests under both `/api/` and `/api/v1/`.

| Field | Access granted |
|-------|----------------|
| `scope_stats` | Enabled by default. Read `stats/widget/`, `stats/download`, `stats/video`, `stats/channel` and `stats/playlist`. |
| `scope_audio` | Read the key owner's track artwork only at `audio/<youtube_id>/artwork/`. No streaming or file access. |
| `scope_channels`, `scope_playlists`, `scope_downloads` | Reserved for compatibility. These flags grant no access. |
| `permission` | The API stores `read`, `write` and `admin` labels for compatibility. None grants additional access. |

For example, request artwork with a key that has `scope_audio` enabled. Replace `TRACK_ID` with the track's YouTube ID.

```bash
curl -H "Authorization: ApiKey YOUR_API_KEY" \
  "https://soundwave.example.com/api/audio/TRACK_ID/artwork/" -o artwork.jpg
```

## Security Notes

1. **Key Storage**: API keys are stored as SHA-256 hashes. The full key is only shown once when created.
2. **Key Prefix**: Each key shows a prefix (first 8 characters) for identification.
3. **Expiration**: Keys can have optional expiration dates.
4. **Revocation**: Keys can be disabled or deleted at any time.
5. **Read-Only**: By default, widget keys are read-only with stats scope only.

## Example: Testing the API

Test your API key:

```bash
# Preferred: key in a header, never in the URL
curl -H "Authorization: ApiKey YOUR_API_KEY" \
  "https://soundwave.example.com/api/stats/widget/"

# TubeArchivist-compatible spelling
curl -H "Authorization: Token YOUR_API_KEY" \
  "https://soundwave.example.com/api/stats/widget/"
```

Expected response:
```json
{
  "downloads": 0,
  "audio": 0,
  "channels": 0,
  "playlists": 0,
  "pending_downloads": 0,
  "total_duration": 0,
  "total_size_bytes": 0,
  "storage_used_gb": 0.0
}
```
