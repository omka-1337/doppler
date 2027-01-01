"""Python packages for plugins.

A plugin lists what it needs in its manifest. Nothing is installed because of
that alone: the operator is first shown what pip would install, dependencies
included, and approves exactly those files.

This runs here for the same reason plugins are installed here -- the bot can
only read the result. It is also why only wheels are accepted: installing one
copies files, while building anything else runs its code, and this container
has the Docker socket.
"""

import asyncio
import hashlib
import json
import logging
import re
import shutil
import sys
import tempfile
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from broker import sources
from dopplerbot.plugins.manifest import PluginManifest

log = logging.getLogger("broker.packages")

PACKAGES_ROOT = Path("/packages")

PLAN_SECONDS = 180
INSTALL_SECONDS = 600

# Plans someone was shown and may still approve, by plugin id.
_plans: dict[str, dict] = {}
_lock = asyncio.Lock()


class PackageError(Exception):
    """Raised when packages cannot be installed, with a reason to show."""


def _record_file() -> Path:
    return sources.CONFIG_DIR / "packages.json"


def load_approved() -> dict:
    return sources._read_json(_record_file(), {})


def _save_approved(approved: dict) -> None:
    path = _record_file()
    staging = path.with_suffix(".tmp")
    staging.write_text(json.dumps(approved, indent=2) + "\n", encoding="utf-8")
    staging.replace(path)


def _check(raw: str) -> str:
    """Only a package from the index, by name: not a URL, a path or a pip option."""
    try:
        requirement = Requirement(raw)
    except InvalidRequirement as e:
        raise PackageError(f"{raw!r} is not a valid package requirement.") from e
    if requirement.url:
        raise PackageError(f"{raw!r} is a link. Only packages from PyPI can be installed.")
    return str(requirement)


async def _pip(*arguments: str, timeout: float) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pip", "install", "--quiet", "--no-input", "--no-cache-dir",
        "--disable-pip-version-check", "--root-user-action=ignore", "--only-binary=:all:", *arguments,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException as e:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if isinstance(e, asyncio.TimeoutError):
            raise PackageError("This took too long. Try again later.") from e
        raise

    if process.returncode:
        output = stderr.decode(errors="replace")
        log.warning("pip failed:\n%s", output)
        errors = re.findall(r"^ERROR: (?!ResolutionImpossible)(.+)$", output, re.MULTILINE)
        message = "\n".join(errors) or output.strip()[-500:] or "pip failed."
        if "No matching distribution" in message:
            message += "\nOnly packages with a ready-made build (a wheel) for the bot's Python can be installed."
        elif "conflicting dependencies" in message:
            message += "\nIt needs other versions than the bot or another plugin."
        raise PackageError(message)


def _constraints(core: dict[str, str], plugin_id: str) -> dict[str, str]:
    """Versions that are settled, because the bot or another plugin uses them."""
    settled = {}
    for other, entry in load_approved().items():
        if other != plugin_id:
            settled.update({canonicalize_name(p["name"]): p["version"] for p in entry["packages"]})
    for name, version in core.items():
        try:
            settled[canonicalize_name(str(name), validate=True)] = str(Version(str(version)))
        except (InvalidVersion, ValueError):
            log.warning("Ignoring the installed package %r %r", name, version)
    return settled


async def plan(manifest: PluginManifest, core: dict[str, str]) -> dict:
    """Work out what a plugin needs on top of `core`, without installing it."""
    requirements = [_check(raw) for raw in manifest.requirements]
    if not requirements:
        raise PackageError("This plugin needs no packages.")

    async with _lock:
        with tempfile.TemporaryDirectory() as folder:
            constraints = Path(folder) / "constraints.txt"
            constraints.write_text("".join(
                f"{name}=={version}\n" for name, version in _constraints(core, manifest.id).items()
            ), encoding="utf-8")
            report = Path(folder) / "report.json"
            await _pip("--dry-run", "--ignore-installed", "--report", str(report),
                       "--constraint", str(constraints), "--", *requirements, timeout=PLAN_SECONDS)
            found = json.loads(report.read_text(encoding="utf-8"))["install"]

        provided = {canonicalize_name(name) for name in core}
        packages = sorted((
            {
                "name": item["metadata"]["name"],
                "version": item["metadata"]["version"],
                "summary": item["metadata"].get("summary") or "",
                "requested": bool(item.get("requested")),
                "sha256": item["download_info"]["archive_info"]["hashes"]["sha256"],
            }
            for item in found if canonicalize_name(item["metadata"]["name"]) not in provided
        ), key=lambda p: (not p["requested"], p["name"].lower()))

        content = json.dumps([manifest.requirements, packages], sort_keys=True)
        fingerprint = hashlib.sha256(content.encode()).hexdigest()
        _plans[manifest.id] = {
            "requirements": manifest.requirements, "packages": packages, "fingerprint": fingerprint,
        }
    return {"packages": packages, "fingerprint": fingerprint}


async def approve(manifest: PluginManifest, fingerprint: str) -> dict:
    """Install a plan exactly as it was shown."""
    async with _lock:
        planned = _plans.get(manifest.id)
        if planned is None or planned["fingerprint"] != fingerprint or planned["requirements"] != manifest.requirements:
            raise PackageError("The list of packages has changed. Review it again.")

        PACKAGES_ROOT.mkdir(parents=True, exist_ok=True)
        staging = PACKAGES_ROOT / f".{manifest.id}.new"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir()
        try:
            if planned["packages"]:
                with tempfile.TemporaryDirectory() as folder:
                    wanted = Path(folder) / "requirements.txt"
                    wanted.write_text("".join(
                        f"{p['name']}=={p['version']} --hash=sha256:{p['sha256']}\n" for p in planned["packages"]
                    ), encoding="utf-8")
                    await _pip("--require-hashes", "--no-deps", "--target", str(staging),
                               "--requirement", str(wanted), timeout=INSTALL_SECONDS)
            sources._make_readable(staging)
            _replace(PACKAGES_ROOT / manifest.id, staging)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

        approved = load_approved()
        approved[manifest.id] = {
            "requirements": planned["requirements"],
            "packages": [{"name": p["name"], "version": p["version"]} for p in planned["packages"]],
            "python": "{}.{}".format(*sys.version_info),
        }
        _save_approved(approved)
        # The others were worked out without knowing about these versions.
        _plans.clear()
    log.info("Installed %d package(s) for %r.", len(planned["packages"]), manifest.id)
    return {"packages": approved[manifest.id]["packages"]}


def _replace(target: Path, staging: Path) -> None:
    old = target.with_name(f".{target.name}.old")
    shutil.rmtree(old, ignore_errors=True)
    if target.exists():
        target.rename(old)
    staging.rename(target)
    shutil.rmtree(old, ignore_errors=True)


async def remove(plugin_id: str) -> None:
    """Forget what was approved for a plugin that is gone."""
    async with _lock:
        _plans.pop(plugin_id, None)
        approved = load_approved()
        if approved.pop(plugin_id, None) is not None:
            _save_approved(approved)
            shutil.rmtree(PACKAGES_ROOT / plugin_id, ignore_errors=True)
