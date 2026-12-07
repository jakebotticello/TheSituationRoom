"""P49-3 acceptance: a person whose universal canon is NOT OWNER-RULES.md + The_Governor.md gets a working machine end to end.

    python -m unittest room.tests.test_distro_universal

One scratch profile: room.init seeds it with her own doc names, then a FRESH process (so room.config reads the seeded machine config the way
a launched room does) builds the project's manifest (the boot), scaffolds a project (Create's file step) and builds its starter anchor
card. The three outputs name her docs, in her order, and spell none of the owner's. Nothing here reads or writes the real machine folder, starts
a daemon or binds a port.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import init

REPO = pathlib.Path(__file__).resolve().parents[2]
DOCS = ["House_Rules.md", "How_We_Work.md"]
JAKE = ("JAKE-RULES", "JAKE-STACK", "The_Governor", "Governor", "claude-reference", "Jake", "brothers in arms")

CHILD = r"""
import json, pathlib, sys, types
from room import canon, config, scaffold, starter_card

base = pathlib.Path(sys.argv[1])
sources_file = base / "canon_sources.json"
sources_file.write_text("{}", encoding="utf-8")

def git_ok(args, **kw):
    pathlib.Path(args[2], ".git").mkdir()
    return types.SimpleNamespace(returncode=0, stderr="")

project = base / "Her Project"
scaffold.scaffold(str(project), sources=sources_file, run=git_ok)
universal = config.CANON_SOURCES[config.PROJECT]["universal"]
foundation = project / "canon" / "foundation"
manifest = canon.manifest("herproject", "oc", 1, sources={"universal": universal, "foundation": str(foundation)}, folder=base / "manifests")
print(json.dumps({"docs": list(config.UNIVERSAL_DOCS),
                  "evidence": canon.import_evidence(project, pathlib.Path(universal) / config.UNIVERSAL_DOCS[0]) is not None,
                  "stub": (project / "CLAUDE.md").read_text(encoding="utf-8"),
                  "reads": [pathlib.Path(p).name for p in manifest["reads"]],
                  "manifest": pathlib.Path(manifest["path"]).read_text(encoding="utf-8"),
                  "card": starter_card.build("herproject", str(foundation), universal)}))
"""


class HerOwnUniversalCanon(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.local = self.base / "local"
        self.local.mkdir()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ROOM_MACHINE_CONFIG", None)
        self.product = self.base / "product"
        (self.product / "frame").mkdir(parents=True)
        for name in init.FRAME_FILES:
            (self.product / "frame" / name).write_text("@echo off\n", encoding="utf-8")
        self.universal = self.base / "Her Stuff" / "universal"          # a space in it, as a Windows profile path often has
        self.universal.mkdir(parents=True)
        (self.universal / DOCS[0]).write_text("---\ntype: rules\ndescription: Her house rules\n---\n# Her rules\n\n## 1. Be kind\n\nAlways kind.\n",
                                              encoding="utf-8")
        (self.universal / DOCS[1]).write_text("# How we work\n\n## Ship it\n\nShip on green.\n", encoding="utf-8")
        init.run(str(self.universal), str(self.product), DOCS)

    def child(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}        # LOCALAPPDATA is the scratch one
        env.update(ROOM_HOME=str(self.base / "home"), ROOM_ID="tsar")
        work = self.base / "work"
        work.mkdir()
        done = subprocess.run([sys.executable, "-c", CHILD, str(work)], cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_boot_create_and_the_starter_card_all_use_her_docs_and_none_of_the_owners(self):
        out = self.child()
        self.assertEqual(out["docs"], DOCS)
        root = pathlib.PureWindowsPath(str(self.universal)).as_posix().replace(" ", "\\ ")
        self.assertTrue(out["stub"].startswith(f"@{root}/{DOCS[0]}\n@{root}/{DOCS[1]}\n\n# Her-Project — "), out["stub"][:200])        # Create
        self.assertTrue(out["evidence"], "the product's own parser does not resolve the CLAUDE.md line Create wrote")
        self.assertEqual(out["reads"][:2], DOCS)                                                                                         # the boot
        self.assertEqual([p for p in out["reads"][2:] if p in DOCS], [])
        self.assertIn(f"## `{DOCS[0]}` (source: `universal/{DOCS[0]}`)", out["card"])                                                  # the starter card
        self.assertIn(f"## `{DOCS[1]}` (source: `universal/{DOCS[1]}`)", out["card"])
        self.assertIn("· **1. Be kind.** Always kind.", out["card"])
        for label in ("stub", "manifest", "card"):
            for jake in JAKE:
                self.assertNotIn(jake, out[label], f"{label} spells {jake!r}")


if __name__ == "__main__":
    unittest.main()
