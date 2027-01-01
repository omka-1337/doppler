"""Plugin updates: what counts as one, what is shown, and that a bad one is refused.

    python -m unittest discover tests
"""

import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from broker import sources  # noqa: E402
from dopplerbot import bot as dopplerbot  # noqa: E402
from dopplerbot.plugins.manifest import CURRENT_API_VERSION, parse_manifest  # noqa: E402

SOURCE = {"name": "mine", "repo": "me/plugins", "branch": "main", "trusted": True}
TOO_NEW = "2.999"


def manifest(**fields) -> dict:
    return {"id": "tickets", "name": "Tickets", "version": "1.0", "api_version": CURRENT_API_VERSION, **fields}


class FakeGitHub:
    """Stands in for aiohttp.ClientSession, and counts what is asked."""

    body = b""
    index = None  # for index.json, if not body
    asked = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def get(self, url, **_):
        type(self).asked += 1
        text = json.dumps(self.index) if self.index else self.body.decode("latin-1")
        response = mock.MagicMock(status=200, text=mock.AsyncMock(return_value=text))

        async def chunks(_size):
            yield self.body

        response.content.iter_chunked = chunks
        context = mock.MagicMock()
        context.__aenter__ = mock.AsyncMock(return_value=response)
        context.__aexit__ = mock.AsyncMock(return_value=False)
        return context


class VersionTest(unittest.TestCase):
    def test_newer(self):
        for offered, installed, newer in [
            ("1.10", "1.9", True), ("1.9", "1.10", False), ("1.0", "1", False), ("v2", "1.9.9", True),
            ("1.0", "1.0", False), ("2026-01-b", "2026-01-a", True), ("", "1.0", False), ("1.0", "", True),
        ]:
            self.assertEqual(sources.is_newer(offered, installed), newer, (offered, installed))

    def test_only_from_the_source_it_came_from(self):
        entry = {"version": "2.0"}
        self.assertIsNone(sources.update_for(entry, "mine", None))
        self.assertIsNone(sources.update_for(entry, "mine", {"source": "other", "version": "1.0"}))
        self.assertIsNone(sources.update_for(entry, "mine", {"source": "mine", "version": "2.0"}))
        self.assertEqual(sources.update_for(entry, "mine", {"source": "mine", "version": "1.0"}),
                         {"version": "2.0", "changes": [], "needs_api": None})

    def test_changes_since_the_installed_version(self):
        changes = {"1.0": "old", "1.9": ["a", 5], "1.10": "b", "3.0": "not out", "odd": "x", "1.5": None}
        update = sources.update_for({"version": "2.0", "changes": changes}, "mine", {"source": "mine", "version": "1.0"})
        self.assertEqual(update["changes"], [{"version": "1.10", "changes": ["b"]}, {"version": "1.9", "changes": ["a"]}])
        self.assertEqual(sources.update_for({"version": "1.1", "changes": "text"}, "mine",
                                            {"source": "mine", "version": "1.0"})["changes"], [])

    def test_an_update_for_a_newer_bot(self):
        record = {"source": "mine", "version": "1.0"}
        for api, needs in ((TOO_NEW, TOO_NEW), (CURRENT_API_VERSION, None)):
            self.assertEqual(sources.update_for({"version": "2", "api_version": api}, "mine", record)["needs_api"], needs)


class SourceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        FakeGitHub.asked = 0
        FakeGitHub.index = None
        for patch in (
            mock.patch.object(sources, "CONFIG_DIR", root),
            mock.patch.object(sources, "SOURCES_FILE", root / "sources.json"),
            mock.patch.object(sources, "INSTALLED_FILE", root / "installed.json"),
            mock.patch.object(sources, "INSTALLED_ROOT", root / "plugins"),
            mock.patch.object(sources, "_catalogs", {}),
            mock.patch.object(sources.aiohttp, "ClientSession", FakeGitHub),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        sources.save_sources([SOURCE])

    def offer(self, plugin: dict, folder: str = "tickets", entry: dict | None = None):
        FakeGitHub.index = {"plugins": ["nonsense", entry or {"id": "tickets"}]}
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as tar:
            data = json.dumps(plugin).encode()
            info = tarfile.TarInfo(f"plugins-main/{folder}/plugin.json")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        FakeGitHub.body = raw.getvalue()

    async def test_a_bad_update_leaves_the_installed_version(self):
        self.offer(manifest())
        await sources.install("mine", "tickets")
        for bad in (manifest(version="2.0", api_version=TOO_NEW), {"id": "tickets"}, manifest(id="other"), []):
            self.offer(bad)
            with self.assertRaises(sources.SourceError):
                await sources.install("mine", "tickets")
            on_disk = json.loads((sources.INSTALLED_ROOT / "tickets" / "plugin.json").read_text())
            self.assertEqual(on_disk["version"], "1.0")
            self.assertEqual(sources.load_installed()["tickets"]["version"], "1.0")

        self.offer(manifest(version="2.0"))
        self.assertEqual((await sources.install("mine", "tickets"))["version"], "2.0")

    async def test_a_plugin_in_a_folder(self):
        self.offer(manifest(), "mine/plugins/tickets", {"id": "tickets", "path": "mine/plugins/tickets"})
        await sources.install("mine", "tickets")
        self.assertTrue((sources.INSTALLED_ROOT / "tickets" / "plugin.json").is_file())

        for bad in ("../tickets", "/tickets", "mine//tickets", "mine/./tickets", 5):
            self.offer(manifest(version="2.0"), "tickets", {"id": "tickets", "path": bad})
            with self.assertRaises(sources.SourceError):
                await sources.install("mine", "tickets")
        self.assertEqual(sources.load_installed()["tickets"]["version"], "1.0")

    async def test_the_catalogue(self):
        sources.save_installed({"tickets": {"source": "mine", "version": "1.0"}})
        FakeGitHub.body = json.dumps({"plugins": [
            manifest(version="1.1", changes={"1.1": "New"}), {"id": "');alert(1);('"}, "nonsense",
        ]}).encode()

        (entry,), errors = await sources.catalog(cached=True)
        self.assertEqual(errors, {})
        self.assertEqual(entry["update"]["changes"], [{"version": "1.1", "changes": ["New"]}])

        # Installing it ends the notice, also while the catalogue is remembered.
        sources.save_installed({"tickets": {"source": "mine", "version": "1.1"}})
        self.assertIsNone((await sources.catalog(cached=True))[0][0]["update"])
        self.assertEqual(FakeGitHub.asked, 1)
        await sources.catalog()
        self.assertEqual(FakeGitHub.asked, 2)


class PageTest(unittest.TestCase):
    def test_the_revision_follows_the_page_and_the_version(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "tickets"
            folder.mkdir()
            page = folder / "page.html"
            page.write_text("one")

            def revision(version="1.0"):
                plugin = parse_manifest(manifest(version=version, page={"title": "T", "entry": "page.html"}), folder)
                return dopplerbot._page_revision(plugin, dopplerbot._page_file(plugin, plugin.page))

            first = revision()
            self.assertEqual(revision(), first)
            self.assertNotEqual(revision("1.1"), first)
            page.write_text("two")
            self.assertNotEqual(revision(), first)


if __name__ == "__main__":
    unittest.main()
