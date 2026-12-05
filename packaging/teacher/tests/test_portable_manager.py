"""Offline process snapshots for the teacher bundle's start and stop decisions."""

import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, call, patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
SPEC = importlib.util.spec_from_file_location("teacher_portable_manager", TOOLS / "portable.py")
manager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manager)
PORTS = {"ollama": 21435, "gateway": 22435, "web": 25001}


class PortableManagerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(Path.cwd().anchor) / "offline 词汇 [A]"
        self.other = self.root.with_name("offline 词汇 [B]")
        self.python = self.root / "runtime/python/python.exe"
        self.ollama = self.root / "runtime/ollama/ollama.exe"
        self.entry = self.root / "tools/service.py"
        self.enterContext(patch.object(manager, "ROOT", self.root))
        self.enterContext(patch.object(manager, "DATA", self.root / "data"))
        self.enterContext(patch.dict(manager.os.environ, {}, clear=True))
        self.enterContext(patch.object(manager, "process_arguments", side_effect=lambda p: p["argv"]))
        self.ps = self.enterContext(patch.object(manager, "ps_processes", return_value=[]))
        self.run_process = self.enterContext(patch.object(manager.subprocess, "run",
                                                       side_effect=AssertionError("Unexpected subprocess")))
        self.new_process = self.enterContext(patch.object(manager.subprocess, "Popen",
                                                      side_effect=AssertionError("Unexpected process launch")))
        self.enterContext(patch.object(manager.socket, "socket", side_effect=AssertionError("Unexpected socket")))
        self.http = self.enterContext(patch.object(manager, "request_json", side_effect=AssertionError("Unexpected HTTP")))
        self.write = self.enterContext(patch.object(manager, "write_json"))
        self.say = self.enterContext(patch.object(manager, "say"))
        self.enterContext(patch.object(manager.time, "sleep"))

    def process(self, exe, *args, pid=801, parent=17, ports=()):
        argv = [str(exe), *map(str, args)]
        return {"pid": pid, "parent": parent, "executable": str(exe), "argv": argv,
                "command": subprocess.list2cmdline(argv), "started_ticks": "123456", "command_hash": "offline-hash",
                "listening_ports": list(ports)}

    def setup_start(self):
        self.enterContext(patch.object(manager, "instance", return_value={"instance_id": "synthetic"}))
        self.enterContext(patch.object(manager, "load_json", return_value=dict(PORTS)))
        self.enterContext(patch.object(manager, "check_system"))
        self.enterContext(patch.object(manager, "smoke_model"))
        self.enterContext(patch.object(manager, "configure", return_value=("offline", {})))
        self.enterContext(patch.object(Path, "write_text"))
        self.http.side_effect = [{"models": [{"name": manager.MODEL}]}, {"config": {}}]

    def test_port_change_stops_dependencies_before_restarting_services(self):
        self.setup_start()
        for changed in ("ollama", "gateway", None):
            with self.subTest(changed=changed):
                next_ports = dict(PORTS)
                if changed:
                    next_ports[changed] += 1
                self.http.side_effect = [{"models": [{"name": manager.MODEL}]}, {"config": {}}]
                activity = Mock()
                with (patch.object(manager, "choose_ports", return_value=next_ports),
                      patch.object(manager, "stop", new=activity.stop),
                      patch.object(manager, "ensure_service", new=activity.ensure)):
                    manager.start(no_browser=True)
                if changed == "ollama":
                    self.assertEqual(activity.mock_calls[0][0], "stop")
                    self.assertEqual(set(activity.stop.call_args.kwargs["roles"]), {"gateway", "web", "runner"})
                elif changed == "gateway":
                    self.assertEqual(activity.mock_calls[0], call.stop(web_only=True))
                else:
                    activity.stop.assert_not_called()
                self.assertEqual([op.args[0] for op in activity.ensure.call_args_list], ["ollama", "gateway", "web"])

    def test_failed_dependency_stop_preserves_previous_ports_for_the_next_attempt(self):
        self.setup_start()
        with (patch.object(manager, "available", side_effect=lambda port: port != PORTS["ollama"]),
              patch.object(manager, "stop", side_effect=RuntimeError("still running")) as stop,
              patch.object(manager, "ensure_service") as ensure):
            with self.assertRaisesRegex(RuntimeError, "still running"):
                manager.start(no_browser=True)
        stop.assert_called_once()
        self.write.assert_not_called()
        ensure.assert_not_called()

    def test_unowned_listener_cannot_satisfy_ollama_health(self):
        port = PORTS["ollama"]
        self.http.side_effect = None
        self.http.return_value = {"version": "external-listener-version"}
        # Owner still starting, while a different program already answers on its intended port.
        with (patch.object(manager, "available", return_value=True),
              patch.object(manager, "launch", return_value=Mock(poll=Mock(return_value=None))),
              patch.object(manager.time, "monotonic", side_effect=[100, 101, 141])):
            with self.assertRaises(RuntimeError):
                manager.ensure_service("ollama", PORTS, {"instance_id": "offline"})
        self.say.assert_not_called()
        self.http.assert_called_once()
        self.ps.return_value = [self.process(self.ollama, "serve", ports=(port,))]
        with patch.object(manager, "launch", side_effect=AssertionError("Already listening")):
            manager.ensure_service("ollama", PORTS, {"instance_id": "offline"})
        self.say.assert_called_once()

    def test_orphan_runner_must_reference_this_bundles_model(self):
        runner = self.process(self.ollama, "runner", "--model", self.root / "models/blobs/synthetic")
        foreign_model = self.process(self.ollama, "runner", "--model", self.other / "models/blobs/synthetic", pid=802)
        self.ps.return_value = [runner, foreign_model]
        self.assertEqual(manager.role_of(runner), "ollama_runner")
        self.assertIsNone(manager.role_of(foreign_model))
        self.assertEqual([p["pid"] for p in manager.owned_processes()], [runner["pid"]])
        self.assertEqual(manager.owned_processes(web_only=True), [])

    def test_roles_require_the_real_entry_point_and_matching_bundle_root(self):
        cases = (
            (("-u", self.entry, "--role", "web", "--root", self.root), "web"),
            (("-u", self.entry, "--role", "gateway", "--root", self.root), "gateway"),
            (("-u", "-m", "cidaren._runner", "class"), "runner"),
            (("-u", self.entry, "--role", "web", "--root", self.other), None),
            ((self.other / "tools/service.py", "--role", "gateway", "--root", self.other), None),
            (("unrelated.py", str(self.entry) + ".bak", "--role", "web", "--root", self.root), None),
            (("unrelated.py", self.entry, "--role", "web", "--root", self.root), None),
            (("unrelated.py", "-m", "cidaren._runner"), None),
        )
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(manager.role_of(self.process(self.python, *arguments)), expected)

    def test_stop_passes_process_identity_and_aborts_on_a_mismatch(self):
        first = self.process(self.python, "-m", "cidaren._runner")
        second = self.process(self.python, "-m", "cidaren._runner", pid=802)
        self.ps.return_value = [first, second]
        self.run_process.side_effect = None
        self.run_process.return_value = Mock(returncode=1)
        with self.assertRaises(RuntimeError):
            manager.stop(web_only=True)
        self.run_process.assert_called_once()
        args = self.run_process.call_args.args[0]
        for flag, value in (("-TargetId", str(first["pid"])), ("-StartedTicks", first["started_ticks"]),
                            ("-ExpectedCommandHash", first["command_hash"]), ("-Root", str(self.root))):
            self.assertEqual(args[args.index(flag) + 1], value)
        self.say.assert_not_called()

    def test_unknown_process_using_package_runtime_blocks_full_stop(self):
        self.ps.return_value = [self.process(self.python, "other_script.py")]
        with self.assertRaises(RuntimeError):
            manager.stop()
        self.run_process.assert_not_called()
        self.say.assert_not_called()

    def test_powershell_verifies_identity_then_stops_through_the_bound_process(self):
        source = (TOOLS / "Process-Info.ps1").read_text(encoding="utf-8-sig").lower()
        bind = source.index("$taskboundprocess.handle")
        lookup = source.index("get-ciminstance win32_process", bind)
        kill = source.index("$taskboundprocess.kill()", lookup)
        checks = source[lookup:kill]
        for evidence in ("test-ownedexecutable", "$startedticks", "$expectedcommandhash", "$taskboundprocess.hasexited"):
            self.assertIn(evidence, checks)
        self.assertIn("$taskboundprocess.waitforexit", source[kill:])
        self.assertNotIn("stop-process -id", source)


if __name__ == "__main__":
    unittest.main()
