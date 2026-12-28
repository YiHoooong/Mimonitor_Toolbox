import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "generate_update_manifest.py"

_spec = importlib.util.spec_from_file_location("generate_update_manifest", SCRIPT_PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout


def _commit_file(repo: Path, rel_path: str, content: str, message: str) -> None:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", message)


class TestGenerateUpdateManifest(unittest.TestCase):
    def test_path_classification(self):
        self.assertTrue(_mod.is_windows_path("mimonitor_toolbox/core.py"))
        self.assertTrue(_mod.is_windows_path("monitor_controller.py"))
        self.assertTrue(_mod.is_windows_path("requirements-build.txt"))
        self.assertTrue(_mod.is_windows_path("installer/MonitorToolbox.iss"))
        self.assertTrue(_mod.is_windows_path("assets/runtime/MtkDirectTool.jar"))
        self.assertFalse(_mod.is_windows_path("macos/Sources/App.swift"))
        self.assertFalse(_mod.is_windows_path("README.md"))
        self.assertFalse(_mod.is_windows_path("tests/test_core.py"))

        self.assertTrue(_mod.is_macos_path("macos/Sources/App.swift"))
        self.assertTrue(_mod.is_macos_path("assets/runtime/MtkDirectTool.jar"))
        self.assertFalse(_mod.is_macos_path("mimonitor_toolbox/core.py"))
        self.assertFalse(_mod.is_macos_path("README.md"))

    def test_parse_semver_tag(self):
        self.assertEqual(_mod.parse_semver_tag("v3.2.3"), (3, 2, 3))
        self.assertEqual(_mod.parse_semver_tag("v0.10.2"), (0, 10, 2))
        self.assertIsNone(_mod.parse_semver_tag("3.2.3"))
        self.assertIsNone(_mod.parse_semver_tag("v3.2.3-beta.1"))
        self.assertIsNone(_mod.parse_semver_tag("nightly"))

    def test_single_platform_releases_and_force_retag_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test User")

            # v3.2.1: both platforms initialized
            _commit_file(repo, "mimonitor_toolbox/core.py", "v=1\n", "win feat 3.2.1")
            _commit_file(repo, "macos/Sources/App.swift", "// v1\n", "mac feat 3.2.1")
            _git(repo, "tag", "v3.2.1")

            # v3.2.2: macOS only
            _commit_file(repo, "macos/Sources/App.swift", "// v2\n", "mac fix 3.2.2")
            _git(repo, "tag", "v3.2.2")

            # v3.2.3: macOS only + README change
            _commit_file(repo, "macos/Sources/App.swift", "// v3\n", "mac fix 3.2.3")
            _commit_file(repo, "README.md", "docs\n", "update readme")
            _git(repo, "tag", "v3.2.3")

            manifest = _mod.generate_manifest(repo, "v3.2.3")
            self.assertEqual(manifest["latest_tag"], "v3.2.3")
            self.assertEqual(manifest["windows"]["version"], "3.2.1")
            self.assertEqual(manifest["windows"]["tag"], "v3.2.1")
            self.assertEqual(manifest["windows"]["url"], "https://github.com/YiHoooong/Mimonitor_Toolbox/releases")
            self.assertEqual(manifest["macos"]["version"], "3.2.3")
            self.assertEqual(manifest["macos"]["tag"], "v3.2.3")
            self.assertEqual(manifest["macos"]["url"], "https://github.com/YiHoooong/Mimonitor_Toolbox/releases")
            self.assertIn("mac fix 3.2.3", manifest["macos"]["notes"])

            # Deterministic byte-identical output
            raw1 = _mod.serialize_manifest(manifest)
            raw2 = _mod.serialize_manifest(_mod.generate_manifest(repo, "v3.2.3"))
            self.assertEqual(raw1, raw2)

            # Force-moving v3.2.3 onto a commit that also changes Windows must update deterministically
            _commit_file(repo, "mimonitor_toolbox/core.py", "v=2\n", "win hotfix 3.2.3")
            _git(repo, "tag", "-f", "v3.2.3")

            moved = _mod.generate_manifest(repo, "v3.2.3")
            self.assertEqual(moved["windows"]["version"], "3.2.3")
            self.assertEqual(moved["macos"]["version"], "3.2.3")
            self.assertIn("win hotfix 3.2.3", moved["windows"]["notes"])
            self.assertIn("mac fix 3.2.3", moved["macos"]["notes"])

    def test_shared_asset_updates_both_platforms(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test User")

            _commit_file(repo, "mimonitor_toolbox/core.py", "v=1\n", "init win")
            _git(repo, "tag", "v1.0.0")

            _commit_file(repo, "assets/runtime/MtkDirectTool.jar", "jar-v2\n", "update jar")
            _git(repo, "tag", "v1.0.1")

            manifest = _mod.generate_manifest(repo, "v1.0.1")
            self.assertEqual(manifest["windows"]["version"], "1.0.1")
            self.assertEqual(manifest["macos"]["version"], "1.0.1")
            self.assertIn("update jar", manifest["windows"]["notes"])
            self.assertIn("update jar", manifest["macos"]["notes"])


if __name__ == "__main__":
    unittest.main()
