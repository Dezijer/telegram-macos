import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import requirements

class CheckoutTests(unittest.TestCase):
    paths = ("packages/Loom/Devkit/gpui/Cargo.toml", "third-party/widget-sandbox/Package.swift",
             "submodules/tlottie/Cargo.toml", "submodules/tinyasr/Cargo.toml",
             "submodules/tg_owt/CMakeLists.txt", "submodules/tgcalls/tgcalls",
             "submodules/telegram-ios/submodules/.keep", "submodules/telegram-ios/third-party/td/td/CMakeLists.txt")

    def check(self, system, absent=(), calls=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in self.paths:
                if not any(name.startswith(prefix + "/") for prefix in absent):
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.touch()
            return requirements.checkout_problems(root, system, True, calls, False)

    def expected(self, names):
        return [f"not checked out: {', '.join(names)}. No SSH key is needed with: {requirements.SSH_FREE} {' '.join(names)}"] if names else []

    def test_native_helper_checkouts(self):
        for system in ("Linux", "Windows", "Darwin"):
            for absent in ((), ("submodules/tlottie",), ("submodules/tinyasr",), ("submodules/tlottie", "submodules/tinyasr")):
                with self.subTest(system=system, absent=absent):
                    self.assertEqual(self.check(system, absent), self.expected(absent if system != "Darwin" else ()))

    def test_existing_checkout_diagnostics(self):
        absent = ("packages/Loom", "third-party/widget-sandbox")
        self.assertEqual(self.check("Windows", absent), self.expected(absent))

    def test_call_engine_checkout_diagnostics(self):
        absent = ("submodules/tg_owt", "submodules/tgcalls")
        self.assertEqual(self.check("Windows", absent, calls=True), self.expected(absent))
        self.assertEqual(self.check("Linux", calls=True), [])


class EngineStageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="Telegram engine ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.engine = self.root / "staged engine"
        self.marker = self.engine / "cache/unfinished"
        for name in (*CheckoutTests.paths, "submodules/telegram-ios/third-party/mtproto-engine/Cargo.toml"):
            self.touch(self.root / name)
        self.touch(self.engine / "Package.swift")
        self.touch(self.engine / "native/Cargo.toml")
        tools = patch.object(requirements.shutil, "which", return_value="fixture-tool")
        tools.start()
        self.addCleanup(tools.stop)
        versions = {"swift": "Swift version 6.2.3", "cargo": "cargo 1.96.1", "pkg-config": ""}
        answers = patch.object(requirements, "answer", side_effect=lambda tool, *_: versions[tool])
        answers.start()
        self.addCleanup(answers.stop)

    def touch(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def check(self, system, engine):
        requirements.check(self.root, system, engine, [], [])

    def test_a_stage_interrupted_after_a_previous_build_is_refused_until_restaged(self):
        for system in ("Linux", "Windows", "Darwin"):
            with self.subTest(system=system):
                self.check(system, self.engine)
                self.touch(self.marker)
                with self.assertRaises(SystemExit) as stopped:
                    self.check(system, self.engine)
                message = str(stopped.exception)
                folder = str(self.engine.resolve())
                expected = "'" + folder.replace("'", "''") + "'" if system == "Windows" else shlex.quote(folder)
                if system == "Windows":
                    self.assertIn("run in PowerShell", message)
                self.assertIn("wait for the running stage.py", message)
                self.assertIn("stopped before its end", message)
                self.assertIn(f"python3 -B tools/engine/stage.py {expected} again (without --save)", message)
                self.assertNotIn("the engine is not staged", message)
                self.assertNotIn("not checked out", message)
                self.assertTrue(self.marker.is_file())
                self.marker.unlink()
                self.check(system, self.engine)

    def test_an_interrupted_first_stage_is_named_even_without_a_manifest(self):
        (self.engine / "Package.swift").unlink()
        self.touch(self.marker)
        for system in ("Linux", "Windows", "Darwin"):
            with self.subTest(system=system), self.assertRaisesRegex(SystemExit, "stopped before its end"):
                self.check(system, self.engine)

    def test_an_unstaged_engine_keeps_its_original_diagnostic(self):
        (self.engine / "Package.swift").unlink()
        for engine in (None, self.engine, self.root / "missing"):
            for system in ("Linux", "Windows", "Darwin"):
                with self.subTest(system=system, engine=engine), self.assertRaises(SystemExit) as stopped:
                    self.check(system, engine)
                message = str(stopped.exception)
                self.assertIn("the engine is not staged: python3 -B tools/engine/stage.py <folder>, then pass --engine <folder>", message)
                self.assertNotIn("stopped before its end", message)

    def test_an_interrupted_stage_does_not_hide_other_requirements(self):
        self.touch(self.marker)
        with patch.object(requirements.shutil, "which", side_effect=lambda tool: None if tool == "git" else "fixture-tool"):
            with self.assertRaises(SystemExit) as stopped:
                self.check("Linux", self.engine)
        message = str(stopped.exception)
        self.assertIn("git is not on PATH", message)
        self.assertIn("stopped before its end", message)


    def test_an_interrupted_stage_checks_what_is_needed_to_stage_again(self):
        ios = self.root / "submodules/telegram-ios"
        (ios / "submodules/.keep").unlink()
        (ios / "submodules").rmdir()
        (ios / "third-party/mtproto-engine/Cargo.toml").unlink()
        for system in ("Linux", "Windows", "Darwin"):
            with self.subTest(system=system):
                self.check(system, self.engine)
                self.touch(self.marker)
                with self.assertRaises(SystemExit) as stopped:
                    self.check(system, self.engine)
                message = str(stopped.exception)
                self.assertIn("not checked out: submodules/telegram-ios", message)
                self.assertIn("not checked out in telegram-ios: third-party/mtproto-engine", message)
                self.assertIn("stopped before its end", message)
                self.marker.unlink()

    def test_the_restage_command_quotes_paths_for_the_named_shell(self):
        engine = self.root / "staged ' $cache `engine"
        self.touch(engine / "Package.swift")
        self.touch(engine / "native/Cargo.toml")
        self.touch(engine / "cache/unfinished")
        for system in ("Linux", "Windows", "Darwin"):
            with self.subTest(system=system):
                with self.assertRaises(SystemExit) as stopped:
                    self.check(system, engine)
                message = str(stopped.exception)
                command = message.split("python3 -B ", 1)[1].split(" again (without --save)", 1)[0]
                if system == "Windows":
                    self.assertIn("run in PowerShell", message)
                    self.assertEqual(command, "tools/engine/stage.py '" + str(engine.resolve()).replace("'", "''") + "'")
                else:
                    self.assertEqual(shlex.split(command), ["tools/engine/stage.py", str(engine.resolve())])


if __name__ == "__main__":
    unittest.main()
