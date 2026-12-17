"""Exercise workspace ownership and scoped exports with the pinned resolver."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

from python.runfiles import runfiles
from runtime_lock_test import wheel


class WorkspaceLockTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = self.root / "uv.lock"
        self.index = self.root / "index"
        self.index.mkdir()
        wheel(
            self.index,
            "fixture-client",
            "1.0",
            ["fixture-core", "fixture-metrics; extra == 'metrics'"],
            extras=["metrics"],
        )
        wheel(self.index, "fixture-core", "1.0")
        wheel(self.index, "fixture-metrics", "1.0")
        wheel(self.index, "fixture-tool", "1.0")
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "fixture-workspace"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
            '[tool.uv]\npackage = false\nno-index = true\nfind-links = ["index"]\n'
            '[tool.uv.workspace]\nmembers = ["plain", "monitored"]\n'
        )
        for member, requirement in [("plain", "fixture-client>=1"), ("monitored", "fixture-client[metrics]>=1")]:
            directory = self.root / member
            directory.mkdir()
            (directory / "pyproject.toml").write_text(
                f'[project]\nname = "{member}"\nversion = "0.1.0"\ndependencies = ["{requirement}"]\n'
                '[project.optional-dependencies]\ntelemetry = ["fixture-metrics"]\n'
                '[dependency-groups]\ndev = ["fixture-tool"]\n[tool.uv]\npackage = false\n'
            )

    def run_tool(self, *command, project=None):
        return subprocess.run(
            command,
            env={
                **os.environ,
                "BUILD_WORKSPACE_DIRECTORY": str(project or self.root),
                "UV_CACHE_DIR": str(self.root / "uv-cache"),
                "UV_OFFLINE": "true",
                "UV_PYTHON": sys.executable,
                "UV_PYTHON_DOWNLOADS": "never",
            },
            text=True,
            capture_output=True,
        )

    def invoke(self, command, *args, project=None, version_file=None):
        return self.run_tool(
            sys.executable, LAUNCHER, "--uv", UV, "--uv-version-file", version_file or VERSION,
            command, *args, project=project,
        )

    def success(self, command, *args):
        result = self.invoke(command, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_bootstrap_and_select_target_from_one_lock(self):
        self.assertFalse(self.lock.exists())
        self.success("update")
        before = self.lock.read_bytes()

        plain = self.success("export", "--package", "plain")
        monitored = self.success("export", "--package", "monitored")
        with_extra = self.success("export", "--package", "plain", "--extra", "telemetry")
        shared = self.success("export", "--package", "plain", "--package", "monitored")
        with_tools = self.success("export", "--package", "monitored", "--group", "dev", "--format", "constraints")
        for result in (plain, monitored):
            self.assertIn("fixture-client==1.0", result)
            self.assertIn("fixture-core==1.0", result)
            self.assertNotIn("fixture-tool", result)
        self.assertNotIn("fixture-metrics", plain)
        self.assertIn("fixture-metrics==1.0", monitored)
        self.assertIn("fixture-metrics==1.0", with_extra)
        self.assertIn("fixture-metrics==1.0", shared)
        self.assertIn("fixture-tool==1.0", with_tools)
        self.assertNotIn("--hash", with_tools)
        self.success("check")
        self.assertEqual(self.lock.read_bytes(), before)

    def test_targeted_upgrade_and_stale_check(self):
        native = self.run_tool(UV, "--project", self.root, "lock")
        self.assertEqual(native.returncode, 0, native.stderr)
        before = self.lock.read_bytes()
        wheel(self.index, "fixture-client", "2.0", ["fixture-core", "fixture-metrics; extra == 'metrics'"], extras=["metrics"])
        wheel(self.index, "fixture-core", "2.0")
        self.success("update", "--upgrade-package", "fixture-client==2.0")
        result = self.success("export", "--package", "plain")
        self.assertIn("fixture-client==2.0", result)
        self.assertIn("fixture-core==1.0", result)
        self.assertNotEqual(self.lock.read_bytes(), before)

        manifest = self.root / "plain" / "pyproject.toml"
        manifest.write_text(manifest.read_text().replace("fixture-client>=1", "fixture-client<2"))
        stale = self.lock.read_bytes()
        self.assertNotEqual(self.invoke("check").returncode, 0)
        self.assertEqual(self.lock.read_bytes(), stale)

    def test_existing_lock_without_root_manifest(self):
        manifest = self.root / "pyproject.toml"
        manifest.write_text('[tool.uv.workspace]\nmembers = ["plain", "monitored"]\n')
        (self.root / "uv.toml").write_text('no-index = true\nfind-links = ["index"]\n')
        self.success("update")
        before = self.lock.read_bytes()
        manifest.unlink()

        self.success("check")
        self.assertIn("fixture-core==1.0", self.success("export", "--package", "plain"))
        self.assertEqual(self.lock.read_bytes(), before)
        wheel(self.index, "fixture-core", "2.0")
        self.success("update", "--upgrade-package", "fixture-core==2.0")
        self.assertIn("fixture-core==2.0", self.success("export", "--package", "plain"))

        member = self.root / "plain" / "pyproject.toml"
        member.write_text(member.read_text().replace("fixture-client>=1", "fixture-client<1"))
        before = self.lock.read_bytes()
        self.assertNotEqual(self.invoke("check").returncode, 0)
        self.assertEqual(self.lock.read_bytes(), before)
        self.assertFalse(manifest.exists())

    def test_workspace_rejects_platform_version_forks_before_publishing(self):
        wheel(self.index, "fixture-core", "2.0")
        manifest = self.root / "plain" / "pyproject.toml"
        plain = manifest.read_text()
        fork = plain.replace(
            'dependencies = ["fixture-client>=1"]',
            'dependencies = [\n'
            '  "fixture-client>=1",\n'
            '  "fixture-core==1.0; sys_platform == \'linux\'",\n'
            '  "fixture-core==2.0; sys_platform == \'win32\'",\n'
            ']',
        )
        conflict = "multiple versions in workspace uv.lock: fixture-core (1.0, 2.0)"
        manifest.write_text(fork)
        rejected = self.invoke("update")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(conflict, rejected.stderr)
        self.assertFalse(self.lock.exists())

        manifest.write_text(plain)
        self.success("update")
        previous = self.lock.read_bytes()
        manifest.write_text(fork)
        rejected = self.invoke("update")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(conflict, rejected.stderr)
        self.assertEqual(self.lock.read_bytes(), previous)

        native = self.run_tool(UV, "--project", self.root, "lock")
        self.assertEqual(native.returncode, 0, native.stderr)
        forked = self.lock.read_bytes()
        for command, args in (("check", []), ("export", ["--package", "plain"])):
            rejected = self.invoke(command, *args)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(conflict, rejected.stderr)
        self.assertEqual(self.lock.read_bytes(), forked)

    def test_new_workspace_selects_a_version_shared_by_python_targets(self):
        wheel(self.index, "fixture-core", "2.0")
        manifest = self.root / "pyproject.toml"
        manifest.write_text(
            manifest.read_text().replace(
                'requires-python = ">=3.11"\n',
                'requires-python = ">=3.11"\n'
                'dependencies = [\n'
                '  "fixture-core==1.0; python_version < \'3.13\'",\n'
                '  "fixture-core; python_version >= \'3.13\'",\n'
                ']\n',
            )
        )
        self.success("update")
        self.success("check")
        packages = tomllib.loads(self.lock.read_text())["package"]
        versions = {item["version"] for item in packages if item["name"] == "fixture-core"}
        self.assertEqual(versions, {"1.0"})

    def test_workspace_allows_platform_artifacts_for_one_version(self):
        for platform in ("linux", "win32"):
            directory = self.root / platform
            directory.mkdir()
            wheel(directory, "fixture-core", "1.0")
        manifest = self.root / "pyproject.toml"
        manifest.write_text(
            manifest.read_text().replace(
                'requires-python = ">=3.11"\n',
                'requires-python = ">=3.11"\ndependencies = ["fixture-core"]\n',
            ) + '\n[tool.uv.sources]\nfixture-core = [\n'
            '  { path = "linux/fixture_core-1.0-py3-none-any.whl", marker = "sys_platform == \'linux\'" },\n'
            '  { path = "win32/fixture_core-1.0-py3-none-any.whl", marker = "sys_platform == \'win32\'" },\n'
            ']\n'
        )
        self.success("update")
        self.success("check")
        packages = tomllib.loads(self.lock.read_text())["package"]
        platform_sources = {
            (item["source"]["path"], item["version"])
            for item in packages
            if item["name"] == "fixture-core" and "path" in item["source"]
        }
        self.assertEqual(platform_sources, {
            ("linux/fixture_core-1.0-py3-none-any.whl", "1.0"),
            ("win32/fixture_core-1.0-py3-none-any.whl", "1.0"),
        })

    def test_reject_wrong_tool_or_workspace_without_writing(self):
        self.success("update")
        before = self.lock.read_bytes()
        bad_version = self.root / "bad-version"
        bad_version.write_text("0.0.0\n")
        mismatched = self.invoke("update", version_file=bad_version)
        self.assertNotEqual(mismatched.returncode, 0)
        self.assertIn("expected uv 0.0.0", mismatched.stderr)

        nested = self.invoke("update", project=self.root / "plain")
        self.assertNotEqual(nested.returncode, 0)
        self.assertIn("is part of uv workspace", nested.stderr)
        self.assertFalse((self.root / "plain" / "uv.lock").exists())
        self.assertEqual(self.lock.read_bytes(), before)


if __name__ == "__main__":
    resolver = runfiles.Create()
    LAUNCHER, UV, VERSION = (resolver.Rlocation(path) for path in sys.argv[1:4])
    unittest.main(argv=sys.argv[:1])
