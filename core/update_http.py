"""Update transport, loaded only by an update job."""
import urllib.error
import urllib.parse
import urllib.request

from core import updater

_REAL_URLOPEN = urllib.request.urlopen


class _TrustedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP downgrades, non-HTTPS schemes, and untrusted redirect hosts."""

    def __init__(self, *, allow_mirrors: bool = False):
        super().__init__()
        self._allow_mirrors = bool(allow_mirrors)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not updater._is_trusted_url(resolved, allow_mirrors=self._allow_mirrors):
            raise urllib.error.URLError(f"Blocked untrusted redirect target: {resolved}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _open_trusted_url(req: urllib.request.Request, *, timeout: float, allow_mirrors: bool = False):
    if not updater._is_trusted_url(req.full_url, allow_mirrors=allow_mirrors):
        raise urllib.error.URLError(f"Blocked untrusted URL: {req.full_url}")
    if urllib.request.urlopen is not _REAL_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    opener = urllib.request.build_opener(_TrustedRedirectHandler(allow_mirrors=allow_mirrors))
    return opener.open(req, timeout=timeout)
