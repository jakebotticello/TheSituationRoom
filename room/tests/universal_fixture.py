"""The universal doc names for tests (P49-3). The product has no default names: config.UNIVERSAL_DOCS is the person's own list from the
machine config, and canon.universal_docs() refuses an empty one. A test that boots, anchors, snapshots or builds a starter card
therefore sets the list it uses; most keep the two names their fixtures have always written (OWNER_DOCS), and a test that proves the list
is the person's own passes other names.

    from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule     # a whole module, the OWNER_DOCS names
    universal_fixture.use(self, ("a.md", "b.md"))                                                   # one test, its own names

config.UNIVERSAL_ROOT (the machine config's universal_root, which scaffold's CLAUDE.md stub imports from) is set beside it, to ROOT.

The value is set and restored by hand, never through mock.patch: a module that cleans up with mock.patch.stopall (test_anchor) would
stop a started patch after its first test and leave the rest with no list.
"""
from room import config

OWNER_DOCS = ("OWNER-RULES.md", "The_Governor.md")
ROOT = "C:/fixture/universal"
_saved = []


def use(test, names=OWNER_DOCS, root=ROOT):
    """Set config.UNIVERSAL_DOCS to `names` and config.UNIVERSAL_ROOT to `root` for the test's life."""
    for key, value in (("UNIVERSAL_DOCS", tuple(names)), ("UNIVERSAL_ROOT", root)):
        test.addCleanup(setattr, config, key, getattr(config, key))
        setattr(config, key, value)


def set_up():
    """A module's setUpModule: the OWNER_DOCS names and ROOT until tear_down."""
    _saved.append((config.UNIVERSAL_DOCS, config.UNIVERSAL_ROOT))
    config.UNIVERSAL_DOCS, config.UNIVERSAL_ROOT = OWNER_DOCS, ROOT


def tear_down():
    """A module's tearDownModule."""
    config.UNIVERSAL_DOCS, config.UNIVERSAL_ROOT = _saved.pop()
