"""The steward_link tests fake the wire through local_http.identity, open_local and answer. attest.request now owns the proof and the
send on one socket (room/tests/test_attest.py pins that with real sockets), so these tests stand attest.request in for exactly the
pair they already fake: identity None is a refused connection, another room id is a refused proof, an opener failure is a request
that had begun to leave. What steward_link makes of each (kinds, messages, stamps, budgets) is what they pin."""
import http.client
import urllib.error
import urllib.request

from room import attest, local_http


def legacy_request(port, *, token, direction, sender, recipient, prove_path, extra=None, method, path, body=None, headers=None,
                   proof_timeout=local_http.PEER_TIMEOUT_S, timeout, mark=None):
    mark = mark or (lambda stage: None)
    try:
        identity = local_http.identity(port)
    except (OSError, ValueError) as exc:
        raise attest.NotSent(exc) from None
    if identity is None:
        raise attest.NotSent(ConnectionRefusedError())
    if identity.get("room_id") != recipient:
        raise attest.ProofRefused(f"port {port} did not prove it is {recipient}")
    mark("identity")
    request = urllib.request.Request(f"http://{local_http.HOST}:{port}{path}", data=body, method=method, headers=headers or {})

    def opened():
        mark("opener_start")
        try:
            response = local_http.open_local(request, timeout)
        except urllib.error.HTTPError:       # an error status is headers in
            mark("headers")
            raise
        finally:
            mark("opener_end")
        mark("headers")
        return response
    try:
        status, raw = local_http.answer(opened)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise attest.MaybeSent(exc) from None
    mark("body")
    return status, raw
