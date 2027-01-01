"""Python packages for plugins: what is missing, approved, installed and used.

    python -m unittest discover tests
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_plugin_lifecycle import PluginTest  # noqa: E402

from broker import packages as broker_packages  # noqa: E402
from broker import sources  # noqa: E402
from dopplerbot.plugins import packages  # noqa: E402
from dopplerbot.plugins.manifest import PluginManifest  # noqa: E402

USES_IT = """
    import doppler_test_package
    from dopplerbot.plugins.api import Plugin

    class Uses(Plugin):
        async def setup(self):
            self.bot.found = doppler_test_package.VERSION
"""


class PackagesTest(PluginTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.folder = self.root / "packages"
        self.version = "1.0"
        self.pip_calls = []
        for target, name, value in (
            (packages, "PACKAGES_ROOT", self.folder),
            (packages, "APPROVED_RECORD", self.root / "config" / "packages.json"),
            (packages, "_active", {}),
            (broker_packages, "PACKAGES_ROOT", self.folder),
            (broker_packages, "_plans", {}),
            (broker_packages, "_pip", self.pip),
            (sources, "CONFIG_DIR", self.root / "config"),
            (sys, "path", list(sys.path)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        (self.root / "config").mkdir()
        self.addCleanup(sys.modules.pop, "doppler_test_package", None)

    async def pip(self, *arguments, timeout):
        """Offers doppler_test_package in self.version, and installs it."""
        self.pip_calls.append(arguments)
        value = lambda option: Path(arguments[arguments.index(option) + 1])  # noqa: E731
        if "--dry-run" in arguments:
            self.constraints = value("--constraint").read_text()
            value("--report").write_text(json.dumps({"install": [
                {"metadata": {"name": name, "version": version}, "requested": name != "discord.py",
                 "download_info": {"archive_info": {"hashes": {"sha256": "ab" * 32}}}}
                for name, version in (("discord.py", "2.3"), ("doppler_test_package", self.version))
            ]}))
        else:
            self.installed = value("--requirement").read_text()
            (value("--target") / "doppler_test_package.py").write_text(f"VERSION = {self.version!r}")

    def manifest(self, *requirements, api_version="2.6", plugin_id="uses"):
        return PluginManifest(plugin_id, "Uses", "1", api_version, requirements=list(requirements))

    async def approve(self, manifest):
        plan = await broker_packages.plan(manifest, {"discord.py": "2.3"})
        return await broker_packages.approve(manifest, plan["fingerprint"])

    async def test_nothing_runs_before_it_is_approved(self):
        self.install("uses", USES_IT, requirements=["doppler-test-package>=1"], api_version="2.6")
        self.registry.discover()
        with self.assertLogs("plugins", "WARNING"):
            self.assertFalse(await self.registry.set_enabled("uses", True))
        self.assertIn("doppler-test-package>=1", self.registry.errors["uses"])
        self.assertEqual((await self.registry.describe())[0]["packages_needed"], ["doppler-test-package>=1"])

        await self.approve(self.registry.manifests["uses"])
        self.assertFalse(await self.registry.packages_changed("uses"))
        self.assertIn("uses", self.registry.loaded)
        self.assertEqual(self.bot.found, "1.0")
        self.assertEqual((await self.registry.describe())[0]["packages_needed"], [])

        # Another version than the one in memory takes a restart.
        self.version = "1.1"
        await self.approve(self.registry.manifests["uses"])
        self.assertTrue(await self.registry.packages_changed("uses"))

    async def test_approving_does_not_turn_a_plugin_on(self):
        self.install("uses", USES_IT, requirements=["doppler-test-package"], api_version="2.6")
        self.registry.discover()
        await self.registry.set_enabled("uses", False)
        await self.approve(self.registry.manifests["uses"])
        await self.registry.packages_changed("uses")
        self.assertNotIn("uses", self.registry.loaded)

    async def test_older_plugins_start_without_their_packages(self):
        self.install("old", "from dopplerbot.plugins.api import Plugin\nclass Old(Plugin): pass",
                     requirements=["doppler-test-package"], api_version="2.5")
        self.registry.discover()
        self.assertTrue(await self.registry.load("old"))
        self.assertEqual((await self.registry.describe())[0]["packages_needed"], ["doppler-test-package"])

    async def test_what_is_needed(self):
        await self.approve(self.manifest("doppler-test-package[fast]"))
        for requirement, missing in (
            ("discord.py>=2", False), ("Discord-Py", False), ("discord.py<1", True), ("discord.py[voice]", True),
            ("doppler-test-package==1.0", False), ("doppler-test-package>1", True),
            ("doppler-test-package[fast]", False), ("doppler-test-package[slow]", True),
            ("nothing-like-it", True), ("nothing-like-it; python_version < '3'", False),
            ("discord.py @ https://example.com/x.whl", True), ("not a requirement", True),
        ):
            self.assertEqual(bool(packages.needed(self.manifest(requirement))), missing, requirement)
        self.assertTrue(packages.needed(self.manifest("doppler-test-package", plugin_id="other")))
        with mock.patch.object(sys, "version_info", (3, 99)):
            self.assertTrue(packages.needed(self.manifest("doppler-test-package")))

    async def test_only_what_was_shown_is_installed(self):
        manifest = self.manifest("doppler-test-package")
        plan = await broker_packages.plan(manifest, {"discord.py": "2.3"})
        self.assertEqual([p["name"] for p in plan["packages"]], ["doppler_test_package"])  # the bot has the other one
        self.assertIn("discord-py==2.3", self.constraints)
        for wrong in ("", "0" * 64, None):
            with self.assertRaises(broker_packages.PackageError):
                await broker_packages.approve(manifest, wrong)
        with self.assertRaises(broker_packages.PackageError):
            await broker_packages.approve(self.manifest("doppler-test-package", "other"), plan["fingerprint"])
        self.assertFalse(self.folder.exists())

        await broker_packages.approve(manifest, plan["fingerprint"])
        self.assertEqual(self.installed, f"doppler_test_package==1.0 --hash=sha256:{'ab' * 32}\n")
        self.assertIn("--no-deps", self.pip_calls[-1])

    async def test_only_packages_by_name(self):
        for bad in ("--index-url=https://example.com", "-r /etc/passwd", "./local", "git+https://example.com/x",
                    "x @ https://example.com/x.whl", "x\n--pre", ""):
            with self.assertRaises(broker_packages.PackageError, msg=bad):
                await broker_packages.plan(self.manifest(bad), {})
        self.assertEqual(self.pip_calls, [])

    async def test_plugins_agree_on_versions_and_leave_nothing_behind(self):
        await self.approve(self.manifest("doppler-test-package"))
        await broker_packages.plan(self.manifest("doppler-test-package", plugin_id="other"), {})
        self.assertIn("doppler-test-package==1.0", self.constraints)
        # Its own earlier version must not hold a plugin back.
        await broker_packages.plan(self.manifest("doppler-test-package"), {})
        self.assertNotIn("doppler-test-package", self.constraints)

        await broker_packages.remove("uses")
        self.assertEqual((broker_packages.load_approved(), list(self.folder.iterdir())), ({}, []))

    async def test_a_failed_install_keeps_the_old_packages(self):
        manifest = self.manifest("doppler-test-package")
        await self.approve(manifest)
        plan = await broker_packages.plan(manifest, {})
        failure = mock.AsyncMock(side_effect=broker_packages.PackageError("no"))
        with mock.patch.object(broker_packages, "_pip", failure), self.assertRaises(broker_packages.PackageError):
            await broker_packages.approve(manifest, plan["fingerprint"])
        self.assertEqual([p.name for p in self.folder.iterdir()], ["uses"])
        self.assertTrue((self.folder / "uses" / "doppler_test_package.py").exists())
        self.assertEqual(packages.needed(manifest), [])


if __name__ == "__main__":
    unittest.main()
