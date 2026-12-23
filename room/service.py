"""The builtin Steward room: one descriptor the product owns, never a registry row (P23-2, plan r3 §1.1 and §1.4).

    service.steward(version_dir)   the descriptor room.host binds and serves
    service.lookup(room_id)        the row a caller addresses a room by: the registry's, the descriptor's for `steward`

Imports only os, pathlib, coderef, ports and registry, none of which imports room.config: room.host builds the descriptor
before it binds the room's identity.
"""
import dataclasses
import os
import pathlib

from . import coderef, ports, registry

ID = "steward"
PORT = ports.STEWARD                                    # the machine setting (room/ports.py), else 8781
REQUIRED = ("The_Steward.md", "Steward_Charter.md")      # canon/steward/, from the installed version
TASK = "TSaRRoom_steward"                               # a per-room task's name for this id; the host never registers one


@dataclasses.dataclass(frozen=True)
class Descriptor:
    id: str
    arc: str
    port: int
    home: str              # %LOCALAPPDATA%\TSaR\rooms\steward: state, chairs, attachments; fenced like any room home
    workspace: str         # %LOCALAPPDATA%\TSaR\steward\workspace: the chairs' cwd; writable, not a repo
    foundation: str        # <version dir>\canon\steward
    tag: str

    def row(self):
        """The descriptor in a registry row's shape, for the callers that read one."""
        return {"id": self.id, "display_name": "Steward", "project_dir": self.workspace, "arc": self.arc,
                "port": self.port, "room_home": self.home, "canon_foundation": self.foundation, "hidden": False}


def steward(version_dir):
    """The Steward's descriptor for the version installed at `version_dir`. LOCALAPPDATA unset raises by name."""
    home = registry.default_home(ID)                    # refuses an unset LOCALAPPDATA, and a home that is a file
    return Descriptor(id=ID, arc=ID, port=PORT, home=home,
                      workspace=str(pathlib.Path(os.environ["LOCALAPPDATA"]) / "TSaR" / ID / "workspace"),
                      foundation=str(pathlib.Path(version_dir) / "canon" / ID), tag=registry.tag_of({"arc": ID}))


def lookup(room_id, path=None):
    """The row `room_id` is addressed by. `steward` is always the descriptor of this process's own version, even beside
    a legacy row of that id: the host's conflict gate refuses to serve while such a row exists. Any other id is
    registry.get's, which raises RegistryError for an unknown one."""
    if room_id == ID:
        return steward(coderef.ROOT).row()
    return registry.get(room_id, path)
