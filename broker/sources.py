"""Plugin sources, trust, and installing from them.

The trust configuration lives in /config, which is writable here and mounted
read-only into the bot. That is the whole point: plugin code runs inside the
bot's process, so if it could edit this file it could mark its own source
trusted, and the flag would mean nothing. For the same reason installs are
done here rather than in the bot -- a plugin that could write to the plugins
directory could overwrite a trusted plugin's code.

Trust has teeth: the broker refuses to start sidecar containers for a plugin
that came from an untrusted source.
"""

import io
import json
import logging
import re
import shutil
import tarfile
import tempfile
import time
from pathlib import Path

import aiohttp

from dopplerbot.plugins.manifest import PluginManifestError, is_api_compatible, is_plugin_id, parse_manifest

log = logging.getLogger("broker.sources")

CONFIG_DIR = Path("/config")
SOURCES_FILE = CONFIG_DIR / "sources.json"
INSTALLED_FILE = CONFIG_DIR / "installed.json"
INSTALLED_ROOT = Path("/plugins")

# Refuse absurd downloads outright rather than filling the disk.
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024


class SourceError(Exception):
    """Raised for an unknown source, a bad catalog, or a failed install."""


# The id becomes a directory name under /plugins, so anything looser than the
# bot's manifest check -- "../config" -- would reach outside it.
def _check_id(plugin_id) -> str:
    if not is_plugin_id(plugin_id):
        raise SourceError(f"{plugin_id!r} is not a valid plugin id.")
    return plugin_id


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as e:
        log.error("Could not read %s: %s", path, e)
        return default


def load_sources() -> list[dict]:
    return _read_json(SOURCES_FILE, {"sources": []}).get("sources", [])


