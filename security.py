"""Who may talk to the local console API, and what the browser may run.

bacpro's web service has no login, and it can write to building equipment, so
it must answer only the console itself.  Binding to 127.0.0.1 keeps the
network out, but not a web page open in the engineer's own browser:

* **DNS rebinding.**  A hostile page makes its own domain resolve to
  127.0.0.1; the browser then treats bacpro's API as that site's own and lets
  the page read and write it.  Every such request carries the attacker's
  domain in its ``Host`` header, so only local host names are accepted.
* **Cross-site requests.**  Any page can make the browser send a form POST or
  a GET (an image, a link) to http://127.0.0.1:5001.  Modern browsers label
  every request with ``Sec-Fetch-Site``; anything but ``same-origin`` (or
  ``none``, a URL the user typed) is refused.  ``Origin`` is checked as well,
  for browsers that do not send the label.

Clients that are not browsers -- the test suites, the launcher's heartbeat,
curl, the build's smoke test -- send neither header and are unaffected; they
cannot be driven by a web page in the first place.

The Content-Security-Policy is the second line against script injection: the
page may only run bacpro's own script file, so markup that slips into the page
(a device that reports HTML in a property, say) cannot execute.
"""
from __future__ import annotations

from urllib.parse import urlsplit

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    # The UI sets inline style attributes (row heights, widths); styles cannot
    # run script, so allowing them inline does not weaken the script policy.
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def _hostname(host_header: str) -> str:
    """The host name in a Host header, without the port; '' if unusable."""
    value = (host_header or "").strip()
    if not value:
        return ""
    if value.startswith("["):                       # [::1]:5001
        return value[1:].split("]", 1)[0].lower()
    return value.rsplit(":", 1)[0].lower() if value.count(":") == 1 else value.lower()


def _port(host_header: str):
    value = (host_header or "").strip()
    tail = value.rsplit("]", 1)[-1] if value.startswith("[") else value
    if ":" in tail and tail.count(":") == 1:
        try:
            return int(tail.rsplit(":", 1)[1])
        except ValueError:
            return None
    return None


def refusal(host: str, headers) -> str | None:
    """Why this request must be refused, or None if it may proceed."""
    if _hostname(host) not in LOCAL_HOSTS:
        return "requests must be addressed to 127.0.0.1 or localhost"
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site and site not in ("same-origin", "none"):
        return f"cross-site request refused ({site})"
    origin = headers.get("Origin")
    if origin == "null":
        return "request from an opaque origin refused"
    if origin:
        parts = urlsplit(origin)
        try:
            origin_port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return "cross-origin request refused"
        own_port = _port(host) or 80
        # Same host *and* same port: another local web app (a dev server on
        # localhost:3000, say) is a different origin and must not drive bacpro.
        if (parts.scheme not in ("http", "https")
                or (parts.hostname or "").lower() not in LOCAL_HOSTS
                or origin_port != own_port):
            return "cross-origin request refused"
    return None
