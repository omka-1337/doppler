"""The Python packages plugins ask for, as the bot sees them.

An operator approves them in the dashboard and the broker installs them into
``packages/<plugin id>``, which is read-only here. What this module does is
find out which are still missing, and make the others importable.

A process has one copy of any module, so plugins do not get versions of their
own: the broker only installs what agrees with the bot and the other plugins.
"""

import importlib
import importlib.metadata
import json
import sys
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from dopplerbot.plugins.manifest import PluginManifest

_REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_ROOT = _REPO_ROOT / "packages"
# Written by the broker; read-only here.
APPROVED_RECORD = _REPO_ROOT / "config" / "packages.json"

# The search path before any plugin adds to it: where the bot's own packages are.
_CORE_PATH = list(sys.path)

# The versions each plugin's folder held when this process started using it.
_active: dict[str, dict[str, str]] = {}


def _versions(path: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for dist in importlib.metadata.distributions(path=path):
        name = dist.metadata["Name"]
        if name:
            found.setdefault(canonicalize_name(name), dist.version)
    return found


def _approved(plugin_id: str) -> dict:
    """What the broker recorded, or nothing if it was for another Python."""
    try:
        entry = json.loads(APPROVED_RECORD.read_text(encoding="utf-8")).get(plugin_id) or {}
    except (OSError, ValueError):
        return {}
    # Compiled packages only work with the version they were installed for.
    return entry if entry.get("python") == "{}.{}".format(*sys.version_info) else {}


def _approved_versions(approved: dict) -> dict[str, str]:
    return {canonicalize_name(p["name"]): p["version"] for p in approved.get("packages", [])}


def needed(manifest: PluginManifest) -> list[str]:
    """The requirements of a plugin that nothing installed satisfies yet."""
    if not manifest.requirements:
        return []
    approved = _approved(manifest.id)
    versions = {**_approved_versions(approved), **_versions(_CORE_PATH)}

    missing = []
    for raw in manifest.requirements:
        try:
            requirement = Requirement(raw)
        except InvalidRequirement:
            missing.append(raw)
            continue
        if requirement.marker and not requirement.marker.evaluate({"extra": ""}):
            continue
        version = versions.get(canonicalize_name(requirement.name))
        if (
            version is None
            or requirement.url
            or not requirement.specifier.contains(version, prereleases=True)
            # Whether an extra is installed cannot be seen, only that it was asked for.
            or (requirement.extras and raw not in approved.get("requirements", []))
        ):
            missing.append(raw)
    return missing


def activate(plugin_id: str) -> None:
    """Let this process import what was approved for a plugin."""
    versions = _approved_versions(_approved(plugin_id))
    folder = PACKAGES_ROOT / plugin_id
    if not versions or not folder.is_dir():
        return
    # Last, so that the bot's own packages always win.
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
    _active.setdefault(plugin_id, versions)
    importlib.invalidate_caches()


def is_outdated(plugin_id: str) -> bool:
    """Whether this process may still hold a version that has been replaced."""
    now = _approved_versions(_approved(plugin_id))
    return any(now.get(name, version) != version for name, version in _active.get(plugin_id, {}).items())
