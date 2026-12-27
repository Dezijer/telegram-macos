import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("test_linux_parsers_tool", str(TOOLS / "test-linux-parsers"))
spec = importlib.util.spec_from_loader(loader.name, loader)
tool = importlib.util.module_from_spec(spec)
loader.exec_module(tool)

MAC = {"platformNames": ["macos"]}
WINDOWS = {"platformNames": ["windows"]}


def target(name, *dependencies, kind="regular"):
    return {"name": name, "type": kind, "dependencies": list(dependencies)}


class ClosureTests(unittest.TestCase):
    def test_follows_dependencies_of_the_platform_only(self):
        manifest = {"name": "Demo", "targets": [
            target("CoreTests", {"byName": ["Core", None]}, {"target": ["Server", MAC]}, kind="test"),
            target("Core", {"product": ["Payload", "Loom", None, None]}, {"product": ["Transport", "Loom", None, MAC]}, {"byName": ["Native", None]}, {"target": ["Pipe", WINDOWS]}),
            target("Native"), target("Pipe"), target("Server", {"product": ["Mac", "MacPackage", None, None]}),
        ]}
        self.assertEqual(tool.closure(manifest, "CoreTests", "linux"), (["Core", "CoreTests", "Native"], ["Payload"], ["Loom"]))
        self.assertEqual(tool.closure(manifest, "CoreTests", "windows"), (["Core", "CoreTests", "Native", "Pipe"], ["Payload"], ["Loom"]))
        for suite in ["Core", "Missing"]:
            with self.assertRaises(SystemExit):
                tool.closure(manifest, suite, "linux")

    def test_follows_build_tool_plugins(self):
        core = target("Core")
        core["pluginUsages"] = [{"plugin": ["Plugin", None]}]
        manifest = {"name": "Demo", "targets": [
            target("CoreTests", {"byName": ["Core", None]}, kind="test"), core,
            target("Plugin", {"byName": ["Tool", None]}, kind="plugin"), target("Tool"),
        ]}
        self.assertEqual(tool.closure(manifest, "CoreTests", "linux"), (["Core", "CoreTests", "Plugin", "Tool"], [], []))

    def test_webp_manifest_keeps_only_c_sources_except_utils(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path in ["src/dec/vp8.c", "src/utils/utils.c", "src/utils/other.c", "src/demux/demux.c",
                         "src/demux/Makefile.in", "sharpyuv/color.c", "sharpyuv/libsharpyuv.rc"]:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).touch()
            text = tool.webp_manifest(root)
            self.assertIn('library("webp", ["src/dec/vp8.c", "src/utils/other.c"])', text)
            self.assertIn('library("webpdemux", ["src/demux/demux.c"])', text)
            self.assertIn('library("sharpyuv", ["sharpyuv/color.c"])', text)

    def test_windows_webp_libraries_accept_both_archive_names(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "libwebp.a").write_bytes(b"webp")
            (root / "libsharpyuv.a").write_bytes(b"sharp")
            (root / "webpdemux.lib").write_bytes(b"demux")
            tool.windows_webp_libraries(root)
            self.assertEqual((root / "webp.lib").read_bytes(), b"webp")
            self.assertEqual((root / "sharpyuv.lib").read_bytes(), b"sharp")
            self.assertEqual((root / "webpdemux.lib").read_bytes(), b"demux")

    def test_manifest_keeps_the_original_text(self):
        text = tool.portable_manifest("let package = 1\n", ["A"], [], ["Loom"])
        self.assertTrue(text.startswith("let package = 1\n"))
        self.assertIn('let portableTargets: Set<String> = ["A"]', text)

    def test_manifest_preserves_unicode_names_in_swift_strings(self):
        text = tool.portable_manifest("", ["Prüfung"], ["画像"], ["Данные"])
        self.assertIn('let portableTargets: Set<String> = ["Prüfung"]', text)
        self.assertIn('let portableProducts: Set<String> = ["画像"]', text)
        self.assertIn('let portablePackages: Set<String> = ["Данные"]', text)

    def test_dependency_keeps_only_the_wanted_products_and_their_targets(self):
        manifest = {"name": "Demo", "products": [{"name": "Client", "targets": ["Client"]}, {"name": "Server", "targets": ["Server"]}], "targets": [
            target("Client", {"byName": ["Contract", None]}), target("Contract", {"product": ["Loom", "Loom", None, None]}),
            target("Server", {"product": ["Mac", "MacPackage", None, None]}), target("ClientTests", {"byName": ["Client", None]}, kind="test"),
        ]}
        text = tool.portable_dependency("let package = 1", manifest, ["Client", "Unrelated"], "linux")
        self.assertIn('Set<String>(["Client"]).contains', text)
        self.assertIn('let portableTargets: Set<String> = ["Client", "Contract"]', text)
        self.assertIn('let portablePackages: Set<String> = ["Loom"]', text)
        self.assertTrue(text.endswith("package.products = offeredProducts\n"))

    @unittest.skipUnless(shutil.which("swift"), "needs swift")
    def test_manifest_keeps_the_programs_of_its_targets(self):
        source = """// swift-tools-version:5.6
import PackageDescription
let package = Package(name: "Demo", products: [
    .library(name: "Client", targets: ["Client"]),
    .executable(name: "Service", targets: ["ServiceRunner"]),
    .executable(name: "Other", targets: ["OtherRunner"]),
    .executable(name: "Both", targets: ["ServiceRunner", "OtherRunner"]),
], targets: [.target(name: "Client"), .executableTarget(name: "ServiceRunner"), .executableTarget(name: "OtherRunner")])
"""
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "Package.swift").write_text(tool.portable_manifest(source, ["Client", "ServiceRunner"], [], []), encoding="utf-8")
            manifest = json.loads(subprocess.check_output(["swift", "package", "--package-path", folder, "dump-package"]))
        self.assertEqual([(product["name"], product["targets"]) for product in manifest["products"]], [("Service", ["ServiceRunner"])])
        self.assertEqual({target["name"] for target in manifest["targets"]}, {"Client", "ServiceRunner"})

    def test_manifest_can_read_dependency_kinds(self):
        for version, expected in [("5.5", "5.6"), ("5.6", "5.6"), ("5.9", "5.9"), ("5.10", "5.10")]:
            text = tool.portable_manifest(f"// swift-tools-version:{version}\n", [], [], [])
            self.assertTrue(text.startswith(f"// swift-tools-version:{expected}\n"), version)


