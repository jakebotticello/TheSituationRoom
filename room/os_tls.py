"""HTTPS for Setup's downloads, with the server's certificate judged by Windows.

Python's own ssl trusts only the roots already sitting in the Windows store, and a fresh Windows fetches many of them only when Windows itself
first needs one. There a good server can read as CERTIFICATE_VERIFY_FAILED. truststore hands the chain to Windows, which fetches what it lacks.
"""
import ssl
import urllib.request


def urlopen(request, timeout):
    import truststore       # from requirements.txt; imported at the fetch, so a checkout that downloads nothing needs no install
    return urllib.request.urlopen(request, timeout=timeout, context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
