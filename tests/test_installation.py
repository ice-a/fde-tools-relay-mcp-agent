"""Installer lifecycle tests use isolated homes, never live host configuration."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from handoff_mcp.paths import default_state_dir
from handoff_mcp.contracts import SERVER_VERSION, TOOL_DEFINITIONS
from scripts import setup


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="relay install ")
        self.addCleanup(self.temporary.cleanup)
        # Windows TEMP may use an 8.3 alias; the installer returns resolved paths.
        self.home = Path(self.temporary.name).resolve()
        self.skill = self.home / ".agents/skills/relay-mcp"
        self.state = self.home / ".agents/relay-mcp/state"
        self.config = self.home / ".claude.json"

    def cli(self, action, *arguments, expected=0):
        output, errors = io.StringIO(), io.StringIO()
        # Preserve Windows runtime variables (SystemRoot, PATH, etc.) for probes.
        with patch.dict(os.environ, {"HANDOFF_STATE_DIR": ""}), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = setup.main([action, "--home", str(self.home), *arguments])
        self.assertEqual(code, expected, errors.getvalue())
        return json.loads(output.getvalue()) if code == 0 else errors.getvalue()

    def write_config(self, value):
        self.config.write_text(json.dumps(value), encoding="utf-8")

    def make_source(self, directory, version=SERVER_VERSION):
        for name, data in setup.source_files(setup.ROOT).items():
            if name == "handoff_mcp/contracts.py":
                data = data.replace(f'SERVER_VERSION = "{SERVER_VERSION}"'.encode(), f'SERVER_VERSION = "{version}"'.encode())
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return directory

    def test_upgrade_old_install_keeps_registrations_state_and_unmanaged_files(self):
        old = self.make_source(self.home / "previous", "1.2.0")
        state = self.home / "自定 状态"
        custom = self.home / "自定 客户端.json"
        self.cli("install", "--source", str(old), "--client", "generic", "--config", str(custom), "--state-dir", str(state))
        self.cli("install", "--source", str(old), "--client", "claude")
        registry = self.home / ".agents/relay-mcp/install.json"
        kept = [custom, self.config, registry, self.home / ".claude/skills/relay-mcp/SKILL.md"]
        for path in (state / "notes.txt", self.skill / "personal.md"):
            path.write_text("keep me", encoding="utf-8")
            kept.append(path)
        snapshot = {path: path.read_bytes() for path in kept}
        args = ("--source", str(setup.ROOT))
        result = self.cli("update", "--check", *args)
        self.assertEqual((result["status"], result["installed_version"]), ("available", "1.2.0"))
        result = self.cli("update", *args)
        self.assertEqual((result["status"], result["installed_version"]), ("updated", SERVER_VERSION))
        self.assertTrue(result["restart_required"])
        self.assertTrue(result["probes"][0]["list_sessions"])
        self.assertEqual(result["clients"], ["claude", "generic"])
        self.assertEqual(result["state_dir"], str(state))
        self.assertEqual(snapshot, {path: path.read_bytes() for path in kept})
        self.assertFalse((state / ".dashboard").exists())
        repeat = self.cli("update", *args)
        self.assertEqual((repeat["status"], repeat["changed_files"], repeat["restart_required"]), ("current", 0, False))

    def test_upgrade_rejects_installed_source_and_conflicts(self):
        self.cli("install", "--client", "generic")
        error = self.cli("update", "--source", str(self.skill), expected=1)
        self.assertIn("已安装的副本", error)
        entry = self.skill / "server_entry.py"
        entry.write_text("# user code", encoding="utf-8")
        self.assertIn("本地改动", self.cli("update", "--source", str(setup.ROOT), expected=1))
        self.assertEqual(entry.read_text(), "# user code")

    def test_failed_installed_probe_rolls_back_files_and_manifest(self):
        old = self.make_source(self.home / "previous", "1.2.0")
        self.cli("install", "--source", str(old), "--client", "generic")
        marker = self.skill / ".relay-install.json"
        original = marker.read_bytes()
        with patch.object(setup, "probe", side_effect=[{"version":SERVER_VERSION}, ValueError("probe failed")]):
            self.assertIn("probe failed", self.cli("update", "--source", str(setup.ROOT), expected=1))
        self.assertEqual(marker.read_bytes(), original)
        self.assertEqual(self.cli("doctor", "--client", "generic")["clients"][0]["probe"]["version"], "1.2.0")

    @unittest.skipUnless(shutil.which("git"), "Git is needed to exercise the official update transport")
    def test_installed_mcp_updates_from_fixed_git_source(self):
        external = self.home / "shared skill storage"
        external.mkdir()
        self.skill.parent.parent.mkdir()
        if os.name == "nt":
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "New-Item -ItemType Junction -Path $env:RELAY_TEST_LINK -Target $env:RELAY_TEST_TARGET -ErrorAction Stop | Out-Null"],
                           env={**os.environ, "RELAY_TEST_LINK":str(self.skill.parent), "RELAY_TEST_TARGET":str(external)},
                           check=True, capture_output=True)
        else:
            self.skill.parent.symlink_to(external, target_is_directory=True)
        old = self.make_source(self.home / "old", "1.2.0")
        self.cli("install", "--source", str(old), "--client", "generic")
        upstream = self.make_source(self.home / "upstream")
        for args in (["init", "-b", "main"], ["add", "."],
                     ["-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture"]):
            subprocess.run(["git", *args], cwd=upstream, check=True, capture_output=True)
        # Redirect the exact official URL to a local Git fixture for an offline end-to-end test.
        environment = {**os.environ, "RELAY_DASHBOARD":"off", "HANDOFF_STATE_DIR":str(self.state), "PYTHONUTF8":"1",
                       "GIT_CONFIG_COUNT":"1", "GIT_CONFIG_KEY_0":f"url.{upstream.as_uri()}.insteadOf",
                       "GIT_CONFIG_VALUE_0":setup.REPOSITORY}
        def rpc(arguments):
            message = {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"update_relay","arguments":arguments}}
            proc = subprocess.run([sys.executable, str(self.skill / "server_entry.py")], cwd=self.home, env=environment,
                                  input=json.dumps(message) + "\n", capture_output=True, encoding="utf-8", timeout=25)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)["result"]
        self.assertTrue(rpc({"mode":"apply", "source":"untrusted"})["isError"])
        check = rpc({})
        self.assertFalse(check["isError"], check)
        self.assertEqual(check["structuredContent"]["installed_version"], "1.2.0")
        applied = rpc({"mode":"apply"})
        self.assertFalse(applied["isError"], applied)
        self.assertEqual(applied["structuredContent"]["installed_version"], SERVER_VERSION)
        self.assertEqual(len(applied["structuredContent"]["revision"]), 40)
        self.assertEqual(rpc({})["structuredContent"]["status"], "current")

    def test_install_is_shared_and_idempotent_preserves_other_settings(self):
        self.write_config({"mcpServers": {"other": {"command": "unrelated"}}, "theme": "dark"})
        first = self.cli("install", "--client", "claude", "--client", "cursor", "--client", "workbuddy")
        self.assertTrue((self.skill / "SKILL.md").is_file())
        self.assertTrue((self.skill / "handoff_mcp/web/app.js").is_file())
        self.assertFalse((self.skill / ".git").exists())
        self.assertFalse((self.skill / "tests").exists())
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["mcpServers"]["other"]["command"], "unrelated")
        entry = data["mcpServers"][setup.NAME]
        self.assertEqual(entry["args"], [str(self.skill / "server_entry.py")])
        self.assertEqual(entry["env"]["HANDOFF_STATE_DIR"], str(self.state))
        for client in ("claude", "cursor", "workbuddy"):
            bridge = self.home / ("." + client) / "skills/relay-mcp/SKILL.md"
            self.assertIn(str(self.skill / "SKILL.md"), bridge.read_text(encoding="utf-8"))
        before = self.config.read_bytes()
        second = self.cli("install", "--client", "claude", "--client", "cursor", "--client", "workbuddy")
        self.assertTrue(all(row["changed"] for row in first["clients"]))
        self.assertTrue(all(not row["changed"] for row in second["clients"]))
        self.assertEqual(self.config.read_bytes(), before)

    def test_conflicting_entry_is_rejected_before_runtime_copy(self):
        self.write_config({"mcpServers": {setup.NAME: {"command": "my-private-server"}}})
        before = self.config.read_bytes()
        self.cli("install", "--client", "claude", expected=1)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.skill.exists())

    def test_invalid_config_is_not_overwritten(self):
        self.config.write_text("{broken", encoding="utf-8")
        self.cli("install", "--client", "claude", expected=1)
        self.assertEqual(self.config.read_text(), "{broken")
        self.assertFalse(self.skill.exists())

    def test_replace_requires_flag_and_backs_up_original(self):
        self.write_config({"mcpServers": {setup.NAME: {"command": "old"}}, "keep": True})
        before = self.config.read_bytes()
        self.cli("install", "--client", "claude", "--replace")
        backups = list(self.home.glob(".claude.json.relay-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), before)
        self.assertTrue(json.loads(self.config.read_text(encoding="utf-8"))["keep"])

    def test_uninstall_removes_only_owned_registration_preserves_sessions(self):
        self.write_config({"mcpServers": {"other": {"command": "unrelated"}}, "keep": 42})
        self.cli("install", "--client", "claude")
        sentinel = self.state / "session.json"
        sentinel.write_text('{"keep":true}', encoding="utf-8")
        self.cli("uninstall", "--client", "claude")
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data, {"mcpServers": {"other": {"command": "unrelated"}}, "keep": 42})
        self.assertTrue(sentinel.exists())
        self.assertTrue((self.skill / "server_entry.py").exists())
        self.assertFalse((self.home / ".claude/skills/relay-mcp/SKILL.md").exists())
        self.cli("uninstall", "--client", "claude")

    def test_uninstall_does_not_remove_repurposed_entry_or_modified_bridge(self):
        self.cli("install", "--client", "claude")
        bridge = self.home / ".claude/skills/relay-mcp/SKILL.md"
        bridge.write_text("User modified skill", encoding="utf-8")
        self.cli("uninstall", "--client", "claude")
        self.assertEqual(bridge.read_text(), "User modified skill")
        self.cli("install", "--client", "claude", "--replace")
        self.write_config({"mcpServers": {setup.NAME: {"command": "different"}}})
        before = self.config.read_bytes()
        self.cli("uninstall", "--client", "claude", expected=1)
        self.assertEqual(self.config.read_bytes(), before)

    def test_modified_shared_runtime_requires_explicit_replace(self):
        self.cli("install", "--client", "generic")
        entry = self.skill / "server_entry.py"
        entry.write_text("# local edits\n", encoding="utf-8")
        self.cli("install", "--client", "generic", expected=1)
        self.assertEqual(entry.read_text(), "# local edits\n")
        self.cli("install", "--client", "generic", "--replace")
        backups = list(self.skill.glob("server_entry.py.relay-backup-*"))
        self.assertEqual(backups[0].read_text(), "# local edits\n")

    def test_unmanaged_install_directory_is_never_overwritten(self):
        self.skill.mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("another package", encoding="utf-8")
        self.cli("install", "--client", "generic", "--replace", expected=1)
        self.assertEqual((self.skill / "SKILL.md").read_text(), "another package")

    def test_custom_paths_with_spaces_and_unicode_and_doctor_real_stdio(self):
        agents = self.home / "共享 agents"
        config = self.home / "custom config.json"
        args = ("--client", "generic", "--agents-dir", str(agents), "--config", str(config))
        result = self.cli("install", *args)
        self.assertEqual(result["state_dir"], str(agents / "relay-mcp/state"))
        doctor = self.cli("doctor", *args)
        check = doctor["clients"][0]["probe"]
        self.assertTrue(check["stdio_initialize"])
        self.assertTrue(check["list_sessions"])
        self.assertFalse(check["host_connection_verified"])
        self.assertEqual(check["tools_count"], len(TOOL_DEFINITIONS))
        self.assertFalse((Path(result["state_dir"]) / ".dashboard").exists())

    def test_installed_installer_runs_without_source_cwd(self):
        self.cli("install", "--client", "generic")
        result = subprocess.run([sys.executable, "-X", "utf8", str(self.skill / "scripts/setup.py"),
                                 "doctor", "--client", "generic", "--home", str(self.home)],
                                cwd=self.home, capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["clients"][0]["probe"]["list_sessions"])

    def test_shared_state_cannot_silently_diverge_between_clients(self):
        self.cli("install", "--client", "claude")
        self.cli("install", "--client", "cursor", "--state-dir", str(self.home / "other"), expected=1)
        self.assertFalse((self.home / ".cursor/mcp.json").exists())

    def test_config_changed_after_preflight_is_not_overwritten(self):
        entry = {"command": sys.executable, "args": ["entry.py"], "env": {}}
        plan = setup.registration_plan("claude", self.config, self.home, self.skill, entry, None, False)
        self.config.write_text('{"new":true}', encoding="utf-8")
        with self.assertRaises(ValueError):
            setup.apply_registration(plan)
        self.assertEqual(self.config.read_text(), '{"new":true}')

    def test_default_state_prefers_shared_and_preserves_existing_legacy(self):
        with patch("handoff_mcp.paths.Path.home", return_value=self.home), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(default_state_dir(), self.state)
            legacy = self.home / ".workbuddy/relay-mcp/sessions"
            legacy.mkdir(parents=True)
            self.assertEqual(default_state_dir(), legacy)
            self.state.mkdir(parents=True)
            self.assertEqual(default_state_dir(), self.state)
            with patch.dict(os.environ, {"HANDOFF_STATE_DIR": str(self.home / "explicit")}):
                self.assertEqual(default_state_dir(), self.home / "explicit")

    @unittest.skipUnless(shutil.which("codex"), "Codex CLI is optional")
    def test_codex_native_cli_keeps_unrelated_toml_and_supports_lifecycle(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        config.write_text('# keep comment\nmodel = "my-model"\n\n[mcp_servers.other]\ncommand = "other"\n', encoding="utf-8")
        # Keep PATH for the host-native CLI but redirect its config with --home.
        def execute(action):
            process = subprocess.run([sys.executable, "-X", "utf8", str(setup.ROOT / "scripts/setup.py"),
                                      action, "--home", str(self.home), "--client", "codex"],
                                     env={k: v for k, v in os.environ.items() if k != "HANDOFF_STATE_DIR"},
                                     capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(process.returncode, 0, process.stderr)
            return json.loads(process.stdout)
        execute("install")
        execute("install")
        execute("doctor")
        execute("uninstall")
        text = config.read_text(encoding="utf-8")
        self.assertIn('# keep comment', text)
        self.assertIn('model = "my-model"', text)
        self.assertIn('[mcp_servers.other]', text)
        self.assertNotIn('[mcp_servers.relay-mcp]', text)


if __name__ == "__main__":
    unittest.main()