class ReportTests(unittest.TestCase):
    def test_counts_only_executed_tests(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder, "report.xml")
            self.assertEqual(tool.executed(report), 0)
            report.write_text("<testsuites><testsuite/></testsuites>")
            self.assertEqual(tool.executed(report), 0)
            report.write_text('<testsuites><testsuite><testcase name="a"/><testcase name="b"><skipped/></testcase></testsuite></testsuites>')
            self.assertEqual(tool.executed(report), 1)

    def test_counts_swift_testing_with_or_without_xctest(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder, "WidgetEngineCoreTests.xml")
            swift = Path(folder, "WidgetEngineCoreTests-swift-testing.xml")
            swift.write_text('<testsuite><testcase name="first()"/><testcase name="second()"><skipped/></testcase></testsuite>')
            self.assertEqual(tool.executed(report), 1)
            report.write_text('<testsuite><testcase name="testThird"/></testsuite>')
            self.assertEqual(tool.executed(report), 2)


class SuiteTests(unittest.TestCase):
    def test_run_only_removes_its_own_package_copies(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            package = root / "packages/Demo"
            package.mkdir(parents=True)
            (package / "Package.swift").write_text('.package(path: "../LoomTelegramAPI")')
            api = root / "packages/LoomTelegramAPI"
            api.mkdir()
            (api / "Package.swift").write_text("let package = 2")
            sibling = package.with_name(f"Demo.{tool.PLATFORM}")
            other = api.with_name(f"LoomTelegramAPI.{tool.PLATFORM}")
            other.mkdir()
            marker = other / "keep"
            marker.write_text("original")
            entry = {"package": "Demo", "suite": "DemoTests"}
            manifest = b'{"targets":[{"name":"DemoTests","type":"test","dependencies":[]}]}'
            with mock.patch.multiple(tool, ROOT=root, APP_DATA=api), mock.patch.object(tool.subprocess, "run") as run:
                run.return_value.stdout = manifest
                run.return_value.returncode = 1
                self.assertEqual(tool.run(entry, root, [])[2], "failed")
                self.assertEqual(marker.read_text(), "original")
                self.assertFalse(sibling.exists())
                with self.assertRaisesRegex(SystemExit, "already exists"):
                    tool.run(dict(entry, app_data=True), root, [])
                self.assertFalse(sibling.exists())
                self.assertEqual(marker.read_text(), "original")
                sibling.mkdir()
                with self.assertRaisesRegex(SystemExit, "already exists"):
                    tool.run(entry, root, [])
                self.assertTrue(sibling.exists())
                sibling.rmdir()
                marker.unlink()
                other.rmdir()
                run.side_effect = [run.return_value, RuntimeError("generation failed")]
                with self.assertRaisesRegex(RuntimeError, "generation failed"):
                    tool.run(dict(entry, app_data=True), root, [])
                self.assertFalse(sibling.exists())
                self.assertFalse(other.exists())

    def test_listed_suites_and_submodules_exist(self):
        modules = (tool.ROOT / ".gitmodules").read_text()
        for entry in tool.SUITES:
            self.assertIn(f'"{entry["suite"]}"', (tool.ROOT / "packages" / entry["package"] / "Package.swift").read_text())
            for path in entry["submodules"]:
                self.assertIn(f"path = {path}\n", modules)



    def test_suite_names_are_unique(self):
        self.assertEqual(len({entry["suite"] for entry in tool.SUITES}), len(tool.SUITES))

    def test_existing_copy_does_not_touch_reports_or_start_builds(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / "packages/Demo"
            package.mkdir(parents=True)
            (package / "Package.swift").touch()
            sibling = package.with_name(f"Demo.{tool.PLATFORM}")
            sibling.mkdir()
            marker = sibling / "keep"
            marker.write_bytes(b"original")
            report = root / "DemoTests.xml"
            for path in tool.reports(report):
                path.write_bytes(b"active report")
            entry = {"package": "Demo", "suite": "DemoTests", "webp": True, "loom_media": True, "tlottie": True}
            with mock.patch.object(tool, "ROOT", root), mock.patch.object(tool.subprocess, "run", side_effect=AssertionError("started a build")):
                with self.assertRaises(SystemExit) as stopped:
                    tool.run(entry, root, [])
            self.assertIn(str(sibling), str(stopped.exception))
            self.assertIn("move it aside", str(stopped.exception))
            self.assertEqual(marker.read_bytes(), b"original")
            for path in tool.reports(report):
                self.assertEqual(path.read_bytes(), b"active report")

    def test_the_copy_is_reserved_until_the_report_has_been_read(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / "packages/Demo"
            package.mkdir(parents=True)
            (package / "Package.swift").touch()
            sibling = package.with_name(f"Demo.{tool.PLATFORM}")
            entry = {"package": "Demo", "suite": "DemoTests"}
            manifest = b'{"targets":[{"name":"DemoTests","type":"test","dependencies":[]}]}'
            def count(_):
                self.assertTrue(sibling.is_dir())
                with ExitStack() as cleanup, self.assertRaisesRegex(SystemExit, "already exists"):
                    tool.sibling_keeping_relative_paths(package, cleanup)
                return 1
            with mock.patch.object(tool, "ROOT", root), mock.patch.object(tool.subprocess, "run") as run, mock.patch.object(tool, "executed", side_effect=count):
                run.return_value.stdout = manifest
                run.return_value.returncode = 0
                self.assertEqual(tool.run(entry, root, [])[1:], (1, "passed"))
            self.assertFalse(sibling.exists())

    def test_a_failure_before_the_build_releases_the_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / "packages/Demo"
            package.mkdir(parents=True)
            (package / "Package.swift").touch()
            sibling = package.with_name(f"Demo.{tool.PLATFORM}")
            entry = {"package": "Demo", "suite": "DemoTests"}
            report = root / "DemoTests.xml"
            report.write_bytes(b"previous report")
            with mock.patch.object(tool, "ROOT", root), mock.patch.object(tool.subprocess, "run", side_effect=RuntimeError("manifest failed")):
                with self.assertRaisesRegex(RuntimeError, "manifest failed"):
                    tool.run(entry, root, [])
            self.assertFalse(sibling.exists())
            self.assertEqual(report.read_bytes(), b"previous report")


class OverlapTests(unittest.TestCase):
    def test_an_overlapping_suite_does_not_remove_the_running_suites_report(self):
        with tempfile.TemporaryDirectory(prefix="Telegram parser overlap ") as folder:
            root = Path(folder)
            runner = root / "tools/test-linux-parsers"
            runner.parent.mkdir()
            shutil.copyfile(TOOLS / "test-linux-parsers", runner)
            package = root / "packages/BoundedInflate"
            package.mkdir(parents=True)
            (package / "Package.swift").touch()
            gate = root / "release-child"
            ready = root / "child-ready"
            fixture = root / "fixture.py"
            fixture.write_text("""
import json
import os
import sys
import time
from pathlib import Path
command = sys.argv[2:]
if command == ["--version"]:
    print("fixture tools")
elif "dump-package" in command:
    print(json.dumps({"targets": [{"name": name, "type": "test", "dependencies": []}
                                 for name in ("ContentDigestTests", "BoundedInflateTests")]}))
elif command[0] == "test":
    report = Path(command[command.index("--xunit-output") + 1])
    report.write_text('<testsuite><testcase name="one"/></testsuite>')
    if "PARSER_FIXTURE_GATE" in os.environ:
        gate = Path(os.environ["PARSER_FIXTURE_GATE"])
        gate.with_name("child-ready").touch()
        deadline = time.monotonic() + 30
        while not gate.exists():
            if time.monotonic() >= deadline:
                sys.exit("fixture was not released")
            time.sleep(0.01)
else:
    sys.exit("unexpected fixture command")
""", encoding="utf-8")
            command = [sys.executable, "-B", str(runner), "--prefix", shlex.join([sys.executable, str(fixture)])]
            report = root / ".build" / f"{tool.PLATFORM}-parsers" / "ContentDigestTests.xml"
            env = os.environ.copy()
            env.pop("PARSER_FIXTURE_GATE", None)
            env.pop("GITHUB_STEP_SUMMARY", None)
            first = subprocess.Popen([*command, "ContentDigestTests"], env=env | {"PARSER_FIXTURE_GATE": str(gate)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 10
                while not ready.exists() and first.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ready.exists(), "the first fixture did not reach its report")
                old = report.read_bytes()
                second = subprocess.run([*command, "ContentDigestTests"], env=env, capture_output=True, text=True, timeout=10)
                self.assertNotEqual(second.returncode, 0)
                self.assertTrue(report.is_file(), "the overlapping run removed the active report")
                self.assertEqual(report.read_bytes(), old)
                self.assertIn("already exists", second.stderr)
            finally:
                gate.touch()
                try:
                    stdout, stderr = first.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    first.kill()
                    first.communicate()
                    raise
            self.assertEqual(first.returncode, 0, stderr)
            self.assertRegex(stdout, r"\| ContentDigestTests \| .* \| 1 \| \d+ \| passed \|")
            self.assertFalse(package.with_name(f"BoundedInflate.{tool.PLATFORM}").exists())
            next_suite = subprocess.run([*command, "BoundedInflateTests"], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(next_suite.returncode, 0, next_suite.stderr)
            self.assertEqual(report.read_bytes(), old)
            self.assertTrue(report.with_name("BoundedInflateTests.xml").is_file())


class SubmoduleTests(unittest.TestCase):
    def test_missing_submodule_is_named_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "packages/Loom").mkdir(parents=True)
            with mock.patch.object(tool, "ROOT", Path(folder)), mock.patch("sys.argv", ["test-linux-parsers", "LoomAssetTests"]), mock.patch.object(tool.subprocess, "run", side_effect=AssertionError("ran a command")):
                with self.assertRaises(SystemExit) as stopped:
                    tool.main()
        self.assertIn("git submodule update --init -- packages/Loom", str(stopped.exception.code))


if __name__ == "__main__":
    unittest.main()
