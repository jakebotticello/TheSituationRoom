import inspect
import ssl
import sys
import types
import unittest
import urllib.request
from unittest import mock

from room import codeboard_runtime_cache, os_tls, preview_setup


class Context:
    def __init__(self, protocol):
        self.protocol = protocol


class OsTls(unittest.TestCase):
    def test_the_request_goes_out_with_windows_judging_the_certificate(self):
        fake = types.SimpleNamespace(SSLContext=Context)       # truststore is the installed product's package, not this box's
        with mock.patch.dict(sys.modules, {"truststore": fake}), mock.patch.object(urllib.request, "urlopen") as opened:
            self.assertIs(os_tls.urlopen("request", timeout=7), opened.return_value)
        args, kwargs = opened.call_args
        self.assertEqual((args, kwargs["timeout"], kwargs["context"].protocol), (("request",), 7, ssl.PROTOCOL_TLS_CLIENT))

    def test_both_of_setups_downloads_use_it(self):
        for fetch in (codeboard_runtime_cache.prepare, preview_setup._fetch):
            self.assertIs(inspect.signature(fetch).parameters["open_url"].default, os_tls.urlopen, fetch.__qualname__)
