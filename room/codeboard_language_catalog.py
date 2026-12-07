"""The install-managed language-server catalog (P52-13). The only place a language server's command line is built.

    Catalog(manifest_path, runtime_root)    the pinned manifest and the folder the install staged its runtime into
    resolve(language) -> Launch             node.exe, the server's entry and its settings, all under runtime_root

Nothing here takes a program, an argument or a search path from a caller, a repository or PATH. resolve() refuses with
Unavailable, naming what is missing or different, unless node.exe has the pinned sha256 and each of the profile's
packages is the pinned version. The whole payload's hashes are the installer's check (P52-14); these two are what stops a
half-staged or swapped runtime from being started.
"""
import hashlib
import json
import os
from typing import NamedTuple

# language -> {file extension: the LSP languageId it is opened with}
LANGUAGES = {
    "python": {".py": "python", ".pyi": "python"},
    "typescript": {".ts": "typescript", ".tsx": "typescriptreact", ".mts": "typescript", ".cts": "typescript",
                   ".js": "javascript", ".jsx": "javascriptreact", ".mjs": "javascript", ".cjs": "javascript"},
}


class Unavailable(Exception):
    """Why a language server cannot be started, in words a person can act on."""


class Launch(NamedTuple):
    argv: list
    cwd: str
    options: dict                       # the LSP initializationOptions


def language_of(path):
    """-> (language, languageId), or None when no server covers the file."""
    extension = os.path.splitext(path)[1].lower()
    for language, extensions in LANGUAGES.items():
        if extension in extensions:
            return language, extensions[extension]
    return None


def _keys(value, keys, where):
    if not isinstance(value, dict):
        raise Unavailable(f"runtime manifest: {where} is not an object")
    unknown, missing = sorted(set(value) - set(keys)), sorted(set(keys) - set(value))
    if unknown or missing:
        raise Unavailable(f"runtime manifest: {where} " + (f"has unknown key '{unknown[0]}'" if unknown
                                                          else f"lacks '{missing[0]}'"))
    return value


def read_manifest(path):
    try:
        with open(path, encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError) as err:
        raise Unavailable(f"runtime manifest cannot be read: {err}") from None
    _keys(manifest, ("schema", "node", "packages", "profiles"), "the manifest")
    if manifest["schema"] != 1:
        raise Unavailable(f"runtime manifest: schema {manifest['schema']!r} is not 1")
    _keys(manifest["node"], ("version", "license", "url", "archiveSha256", "exe", "exeSha256", "notices"), "node")
    for index, package in enumerate(manifest["packages"]):
        _keys(package, ("name", "version", "license", "url", "integrity", "notices"), f"packages[{index}]")
    for row in (manifest["node"], *manifest["packages"]):
        if not (isinstance(row["notices"], dict) and row["notices"]):
            raise Unavailable(f"runtime manifest: {row['url']} binds no license file")
    _keys(manifest["profiles"], tuple(LANGUAGES), "profiles")
    names = {package["name"] for package in manifest["packages"]}
    for language, profile in manifest["profiles"].items():
        extra = ("tsserver",) if language == "typescript" else ()
        _keys(profile, ("packages", "entry", *extra), f"profiles.{language}")
        for name in profile["packages"]:
            if name not in names:
                raise Unavailable(f"runtime manifest: profiles.{language} names unpinned package '{name}'")
    return manifest


class Catalog:
    def __init__(self, manifest_path, runtime_root):
        self.manifest_path, self.runtime_root = str(manifest_path), os.path.abspath(str(runtime_root))
        self._launches = {}             # a passed check is kept; a refusal is asked again next time

    def resolve(self, language):
        launch = self._launches.get(language)
        if launch is None:
            launch = self._launches[language] = self._check(language)
        return launch

    def _file(self, relative):
        root = os.path.realpath(self.runtime_root)
        path = os.path.realpath(os.path.join(root, relative))
        if not os.path.normcase(path).startswith(os.path.normcase(root) + os.sep):
            raise Unavailable(f"runtime manifest: '{relative}' leaves the runtime folder")
        if not os.path.isfile(path):
            raise Unavailable(f"the language runtime is not installed: '{relative}' is missing")
        return path

    def _check(self, language):
        manifest = read_manifest(self.manifest_path)
        if language not in manifest["profiles"]:
            raise Unavailable(f"no language server profile for '{language}'")
        profile, node = manifest["profiles"][language], manifest["node"]
        exe = self._file(node["exe"])
        with open(exe, "rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != node["exeSha256"]:
                raise Unavailable(f"the installed node.exe is not the pinned Node {node['version']} (sha256 differs)")
        pinned = {package["name"]: package["version"] for package in manifest["packages"]}
        for name in profile["packages"]:
            described = self._file(f"node_modules/{name}/package.json")
            try:
                with open(described, encoding="utf-8") as handle:
                    installed = json.load(handle).get("version")
            except (OSError, ValueError, AttributeError) as err:
                raise Unavailable(f"installed package '{name}' cannot be read: {err}") from None
            if installed != pinned[name]:
                raise Unavailable(f"installed {name} is {installed!r}, pinned is {pinned[name]}")
        argv = [exe, self._file(profile["entry"]), "--stdio"]
        options = {}
        if language == "typescript":
            # The pinned tsserver, never the checkout's node_modules copy, and nothing fetched on the repository's behalf.
            # No syntax server: a first question must wait for the project, not be answered from the open file alone.
            options = {"tsserver": {"path": self._file(profile["tsserver"]), "useSyntaxServer": "never"},
                       "disableAutomaticTypingAcquisition": True}
        return Launch(argv, self.runtime_root, options)
