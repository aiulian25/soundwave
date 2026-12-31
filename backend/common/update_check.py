"""Self-hosted update check.

Compares the running ``APP_VERSION`` against the latest GitHub Release. Runs entirely
server-side (so users' browsers are never exposed to GitHub) and is cached in Redis so
we never hammer the API. It *fails closed* — any network/parse error advertises "no
update" rather than raising into the request.
"""

import logging

import requests
from django.conf import settings
from django.core.cache import cache

from config.version import APP_VERSION, GITHUB_REPO, GITHUB_REPO_URL

logger = logging.getLogger(__name__)

_CACHE_KEY = "app_update_info:v2"  # v2: cache only the GitHub lookup, never current_version
_CACHE_TTL = 6 * 60 * 60           # 6h on success
_CACHE_TTL_ERROR = 30 * 60         # 30m on failure (don't spam GitHub on flaky networks)
_GITHUB_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def _parse_semver(value):
    """'v1.12.0' / '1.12.0' -> (1, 12, 0). Non-numeric suffixes are ignored."""
    out = []
    for part in (value or "").lstrip("vV").split(".")[:3]:
        digits = ""
        for ch in part:
            if ch.isdigit():
                digits += ch
            else:
                break
        out.append(int(digits) if digits else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out)


def _fetch_github():
    """Fetch the latest release from GitHub. Only this (remote) part is cached."""
    resp = requests.get(
        _GITHUB_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "SoundWave-UpdateCheck",
        },
        timeout=6,
    )
    resp.raise_for_status()
    data = resp.json()
    return {
        "latest_version": (data.get("tag_name") or "").lstrip("vV"),
        "release_url": data.get("html_url") or GITHUB_REPO_URL,
        "release_notes": data.get("body") or "",
        "published_at": data.get("published_at"),
        "checked": True,
    }


# What is reported when GitHub was not asked, or could not be: no update, and say so.
_NOT_CHECKED = {
    "latest_version": "",
    "release_url": GITHUB_REPO_URL,
    "release_notes": "",
    "published_at": None,
    "checked": False,
}


def get_update_info(force=False):
    """Return current/latest version and whether an update is available.

    ``current_version`` is the running build's APP_VERSION and is ALWAYS computed live —
    only the GitHub release lookup is cached. (Caching ``current_version`` would make an
    image upgrade keep reporting the old version until the cache expired, since Redis
    outlives the app container.) Never raises.
    """
    if not settings.UPDATE_CHECK_ENABLED:
        return _update_info(_NOT_CHECKED)

    if not force:
        try:
            cached = cache.get(_CACHE_KEY)
            if cached is not None:
                return _update_info(cached)
            # Reserve the retry window even if the eventual cache write fails.
            if not cache.add(_CACHE_KEY, _NOT_CHECKED, _CACHE_TTL_ERROR):
                return _update_info(_NOT_CHECKED)
        except Exception:
            logger.info("Update cache unavailable, skipping lookup")
            return _update_info(_NOT_CHECKED)

    try:
        github = _fetch_github()
    except Exception:
        logger.info("Update lookup failed")
        github = _NOT_CHECKED

    try:
        cache.set(_CACHE_KEY, github, _CACHE_TTL_ERROR if github is _NOT_CHECKED else _CACHE_TTL)
    except Exception:
        logger.info("Could not cache update result")
    return _update_info(github)


def _update_info(github):
    latest = github.get("latest_version") or APP_VERSION
    return {
        "current_version": APP_VERSION,
        "latest_version": latest,
        "update_available": _parse_semver(latest) > _parse_semver(APP_VERSION),
        "release_url": github.get("release_url") or GITHUB_REPO_URL,
        "release_notes": github.get("release_notes", ""),
        "published_at": github.get("published_at"),
        "repo_url": GITHUB_REPO_URL,
        "checked": github.get("checked", False),
    }
