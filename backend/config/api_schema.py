"""Which operations the generated API description (/api/schema/, /api/docs/) covers.

Most views build their answers by hand, and a generator can only guess at those. A guess that
is wrong is worse than a gap, so the description is limited to the views named here. Each one
is written out with `extend_schema` and checked against its real answer in
common/tests/test_api_schema.py. To describe another view: annotate it, add it here, and add
its check there.
"""

from config.version import APP_VERSION

DOCUMENTED_VIEWS = frozenset({
    'audio.views_segments.AudioSplitView',
    'audio.views_segments.AudioSegmentsView',
    'stats.views.WidgetStatsView',
    'appsettings.views.AppConfigView',
})

# How the dashboard widget signs in. The generator cannot work this out from the
# authentication class, so the views that use it name this scheme themselves.
API_KEY_SCHEME = 'ApiKey'
API_KEY_SECURITY_SCHEMES = {
    API_KEY_SCHEME: {
        'type': 'apiKey',
        'in': 'header',
        'name': 'Authorization',
        'description': 'Send `Authorization: ApiKey <key>`. `Token <key>` and a `key` query parameter are accepted too.',
    },
}

CANONICAL_PREFIX = '/api/'
ALIAS_PREFIX = '/api/v1/'

API_DESCRIPTION = (
    'Audio archiving and streaming platform.\n\n'
    'This description covers a chosen set of operations, each checked against what the server '
    'really answers. The rest of the API exists and works, but is not described here. '
    f'Every path under {CANONICAL_PREFIX} also answers under {ALIAS_PREFIX}, which is kept for '
    'older clients and listed once.'
)


def _is_documented(path, _path_regex, _method, callback):
    view = callback.cls
    is_canonical_path = path.startswith(CANONICAL_PREFIX) and not path.startswith(ALIAS_PREFIX)
    return is_canonical_path and f'{view.__module__}.{view.__name__}' in DOCUMENTED_VIEWS


def keep_documented_operations(endpoints):
    """drf-spectacular preprocessing hook: the endpoints to describe, out of all that are routed."""
    return [endpoint for endpoint in endpoints if _is_documented(*endpoint)]


def describe_scope_and_version(result, **_context):
    """drf-spectacular postprocessing hook: the running version, what is covered, and the API-key sign-in."""
    result['info']['version'] = APP_VERSION
    result['info']['description'] = API_DESCRIPTION
    result.setdefault('components', {}).setdefault('securitySchemes', {}).update(API_KEY_SECURITY_SCHEMES)
    return result
