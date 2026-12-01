"""Isolated hook/config checks: python3 -m unittest discover -s Tests/HookTests."""
import json
import os
from pathlib import Path
import queue
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which("jq"), "jq is required for config merging")
class CodexHooksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clawdex-hooks-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.config = self.home / "codex" / "hooks.json"
        self.hook = self.home / "pet's hooks $(touch nope)" / "clawdex-hook"
        self.messages = queue.Queue()
        self.socket_path = self.home / "sock"
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(self.socket_path))
        self.listener.listen()
        self.listener.settimeout(0.1)
        self.stopped = threading.Event()
        self.receiver = threading.Thread(target=self.receive, daemon=True)
        self.receiver.start()
        self.addCleanup(self.stop_receiver)

    def receive(self):
        while not self.stopped.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with client:
                client.settimeout(1)
                data = b""
                while b"\n" not in data:
                    chunk = client.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                if data:
                    self.messages.put(json.loads(data))

    def stop_receiver(self):
        self.stopped.set()
        self.listener.close()
        self.receiver.join(timeout=2)

    def manage(self, action="install", check=True):
        return subprocess.run(
            ["sh", str(ROOT / "hooks/manage-codex-hooks"), action,
             str(self.config), str(self.hook)],
            capture_output=True, text=True, check=check, timeout=5,
        )

    def write_config(self, value):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps(value))

    def test_install_preserves_other_handlers_and_is_idempotent(self):
        other = {"type": "command", "command": "/policy/check"}
        group = {"matcher": "Bash", "hooks": [other, {
            "type": "command", "command": "/old/clawdex-hook codex"}]}
        self.write_config({"description": "my hooks", "hooks": {"PreToolUse": [group]}})
        self.manage()
        first = self.config.read_text()
        data = json.loads(first)
        self.assertEqual(data["description"], "my hooks")
        self.assertEqual(data["hooks"]["PreToolUse"][0], {"matcher": "Bash", "hooks": [other]})
        for event in ("Interrupt", "SessionEnd", "SubagentStart", "Stop"):
            self.assertIn(event, data["hooks"])
        command = data["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(command), [str(self.hook), "codex"])
        self.manage()
        self.assertEqual(self.config.read_text(), first)
        self.manage("remove")
        self.assertEqual(json.loads(self.config.read_text()), {
            "description": "my hooks", "hooks": {
                "PreToolUse": [{"matcher": "Bash", "hooks": [other]}]}})

    def test_new_install_and_remove(self):
        self.manage()
        self.assertIn("UserPromptSubmit", json.loads(self.config.read_text())["hooks"])
        self.manage("remove")
        self.assertEqual(json.loads(self.config.read_text()), {})

    def test_remove_missing_config_is_noop(self):
        self.manage("remove")
        self.assertFalse(self.config.exists())

    def test_invalid_json_is_left_untouched(self):
        self.config.parent.mkdir()
        self.config.write_text('{"hooks": broken')
        for action in ("install", "remove"):
            result = self.manage(action, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.config.read_text(), '{"hooks": broken')
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_unexpected_config_documents_are_left_untouched(self):
        self.config.parent.mkdir()
        for value in ("null", "[]", "{} {}"):
            self.config.write_text(value)
            result = self.manage(check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.config.read_text(), value)

    def test_empty_unrelated_matcher_group_is_preserved(self):
        group = {"matcher": "unused", "hooks": []}
        self.write_config({"hooks": {"PreToolUse": [group]}})
        self.manage()
        self.manage("remove")
        self.assertEqual(json.loads(self.config.read_text()), {"hooks": {"PreToolUse": [group]}})

    def run_event(self, name, agent="codex", project_dir=None, hook_env=None, **fields):
        (self.home / ".clawdex").mkdir(exist_ok=True)
        env = {key: value for key, value in os.environ.items() if not key.startswith("HC_")}
        env.update(HOME=str(self.home), CLAWDEX_SOCK=str(self.socket_path))
        env.pop("CLAWDEX_TRAIL", None)
        env.pop("CLAWDEX_NO_TRAIL", None)
        env.pop("CLAWDEX_AGENT", None)
        env.pop("CLAUDE_PROJECT_DIR", None)
        if project_dir is not None:
            env["CLAUDE_PROJECT_DIR"] = project_dir
        env.update(hook_env or {})
        result = subprocess.run(
            ["sh", str(ROOT / "hooks/clawdex-hook"), agent],
            input=json.dumps({"hook_event_name": name, "cwd": str(self.home), **fields}),
            capture_output=True, text=True, env=env, check=True, timeout=5,
        )
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "")
        return result

    def event(self, name, **fields):
        self.run_event(name, **fields)
        return self.messages.get(timeout=4)

    def wait_until(self, condition):
        deadline = time.monotonic() + 4
        while not condition():
            if time.monotonic() >= deadline:
                self.fail("timed out waiting for detached hook")
            time.sleep(0.01)

    def herdr(self, terminal="t19", snapshot=None, body=None):
        bin_dir = self.home / "bin"
        bin_dir.mkdir(exist_ok=True)
        self.hc_calls = self.home / "hc-calls"
        data = self.home / "hc.json"
        data.write_text(json.dumps(snapshot if snapshot is not None else {
            "terminals": [{"address": terminal}]}))
        hc = bin_dir / "hc"
        hc.write_text("#!/bin/sh\nprintf 'call\\n' >> \"$HOME/hc-calls\"\n" +
                      (body or 'cat "$HOME/hc.json"\n'))
        hc.chmod(0o755)
        return {"HC_TERMINAL_ID": terminal, "HC_SCOPE": "launch-1",
                "HC_TERMINAL_SOCKET": "/tmp/test-core.sock",
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}

    def classified(self):
        cache = self.home / ".clawdex/cache/herdr-v1"
        self.wait_until(lambda: cache.exists() and any(cache.iterdir()) and
                        not any(path.suffix == ".lock" for path in cache.iterdir()))
        return [path.read_text().strip() for path in cache.iterdir()]

    def assert_dropped(self, name, **fields):
        self.run_event(name, **fields)
        # Cold Herdr classifiers run detached; wait for their decision before
        # asserting no socket event. Warm drops and non-Herdr hooks are done.
        if "HC_TERMINAL_ID" in (fields.get("hook_env") or {}):
            cache = self.home / ".clawdex/cache/herdr-v1"
            if cache.exists():
                self.classified()
        with self.assertRaises(queue.Empty):
            self.messages.get(timeout=0.1)

    def test_parentless_herdr_session_is_cached_for_both_agents(self):
        for agent, parent in (("claude", None), ("codex", "")):
            env = self.herdr(snapshot={"terminals": [{"address": "t19", "parent": parent}]})
            env["HC_SCOPE"] = agent
            data = self.event("SessionStart", agent=agent, hook_env=env)
            self.assertEqual(data["agent"], agent)
            self.assertEqual(data["herdr_terminal"], "t19")
            self.assertEqual(data["herdr_scope"], agent)
            self.assertEqual(data["herdr_socket"], "/tmp/test-core.sock")
            self.classified()
            self.event("PreToolUse", agent=agent, hook_env=env, tool_name="Read")
        self.assertEqual(self.hc_calls.read_text().splitlines(), ["call", "call"])

    def test_herdr_worker_is_dropped_and_cached_even_without_labels(self):
        env = self.herdr("t1j", {"terminals": [{"address": "t1j", "parent": "t19"}]})
        self.assert_dropped("SessionStart", hook_env=env)
        self.assertEqual(self.classified(), ["worker"])
        for agent in ("claude", "codex"):
            self.assert_dropped("PreToolUse", agent=agent, hook_env=env, tool_name="Bash")
            self.assert_dropped("Stop", agent=agent, hook_env=env)
        self.assertEqual(self.hc_calls.read_text().splitlines(), ["call"])

    def test_herdr_unknown_duplicate_malformed_and_failed_lookups_fail_closed(self):
        cases = [({}, None), ({"terminals": []}, None),
                 ({"terminals": [{"address": "t12"}]}, None),
                 ({"terminals": [{"address": "t19"}] * 2}, None),
                 ({"terminals": [{"address": "t19", "parent": False}]}, None),
                 (None, "printf 'broken json'\n"), (None, "exit 1\n")]
        for index, (snapshot, body) in enumerate(cases):
            with self.subTest(index=index):
                env = self.herdr(snapshot=snapshot, body=body)
                env["HC_SCOPE"] = str(index)
                self.assert_dropped("Stop", hook_env=env)
                self.assertTrue(all(value == "worker" for value in self.classified()))

    def test_herdr_slow_lookup_is_detached_bounded_and_single_flight(self):
        env = self.herdr(body='sleep 3\ncat "$HOME/hc.json"\n')
        started = time.monotonic()
        self.run_event("SessionStart", hook_env=env)
        self.assertLess(time.monotonic() - started, 0.75)
        self.assert_dropped("PreToolUse", hook_env=env)
        self.assertEqual(self.classified(), ["worker"])
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertEqual(self.hc_calls.read_text().splitlines(), ["call"])

    def test_herdr_missing_jq_or_hc_fails_closed(self):
        env = self.herdr()
        bin_dir = self.home / "bin"
        for program in ("sh", "cat", "cksum", "tr"):
            (bin_dir / program).symlink_to(shutil.which(program))
        env["PATH"] = str(bin_dir)
        self.assert_dropped("Stop", hook_env=env)
        self.assertFalse(self.hc_calls.exists())
        (bin_dir / "jq").symlink_to(shutil.which("jq"))
        (bin_dir / "hc").unlink()
        self.assert_dropped("Stop", hook_env=env)
        self.assertFalse(self.hc_calls.exists())

    def test_herdr_cache_is_scoped_to_launch_and_core(self):
        env = self.herdr()
        self.event("Stop", hook_env=env)
        self.classified()
        env = self.herdr(snapshot={"terminals": [{"address": "t19", "parent": "t12"}]})
        for change in ({"HC_SCOPE": "launch-2"}, {"HC_TERMINAL_SOCKET": "/tmp/other-core.sock"}):
            self.assert_dropped("Stop", hook_env={**env, **change})
            self.classified()
        self.assertEqual(self.hc_calls.read_text().splitlines(), ["call"] * 3)

    def test_herdr_invalid_terminal_id_is_dropped(self):
        self.assert_dropped("Stop", hook_env=self.herdr("../../escape"))
        self.assertFalse(self.hc_calls.exists())

    def test_subagent_events_are_dropped(self):
        # agent_id applies to tool events; lifecycle markers must also drop
        # when the agent_id is missing. Matches Claude's documented payloads.
        for agent in ("claude", "codex"):
            for name in ("SubagentStart", "SubagentStop"):
                self.assert_dropped(name, agent=agent)
            for name in ("PreToolUse", "PostToolUse", "Stop", "SessionEnd"):
                self.assert_dropped(name, agent=agent, agent_id="agent-abc123",
                                    agent_type="Explore", tool_name="Read")

    def test_top_level_named_agent_and_agent_tool_are_allowed(self):
        data = self.event("PreToolUse", agent="claude", agent_type="reviewer",
                          tool_name="Agent", tool_input={"agent_id": "resume-child"})
        self.assertEqual(data["tool"], "Agent")
        self.assertEqual(data["herdr_terminal"], "")

    def test_trail_is_opt_in_and_legacy_disable_still_wins(self):
        self.assertFalse(self.event("Stop")["trail"])
        self.assertTrue(self.event("Stop", hook_env={"CLAWDEX_TRAIL": "1"})["trail"])
        self.assertFalse(self.event("Stop", hook_env={"CLAWDEX_TRAIL": "1", "CLAWDEX_NO_TRAIL": "1"})["trail"])
        self.assertFalse((self.home / ".clawdex/hook-trail.log").exists())

    def test_codex_native_tools(self):
        for tool, text, row in (("apply_patch", "Editing files", 7),
                                ("update_plan", "Updating the plan", 8),
                                ("spawn_agent", "Running a subagent…", 7)):
            data = self.event("PreToolUse", tool_name=tool, tool_input={})
            self.assertEqual((data["agent"], data["row"], data["text"]), ("codex", row, text))

    def test_escaped_payload_and_nested_metadata(self):
        transcript = str(self.home / 'a "quoted" rollout.jsonl')
        data = self.event("PreToolUse", tool_name="Bash", transcript_path=transcript,
                          tool_input={"command": 'echo "hi"', "cwd": "/wrong", "tool_name": "wrong"})
        self.assertEqual(data["text"], 'echo "hi"')
        self.assertEqual(data["tool"], "Bash")
        self.assertEqual(data["transcript"], transcript)
        self.assertEqual(data["root"], str(self.home))

    def test_claude_session_keeps_launch_project_after_cd(self):
        launch = self.home / "appcopy"
        other = self.home / "demo-redate-issues"
        for repo in (launch, other):
            (repo / ".git").mkdir(parents=True)
        (other / "src").mkdir()
        data = self.event("PreToolUse", agent="claude", project_dir=str(launch),
                          cwd=str(other / "src"), tool_name="Bash", tool_input={"command": "ls"})
        self.assertEqual((data["source"], data["root"]), ("appcopy", str(launch)))
        # Codex can inherit CLAUDE_PROJECT_DIR from a parent Claude; it keeps its cwd.
        data = self.event("PreToolUse", agent="codex", project_dir=str(launch),
                          cwd=str(other / "src"), tool_name="Bash", tool_input={"command": "ls"})
        self.assertEqual(data["source"], "demo-redate-issues")

    def test_interrupt_and_session_end_release_work(self):
        for name in ("Interrupt", "SessionEnd"):
            data = self.event(name)
            self.assertEqual((data["event"], data["row"], data["mode"]), (name, 0, "release"))

    def test_session_identity_and_resume_source_survive_translation(self):
        data = self.event("SessionStart", session_id='session-"quoted"', source="resume", turn_id="turn-123")
        self.assertEqual(data["session_id"], 'session-"quoted"')
        self.assertEqual(data["session_source"], "resume")
        self.assertEqual(data["turn_id"], "turn-123")
        self.assertEqual(data["source"], self.home.name)

    def test_claude_still_uses_original_mapping(self):
        data = self.event("PreToolUse", agent="claude", tool_name="Read",
                          tool_input={"file_path": "/tmp/example.swift"})
        self.assertEqual((data["agent"], data["row"], data["text"]),
                         ("claude", 8, "Reading example.swift"))


if __name__ == "__main__":
    unittest.main()
