"""The one transport every Python client of the room sends its bearer through (P19 credential path; REV room:195554).

    open_local(req, timeout) -> the response
    identity(port, timeout)  -> a room's /api/identity dict, None when refused, else raises

It checks the request's URL BEFORE any network I/O: http, the numeric host 127.0.0.1, an explicit valid port, no userinfo,
query or fragment. It then opens with no proxy (so a system or registry proxy never sees the token) and with a redirect
handler that refuses every redirect (so a 301, 302 or 303 reaches the caller as an HTTPError and no second request, and no
Authorization header, goes anywhere). Transport only: what a client does with a refusal stays that client's own.

Stdlib only; the chair hooks run as bare scripts and import it as a sibling file.
"""
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

HOST = "127.0.0.1"
PEER_TIMEOUT_S = 2                       # identity()'s default: a peer room that is up answers at once


class BadRoomURL(ValueError):
    pass


def check(url):
    """-> url, or raises BadRoomURL naming what is wrong. The only origin a bearer is ever attached to."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except (ValueError, AttributeError) as e:
        raise BadRoomURL(f"{url!r} is not a URL ({e})") from None
    if parts.scheme != "http" or parts.hostname != HOST or "@" in parts.netloc:
        raise BadRoomURL(f"{url!r} is not http://{HOST}:<port>: the room's token is only sent to the room on this machine")
    if not port:
        raise BadRoomURL(f"{url!r} names no port")
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise BadRoomURL(f"{url!r} carries a query or fragment")
    return url


class _Refuse(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                      # the 3xx falls through to HTTPError: no second request is made


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Refuse)


def open_local(req, timeout):
    check(req.full_url)
    return _OPENER.open(req, timeout=timeout)


def answer(opened):
    """-> (status, body bytes) of the response `opened()` returns, an HTTP error status included (its body is read, capped). A
    connection failure raises OSError. The room's clients of the switchboard share this one reading of an answer."""
    try:
        with opened() as response:
            return response.status, response.read(65536)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(4096)


def get_local(url, params, headers, timeout):
    """GET `url` with `params` as its query, through the same checked origin, no proxy and no redirect as open_local. The query
    is added only after check() has passed the bare URL, so a caller cannot smuggle one into the origin."""
    request = urllib.request.Request(f"{check(url)}?{urllib.parse.urlencode(params)}", headers=headers)
    return _OPENER.open(request, timeout=timeout)


def identity(port, timeout=PEER_TIMEOUT_S):
    """The room on `port`'s /api/identity -> its dict; None ONLY when the connection is REFUSED (nothing listens). Every other
    failure raises: a hang, a reset, an HTTP error, a non-HTTP answer (OSError), a bad port or a body that is not a JSON
    object, null and a list included (ValueError). What a caller does with a raise is its own: the key store blocks, the
    phone reads "not running"."""
    try:
        with open_local(urllib.request.Request(f"http://{HOST}:{port}/api/identity"), timeout) as response:
            body = json.loads(response.read())
    except OSError as e:
        if isinstance(getattr(e, "reason", e), ConnectionRefusedError):
            return None
        raise
    except http.client.HTTPException as e:         # something that is not a room listens on the port: not an OSError
        raise OSError(f"/api/identity: {e!r}") from e
    if not isinstance(body, dict):
        raise ValueError(f"/api/identity answered {type(body).__name__}, not an object")
    return body
