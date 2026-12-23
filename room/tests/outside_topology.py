"""One fixture for the rule tests that judge a call with the checkout as workspace.

The seam's sandbox (ROOM_STATE, chairs, registry, LOCALAPPDATA) lies under the checkout (P23-265), and resolve.Roots drops a
workspace that holds a secret root, so such a test would judge every call outside, and a walker above the sandbox's key roots would
deny as a key reach. A live room keeps its home and LocalAppData outside the repo. `outside_topology(case)` starts the patches that
model that, each cleaned up on `case`, and nothing else: the profile-relative secret roots stay in force, and no path is created.
"""
import os
import pathlib
from unittest import mock

from room import config, resolve

NOT_A_USER = "C:/Users/someone"      # a spelled path outside C:\projects, never created, holding no secret


def outside_topology(case):
    home = pathlib.Path(NOT_A_USER) / "room_home"
    for patch in (mock.patch.object(config, "STATE", home / "state"),
                  mock.patch.object(config, "CHAIRS_ROOT", home / "chairs"),
                  mock.patch.object(resolve, "_homes", return_value=[]),
                  mock.patch.dict(os.environ, {"LOCALAPPDATA": NOT_A_USER + "/AppData/Local"})):
        patch.start()
        case.addCleanup(patch.stop)