def save_sources(sources: list[dict]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SOURCES_FILE.write_text(json.dumps({"sources": sources}, indent=2) + "\n", encoding="utf-8")


def load_installed() -> dict:
    """{plugin_id: {"source": name, "version": str}} for plugins we installed."""
    return _read_json(INSTALLED_FILE, {})


def save_installed(installed: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    INSTALLED_FILE.write_text(json.dumps(installed, indent=2) + "\n", encoding="utf-8")


def find_source(name: str) -> dict:
    for source in load_sources():
        if source.get("name") == name:
            return source
    raise SourceError(f"No configured source named {name!r}.")


def is_trusted(plugin_id: str) -> bool:
    """Whether a plugin may be granted privileged capabilities.

    Only a plugin this broker installed from a source currently marked trusted
    qualifies. Anything else -- a directory placed by hand, or one left behind
    by a source that has since been removed -- is not trusted: the broker has
    no evidence of where it came from, and "no evidence" must not mean "yes".
    """
    entry = load_installed().get(plugin_id)
    if entry is None:
        return False

    try:
        return bool(find_source(entry["source"]).get("trusted"))
    except SourceError:
        # The source it came from has since been removed: treat as untrusted.
        return False


def source_of(plugin_id: str) -> str | None:
    entry = load_installed().get(plugin_id)
    return entry["source"] if entry else None


# ---------------------------------------------------------------------

def _catalog_url(source: dict) -> str:
    # The refs/heads/ form is required rather than cosmetic: a branch name
    # containing a slash ("feature/x") is otherwise ambiguous with the file
    # path that follows it.
    return (
        f"https://raw.githubusercontent.com/{source['repo']}/"
        f"refs/heads/{source['branch']}/index.json"
    )


def _archive_url(source: dict) -> str:
    return f"https://codeload.github.com/{source['repo']}/tar.gz/refs/heads/{source['branch']}"


# {url: (when, catalog)}. Every open dashboard looks for updates by itself, which
# should not mean a request to GitHub each time.
_catalogs: dict[str, tuple[float, dict]] = {}
CATALOG_MAX_AGE = 15 * 60


async def fetch_catalog(source: dict, cached: bool = False) -> dict:
    """Read a source's index.json -- the list of plugins it offers.

    With `cached`, an answer from the last few minutes will do.
    """
    url = _catalog_url(source)
    if cached and url in _catalogs:
        fetched_at, catalog = _catalogs[url]
        if time.monotonic() - fetched_at < CATALOG_MAX_AGE:
            return catalog

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as response:
                if response.status != 200:
                    raise SourceError(f"{url} returned HTTP {response.status}.")
                body = await response.text()
    except aiohttp.ClientError as e:
        raise SourceError(f"Could not reach {url}: {e}") from e

    try:
        catalog = json.loads(body)
    except json.JSONDecodeError as e:
        raise SourceError(f"{url} is not valid JSON: {e}") from e

    if not isinstance(catalog, dict) or not isinstance(catalog.get("plugins"), list):
        raise SourceError(f"{url} has no 'plugins' list.")
    _catalogs[url] = (time.monotonic(), catalog)
    return catalog


def _version_key(version: str) -> tuple[int, ...] | None:
    """Something to compare, for versions made of numbers; None for any other."""
    if not re.fullmatch(r"v?\d{1,9}(\.\d{1,9})*", version):
        return None
    parts = [int(part) for part in version.removeprefix("v").split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer(offered: str, installed: str) -> bool:
    """Versions are free-form, so where there is no order, different is newer."""
    a, b = _version_key(offered), _version_key(installed)
    if a is None or b is None:
        return bool(offered) and offered != installed
    return a > b


def _changes_since(changes, installed: str, offered: str) -> list[dict]:
    """What a source says changed after the installed version, newest first.

    `changes` comes from the source's index.json: {version: text or list of texts}.
    """
    if not isinstance(changes, dict):
        return []
    known = _version_key(installed) is not None and _version_key(offered) is not None
    out = []
    for version, texts in changes.items():
        if known:
            wanted = _version_key(version) is not None and is_newer(version, installed) \
                and not is_newer(version, offered)
        else:
            wanted = version == offered
        texts = [texts] if isinstance(texts, str) else texts
        if wanted and isinstance(texts, list):
            out.append({"version": version, "changes": [t for t in texts if isinstance(t, str)]})
    return sorted(out, key=lambda entry: _version_key(entry["version"]) or (), reverse=True)


def update_for(entry: dict, source_name: str, record: dict | None) -> dict | None:
    """The update a catalogue entry is for the installed plugin, if it is one.

    Only the source it was installed from counts: another one may offer something
    else under the same id.
    """
    if record is None or record.get("source") != source_name:
        return None
    installed, offered = str(record.get("version") or ""), str(entry.get("version") or "")
    if not is_newer(offered, installed):
        return None
    api_version = entry.get("api_version")
    return {
        "version": offered,
        "changes": _changes_since(entry.get("changes"), installed, offered),
        # Only known when the source says which plugin API it needs. If it does
        # not, install() finds out before it replaces anything.
        "needs_api": str(api_version) if api_version and not is_api_compatible(str(api_version)) else None,
    }


async def catalog(cached: bool = False) -> tuple[list[dict], dict[str, str]]:
    """Everything on offer across the configured sources, and what is an update.

    Second in the answer is why a source could not be read, by its name.
    """
    installed = load_installed()
    entries = []
    errors = {}

    for source in load_sources():
        try:
            offered = await fetch_catalog(source, cached)
        except SourceError as e:
            errors[source["name"]] = str(e)
            continue

        for plugin in offered["plugins"]:
            # The dashboard builds its buttons from the id, and a source is
            # someone else's file.
            plugin_id = plugin.get("id") if isinstance(plugin, dict) else None
            if not is_plugin_id(plugin_id):
                continue
            record = installed.get(plugin_id)
            entries.append({
                **plugin,
                "source": source["name"],
                "source_label": source.get("label", source["name"]),
                "trusted": bool(source.get("trusted")),
                "installed": record is not None,
                "installed_version": record["version"] if record else None,
                # Only meaningful when installed from a different source.
                "installed_from": record["source"] if record else None,
                "update": update_for(plugin, source["name"], record),
            })
    return entries, errors


def plugin_path(entry: dict) -> str:
    """Where a catalog entry's plugin lives inside its source's repository.

    Catalogs group plugins by author (``doppler/plugins/music``), so an entry
    names its own directory in ``path``. An entry without one is a directory
    named after its id at the repository root -- the layout every source used
    before grouping, and still a valid one.
    """
    raw = entry.get("path") or entry.get("id") or ""
    if not isinstance(raw, str) or not raw.strip("/"):
        raise SourceError(f"Catalog entry {entry.get('id')!r} has no usable path.")

    # The path comes from someone else's repository, so it may only point
    # down into that repository, never up and out of the archive.
    if raw.startswith("/") or "\\" in raw:
        raise SourceError(f"Catalog path {raw!r} must be a relative path.")
    # Split by hand: PurePosixPath would quietly drop "." and "//", and a
    # catalog that writes them is better told than second-guessed.
    parts = raw.strip("/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise SourceError(f"Catalog path {raw!r} must not contain '.', '..' or empty parts.")
    return "/".join(parts)


def find_entry(catalog: dict, plugin_id: str) -> dict:
    for entry in catalog.get("plugins", []):
        if isinstance(entry, dict) and entry.get("id") == plugin_id:
            return entry
    raise SourceError(f"The catalog does not offer a plugin {plugin_id!r}.")


def _safe_members(tar: tarfile.TarFile, wanted_prefix: str):
    """Yield only regular files under wanted_prefix.

    Archives are downloaded from the internet, so anything that could write
    outside the destination -- absolute paths, '..', links, devices -- is
    dropped rather than trusted.
    """
    for member in tar.getmembers():
        if not member.isfile():
            continue
        name = member.name
        if name.startswith("/") or ".." in Path(name).parts:
            log.warning("Skipping suspicious archive entry %r.", name)
            continue
        if not name.startswith(wanted_prefix):
            continue
        yield member


async def _download(url: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=180)) as response:
                if response.status != 200:
                    raise SourceError(f"{url} returned HTTP {response.status}.")
                # Read to EOF in chunks: a single read() returns only what is
                # already buffered, which truncates the archive.
                async for chunk in response.content.iter_chunked(64 * 1024):
                    total += len(chunk)
                    if total > MAX_ARCHIVE_BYTES:
                        raise SourceError("Archive is larger than the 64 MB limit.")
                    chunks.append(chunk)
    except aiohttp.ClientError as e:
        raise SourceError(f"Could not download {url}: {e}") from e

    return b"".join(chunks)


async def install(source_name: str, plugin_id: str) -> dict:
    """Download one plugin from a source and put it in the plugins directory."""
    _check_id(plugin_id)
    source = find_source(source_name)

    # Only what the catalog offers can be installed, and the catalog is what
    # says where in the repository it is.
    entry = find_entry(await fetch_catalog(source), plugin_id)
    path = plugin_path(entry)

    payload = await _download(_archive_url(source))

    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
        names = tar.getnames()
        if not names:
            raise SourceError("Archive is empty.")

        # GitHub wraps everything in a single top-level directory whose name
        # depends on the repo and branch, so take it from the archive itself.
        top = names[0].split("/")[0]
        prefix = f"{top}/{path}/"

        members = list(_safe_members(tar, prefix))
        if not members:
            raise SourceError(f"{source_name!r} has no plugin {plugin_id!r} at {path}/.")

        with tempfile.TemporaryDirectory() as staging:
            staging_path = Path(staging)
            for member in members:
                member.name = member.name[len(prefix):]
                tar.extract(member, staging_path)

            manifest_file = staging_path / "plugin.json"
            if not manifest_file.is_file():
                raise SourceError(f"{plugin_id!r} has no plugin.json.")
            manifest = _check_manifest(manifest_file, plugin_id, path)

            target = INSTALLED_ROOT / plugin_id
            INSTALLED_ROOT.mkdir(parents=True, exist_ok=True)
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(staging_path, target)
            _make_readable(target)

    installed = load_installed()
    installed[plugin_id] = {"source": source_name, "version": manifest.get("version", "")}
    save_installed(installed)

    log.info("Installed %r v%s from %r.", plugin_id, manifest.get("version", "?"), source_name)
    return {"id": plugin_id, "version": manifest.get("version", ""), "source": source_name}


def _check_manifest(file: Path, plugin_id: str, path: str) -> dict:
    """Refuse what the bot could not load, while the old version is still there."""
    try:
        manifest = json.loads(file.read_text(encoding="utf-8"))
        parsed = parse_manifest(manifest)
    except (PluginManifestError, OSError, ValueError) as e:
        raise SourceError(f"{plugin_id!r} was not installed: {e}") from e
    # The directory is installed under the id the catalog gave, and the loader
    # insists the two agree.
    if parsed.id != plugin_id:
        raise SourceError(f"{path}/plugin.json declares id {parsed.id!r}, not {plugin_id!r}.")
    return manifest


def _make_readable(path: Path) -> None:
    """Give the installed tree sane permissions.

    copytree carries over the mode of the staging directory, which tempfile
    creates as 0700. This container runs as root, so without this the files
    end up unreadable to the person who owns the project on the host.
    """
    path.chmod(0o755)
    for item in path.rglob("*"):
        item.chmod(0o755 if item.is_dir() else 0o644)


def uninstall(plugin_id: str) -> None:
    target = INSTALLED_ROOT / _check_id(plugin_id)
    if not target.is_dir():
        raise SourceError(f"{plugin_id!r} is not installed.")

    shutil.rmtree(target)

    installed = load_installed()
    installed.pop(plugin_id, None)
    save_installed(installed)
    log.info("Uninstalled %r.", plugin_id)
