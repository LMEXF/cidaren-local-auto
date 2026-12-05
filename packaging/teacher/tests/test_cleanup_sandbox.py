"""Run the Windows cleanup entry points exclusively against disposable package copies."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4


TOOLS = Path(__file__).resolve().parents[1] / "tools"
RESET_FILES = {
    "data/task_history.sqlite3", "data/task_history.sqlite3-wal",
    "data/task_history.sqlite3-shm", "data/task_history.sqlite3-journal",
    "data/bank.json", "data/bank.json.lock", "data/bank.json.7.tmp", "data/bank.json.00179.tmp",
}
STUB_SOURCE = r"""
using System;
using System.IO;
using System.Text;

public static class FakeBundledRuntime {
    public static int Main(string[] args) {
        string root = Environment.GetEnvironmentVariable("CIDAREN_TEST_ROOT");
        string log = Environment.GetEnvironmentVariable("CIDAREN_TEST_STOP_LOG");
        if (String.IsNullOrEmpty(root) || String.IsNullOrEmpty(log)) return 99;
        string prefix = Path.GetFullPath(root) + Path.DirectorySeparatorChar;
        if (!Path.GetFullPath(log).StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return 98;
        string executable = System.Reflection.Assembly.GetExecutingAssembly().Location;
        if (!Path.GetFullPath(executable).StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return 97;
        File.AppendAllText(log, executable + "\t" + String.Join("\t", args) + "\n", new UTF8Encoding(false));
        if (Array.IndexOf(args, "stop") < 0) return 96;
        if (Environment.GetEnvironmentVariable("CIDAREN_TEST_LATE_BANK") == "1") {
            if (Array.IndexOf(args, "--web-only") < 0) return 95;
            DirectoryInfo package = new FileInfo(executable).Directory.Parent.Parent;
            string lateBank = Path.Combine(package.FullName, "data", "bank.json.41943.tmp");
            File.WriteAllText(lateBank, "created while stopping the test web process");
            File.WriteAllText(Path.Combine(root, "late-file-receipt.txt"), lateBank, new UTF8Encoding(false));
        }
        return Int32.Parse(Environment.GetEnvironmentVariable("CIDAREN_TEST_STOP_CODE") ?? "0");
    }
}
"""


def is_reparse_point(path):
    try:
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except FileNotFoundError:
        return False


def snapshot(root):
    """Capture regular files and directories in a fake package without crossing links."""
    entries = {}
    for here, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            path = Path(here, name)
            if is_reparse_point(path):
                raise AssertionError(f"Unexpected link in snapshot: {path}")
            entries[path.relative_to(root).as_posix()] = None if path.is_dir() else path.read_bytes()
    return entries


@unittest.skipUnless(os.name == "nt", "Windows PowerShell 5.1 cleanup tests")
class CleanupSandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        system = Path(os.environ["SystemRoot"])
        cls.powershell = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
        csc = system / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not csc.exists():
            csc = system / "Microsoft.NET/Framework/v4.0.30319/csc.exe"
        if not csc.is_file() or not cls.powershell.is_file():
            raise unittest.SkipTest("Requires .NET Framework csc.exe and Windows PowerShell 5.1")
        build = TemporaryDirectory(prefix="cidaren-cleanup-test-compiler-")
        cls.addClassCleanup(build.cleanup)
        source = Path(build.name, "FakeRuntime.cs")
        source.write_text(STUB_SOURCE, encoding="utf-8")
        cls.stub = Path(build.name, "FakeRuntime.exe")
        subprocess.run([str(csc), "/nologo", "/target:exe", f"/out:{cls.stub}", str(source)],
                       cwd=build.name, check=True, capture_output=True, timeout=60)

    def setUp(self):
        temp = TemporaryDirectory(prefix="cidaren-cleanup-sandbox-")
        self.addCleanup(temp.cleanup)
        self.sandbox = Path(temp.name).resolve(strict=True)
        self.worker_temp = self.sandbox / "worker-temp"
        self.worker_temp.mkdir()
        self.log = self.sandbox / "stub-stop-calls.txt"
        self.outside = self.sandbox / "outside-both-packages.txt"
        self.outside.write_bytes(b"independent file")
        self.bundle_id = str(uuid4())
        self.packages = set()
        self.first = self.make_package("教师包 A [甲]!%&")
        self.second = self.make_package("教师包 B [乙]!%&")
        self.second_before = snapshot(self.second)

    def make_package(self, name):
        root = self.sandbox / name
        if root.parent != self.sandbox or root.exists():
            self.fail("The package fixture must be a new direct child of the owned sandbox")
        for directory in ("app", "data/nested", "data/bank.json.404.tmp", "models/blobs", "logs", "licenses", "tests",
                          "runtime/python", "runtime/ollama", "tools"):
            (root / directory).mkdir(parents=True, exist_ok=True)
        for name in ("Cleanup.ps1", "Uninstall-Worker.ps1"):
            self.assertTrue((TOOLS / name).is_file(), f"Missing development script {TOOLS / name}")
        for script in TOOLS.glob("*.ps1"):
            shutil.copyfile(script, root / "tools" / script.name)
        for relative in ("runtime/python/python.exe", "runtime/ollama/ollama.exe"):
            shutil.copyfile(self.stub, root / relative)
        marker = {"kind": "cidaren4b-teacher", "schema": 1, "bundle_id": self.bundle_id}
        (root / "bundle.json").write_text(json.dumps(marker), encoding="utf-8")
        instance = {"instance_id": str(uuid4()), "root": str(root)}
        (root / "data/instance.json").write_text(json.dumps(instance), encoding="utf-8")
        for relative in RESET_FILES:
            (root / relative).write_bytes(b"disposable " + relative.encode())
        for relative in ("app/bank.json", "logs/task_history.sqlite3", "models/blobs/fake-model",
                         "data/api.key", "data/settings.env", "data/notes.txt", "tools/portable.py",
                         "data/bank.json.notes.tmp", "data/settings.env.123.tmp", "data/bank.json.9.tmp.bak",
                         "data/bank.json.１２.tmp", "data/nested/bank.json.9.tmp", "data/bank.json.404.tmp/keep.txt"):
            (root / relative).write_bytes(b"synthetic sandbox fixture: " + relative.encode())
        self.packages.add(root)
        return root

    def run_cleanup(self, root, action, *, stop_code=0, protect_as_temp=False, late_bank=False):
        # Never run a script in the project, dist, a user-provided path, or a junction.
        self.assertIn(root, self.packages)
        self.assertEqual(root.parent, self.sandbox)
        self.assertEqual(root.resolve(strict=True), root)
        script = root / "tools/Cleanup.ps1"
        self.assertEqual(script.resolve(strict=True), script)
        self.assertIn(action, ("Reset", "Uninstall"))
        temp = root if protect_as_temp else self.worker_temp
        env = dict(os.environ, CIDAREN_TEST_ROOT=str(self.sandbox), CIDAREN_TEST_STOP_LOG=str(self.log),
                   CIDAREN_TEST_STOP_CODE=str(stop_code), CIDAREN_TEST_LATE_BANK="1" if late_bank else "0",
                   TEMP=str(temp), TMP=str(temp))
        return subprocess.run([str(self.powershell), "-NoLogo", "-NoProfile", "-NonInteractive",
                               "-ExecutionPolicy", "Bypass", "-File", str(script),
                               "-Action", action, "-NoPause"],
                              cwd=self.sandbox, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=90, encoding="utf-8", errors="replace")

    def assert_others_unchanged(self):
        self.assertEqual(self.outside.read_bytes(), b"independent file")
        self.assert_snapshot(self.second, self.second_before)

    def assert_snapshot(self, root, expected):
        actual = snapshot(root)
        self.assertCountEqual(actual.keys(), expected.keys())
        for relative, content in expected.items():
            self.assertTrue(actual[relative] == content, f"Changed fixture: {relative}")

    def stop_calls(self):
        if not self.log.exists():
            return []
        return [line.split("\t") for line in self.log.read_text(encoding="utf-8").splitlines()]

    def assert_targeted_stop(self, call, *, uninstall):
        executable, *args = call
        self.assertEqual(Path(executable), self.first / "runtime/python/python.exe")
        self.assertIn("stop", args)
        self.assertIn(str(self.first / "tools/portable.py"), args)
        self.assertIn("--external-lock", args)
        if uninstall:
            self.assertNotIn("--web-only", args)
        else:
            self.assertIn("--web-only", args)

    def test_reset_removes_only_record_files_and_can_be_repeated(self):
        before = snapshot(self.first)
        expected = {key: value for key, value in before.items() if key not in RESET_FILES}
        for n in range(1, 3):
            result = self.run_cleanup(self.first, "Reset")
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assert_snapshot(self.first, expected)
            calls = self.stop_calls()
            self.assertEqual(len(calls), n)
            self.assert_targeted_stop(calls[-1], uninstall=False)
            self.assert_others_unchanged()

    def test_reset_rescans_for_bank_temp_files_after_stop(self):
        before = snapshot(self.first)
        expected = {key: value for key, value in before.items() if key not in RESET_FILES}
        late = self.first / "data/bank.json.41943.tmp"
        self.assertFalse(late.exists())
        result = self.run_cleanup(self.first, "Reset", late_bank=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.sandbox / "late-file-receipt.txt").read_text(encoding="utf-8"), str(late))
        self.assertFalse(late.exists())
        self.assert_snapshot(self.first, expected)
        self.assert_others_unchanged()

    def test_uninstall_removes_only_the_selected_package_and_its_model(self):
        model = self.first / "models/blobs/fake-model"
        self.assertTrue(model.is_file())
        result = self.run_cleanup(self.first, "Uninstall")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertFalse(self.first.exists())
        self.assertFalse(model.exists())
        self.assertEqual(list(self.sandbox.glob(".cidaren-removing-*")), [])
        call, = self.stop_calls()
        self.assert_targeted_stop(call, uninstall=True)
        self.assert_others_unchanged()

    def test_invalid_identity_or_source_tree_is_rejected(self):
        marker = self.first / "bundle.json"
        instance = self.first / "data/instance.json"
        for target, replacement in (
            (marker, {"schema": 1, "kind": "other", "bundle_id": self.bundle_id}),
            (instance, {"instance_id": str(uuid4()), "root": str(self.second)}),
        ):
            original = target.read_bytes()
            target.write_text(json.dumps(replacement), encoding="utf-8")
            try:
                self.assert_refuses_both_actions()
            finally:
                target.write_bytes(original)
        (self.first / ".git").mkdir()
        self.assert_refuses_both_actions()

    def assert_refuses_both_actions(self):
        before = snapshot(self.first)
        for action in ("Reset", "Uninstall"):
            with self.subTest(action=action):
                result = self.run_cleanup(self.first, action)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assert_snapshot(self.first, before)
                self.assert_others_unchanged()

    def test_failed_stop_does_not_delete_files(self):
        before = snapshot(self.first)
        for action in ("Reset", "Uninstall"):
            with self.subTest(action=action):
                result = self.run_cleanup(self.first, action, stop_code=17)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assert_snapshot(self.first, before)
                self.assert_others_unchanged()

    def test_locked_sqlite_sidecar_prevents_a_partial_reset(self):
        import _winapi

        sidecar = self.first / "data/task_history.sqlite3-shm"
        before = snapshot(self.first)
        # Permit readers/writers, but deny delete sharing the way another SQLite
        # owner can. The -shm file comes after the main database and -wal.
        share_read_write = 0x1 | 0x2
        handle = _winapi.CreateFile(str(sidecar), _winapi.GENERIC_READ, share_read_write,
                                    0, _winapi.OPEN_EXISTING, 0x80, 0)
        try:
            result = self.run_cleanup(self.first, "Reset")
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assert_snapshot(self.first, before)
            self.assert_others_unchanged()
        finally:
            _winapi.CloseHandle(handle)

    def test_protected_directory_is_rejected_using_a_fake_temp_path(self):
        before = snapshot(self.first)
        for action in ("Reset", "Uninstall"):
            with self.subTest(action=action):
                result = self.run_cleanup(self.first, action, protect_as_temp=True)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assert_snapshot(self.first, before)
                self.assertEqual(self.stop_calls(), [])
                self.assert_others_unchanged()

    def test_nested_directory_junction_cannot_extend_the_delete_scope(self):
        import _winapi

        create_junction = getattr(_winapi, "CreateJunction", None)
        if not create_junction:
            self.skipTest("The Python runtime does not provide the Windows junction helper")
        target = self.sandbox / "outside-junction-target"
        target.mkdir()
        survivor = target / "keep.txt"
        survivor.write_bytes(b"outside junction")
        junction = self.first / "data/linked"
        try:
            create_junction(str(target), str(junction))
        except OSError as error:
            self.skipTest(f"Cannot create a junction on this test volume: {error}")
        try:
            for action in ("Reset", "Uninstall"):
                with self.subTest(action=action):
                    result = self.run_cleanup(self.first, action)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertTrue((self.first / "data/task_history.sqlite3").is_file())
                    self.assertEqual(survivor.read_bytes(), b"outside junction")
                    self.assert_others_unchanged()
        finally:
            if is_reparse_point(junction):
                junction.rmdir()


if __name__ == "__main__":
    unittest.main()
