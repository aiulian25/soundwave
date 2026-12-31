"""Diagnostics for metadata lookups whose request URLs can contain credentials."""
import pylast


def log_provider_failure(logger, operation, error, *, response=None):
    """Use a fixed operation label. Never pass exceptions or response text to logging."""
    status = 'unavailable'
    log = logger.error
    if isinstance(error, pylast.WSError):
        # Last.fm sends its own error code as an XML attribute, alongside free text.
        code = error.get_id()
        if isinstance(code, str) and 1 <= len(code) <= 2 and code.isascii() and code.isdecimal():
            code = int(code)
        if type(code) is int and 0 < code < 100:
            status = f'api-{code}'
        log = logger.warning
    else:
        # A Requests response with an error status is falsey, but still has a code.
        if response is None:
            response = getattr(error, 'response', None)
        code = getattr(response, 'status_code', None)
        if isinstance(code, int) and 100 <= code <= 599:
            status = int(code)
            if code == 404:
                log = logger.warning

    log('%s failed (status=%s, exception=%s)', operation, status, type(error).__name__)
