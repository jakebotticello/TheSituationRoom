"""A stand-in default Codex pin for tests (P49-9). With no `codex_pin` in the machine config, codex.MANIFEST holds no exe or hashes; a test that
reads the fleet's default build (check_binary, check_schema, drift's codex exec, a guest's `codex queue`, vendors.check) calls use(self) first.

    from room.tests import codex_pin
    codex_pin.use(self)         # in setUp: the pin is in codex.MANIFEST until the test's cleanup
"""
from unittest import mock

from room import codex

PIN = {"exe": r"C:\codex-pin\codex.exe", "exe_sha256": "11" * 32, "schema_sha256": "22" * 32}


def use(test):
    patcher = mock.patch.dict(codex.MANIFEST, PIN)
    patcher.start()
    test.addCleanup(patcher.stop)
