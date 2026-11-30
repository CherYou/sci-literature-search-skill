import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import install  # noqa: E402
sys.path.insert(0, str(ROOT / install.SKILL / "scripts"))
from server import load_keys  # noqa: E402


class HostSetupTests(unittest.TestCase):
    def test_only_requested_providers_are_loaded_from_shared_server_config(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"BAIDU_API_KEY": "existing"}, clear=True):
            path = Path(tmp) / "server.env"
            path.write_text("export ARXIV_TOKEN='allowed'\nBAIDU_API_KEY=file-value\nUNRELATED_SECRET=ignored", encoding="utf-8")
            load_keys(path)
            self.assertEqual(os.environ.get("ARXIV_TOKEN"), "allowed")
            self.assertEqual(os.environ.get("BAIDU_API_KEY"), "existing")
            self.assertNotIn("UNRELATED_SECRET", os.environ)

    def test_both_hosts_use_same_server_and_existing_project_settings_survive(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "研究 project"
            codex = project / ".codex/config.toml"
            codex.parent.mkdir(parents=True)
            original = b'# local settings\nmodel = "local-model"\n'
            codex.write_bytes(original)
            existing_patch = project / "cordis.patch.yml"
            existing_patch.write_text("# my patch\n", encoding="utf-8")
            key_path = Path(tmp) / "private.keys"
            key_path.write_text("BAIDU_API_KEY=fake-only-for-test", encoding="utf-8")
            config, dsh = install.install(project, key_path)
            self.assertEqual(dsh.name, "sci-literature.patch.yml")
            self.assertEqual(existing_patch.read_text(encoding="utf-8"), "# my patch\n")
            codex_bytes = config.read_bytes()
            self.assertTrue(codex_bytes.startswith(original))
            codex_registration = tomllib.loads(codex_bytes.decode("utf-8"))["mcp_servers"][install.SERVER]
            overlay = json.loads(dsh.read_text(encoding="utf-8"))
            dsh_registration = overlay[0]["insert"][0]["config"]
            skill_dirs = next(entry["config"]["customSkillDirs"] for entry in overlay if entry.get("id") == "skill-filesystem")
            self.assertTrue(any((Path(folder) / install.SKILL.name / "SKILL.md").is_file() for folder in skill_dirs))
            self.assertEqual(dsh_registration["args"], codex_registration["args"])
            self.assertEqual(dsh_registration["command"], codex_registration["command"])
            self.assertIn("--trace-db", codex_registration["args"])
            self.assertNotIn("fake-only-for-test", dsh.read_text(encoding="utf-8") + codex_bytes.decode("utf-8"))
            install.install(project, key_path)
            self.assertEqual(config.read_bytes(), codex_bytes)

    def test_partial_private_file_only_prompts_for_missing_provider(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            key_path = Path(tmp) / "keys"
            key_path.write_bytes(b'export ARXIV_TOKEN="fake-a"\nOTHER=preserve')
            with patch.object(install, "getpass", return_value="fake-b") as prompt:
                install.create_keys(key_path)
                install.create_keys(key_path)
            self.assertEqual(prompt.call_count, 1)
            self.assertIn("BAIDU_API_KEY", prompt.call_args.args[0])
            self.assertEqual(key_path.read_text(encoding="utf-8").splitlines(), ['export ARXIV_TOKEN="fake-a"', "OTHER=preserve", "BAIDU_API_KEY=fake-b"])

    def test_cross_host_stdio_four_tools_and_writing_ledger_roundtrip(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            keys = project / "absent.env"
            config, _ = install.install(project, keys)
            registration = tomllib.loads(config.read_text(encoding="utf-8"))["mcp_servers"][install.SERVER]
            requests = [
                {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/list"},
                {"id": 3, "method": "tools/call", "params": {"name": "search_papers", "arguments": {"source": "baidu", "query": "AI", "agent_role": "中文Agent"}}},
                {"id": 4, "method": "tools/call", "params": {"name": "search_papers", "arguments": {"source": "baidu", "query": "AI", "limit": True}}},
                {"id": 5, "method": "tools/call", "params": {
                    "name": "record_agent_draft",
                    "arguments": {
                        "agent_role": "协调规划Agent",
                        "stage": "plan",
                        "title": "研究拆解",
                        "draft_markdown": "中英文双路并行探索与表图核验",
                        "reset_trace": True,
                    },
                }},
                {"id": 6, "method": "tools/call", "params": {"name": "get_workflow_trace", "arguments": {"clear": False}}},
            ]
            wire = "\n".join(json.dumps({"jsonrpc": "2.0", **req}) for req in requests) + "\n"
            env = {k: v for k, v in os.environ.items() if k not in install.KEY_NAMES}
            p = subprocess.run(
                [registration["command"], *registration["args"]],
                input=wire,
                capture_output=True,
                encoding="utf-8",
                env=env,
                cwd=project,
                timeout=15,
                check=True,
            )
            rows = {r["id"]: r for r in map(json.loads, p.stdout.splitlines())}
            self.assertEqual(rows.keys(), {1, 2, 3, 4, 5, 6})
            self.assertEqual(rows[1]["result"]["protocolVersion"], "2025-06-18")
            tools = rows[2]["result"]["tools"]
            self.assertEqual({t["name"] for t in tools}, {"search_papers", "read_paper", "record_agent_draft", "get_workflow_trace"})
            self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
            self.assertTrue(rows[3]["result"]["isError"])
            self.assertFalse(json.loads(rows[3]["result"]["content"][0]["text"])["ok"])
            self.assertEqual(rows[4]["error"]["code"], -32602)
            draft_res = json.loads(rows[5]["result"]["content"][0]["text"])
            self.assertTrue(draft_res["ok"] and draft_res["recorded"])
            trace_res = json.loads(rows[6]["result"]["content"][0]["text"])
            self.assertEqual(trace_res["draft_count"], 1)
            self.assertIn("协调规划Agent", trace_res["markdown"])



if __name__ == "__main__":
    unittest.main()
