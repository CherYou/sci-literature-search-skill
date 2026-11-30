"""Install the shared literature skill and project-local MCP configurations."""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import tomllib


ROOT = Path(__file__).resolve().parent
SKILL = Path(".agents/skills/sci-literature-search")
BUNDLE = ("SKILL.md", "scripts/providers.py", "scripts/server.py")
KEYS = Path.home() / ".config" / "sci-literature-search" / "keys.env"
SERVER = "sci_literature"
KEY_NAMES = ("DEEPXIV_API_KEY", "DEEPXIV_TOKEN", "ARXIV_TOKEN", "BAIDU_API_KEY", "QIANFAN_API_KEY")
APPROVED_TOOLS = ("search_papers", "read_paper", "record_agent_draft", "get_workflow_trace")


def create_keys(path):
    original = path.read_bytes() if path.exists() else None
    configured = set()
    for line in (original or b"").decode("utf-8-sig").splitlines():
        name, _, value = line.strip().removeprefix("export ").partition("=")
        if name.strip() in KEY_NAMES and value.strip().strip("'\""):
            configured.add(name.strip())
    values = {}
    for name, aliases in (("DEEPXIV_API_KEY", KEY_NAMES[:3]), ("BAIDU_API_KEY", KEY_NAMES[3:])):
        if configured.intersection(aliases):
            continue
        value = next((os.environ[k] for k in aliases if os.environ.get(k)), "")
        value = value or getpass(f"{name} (hidden, Enter to skip): ").strip()
        if value:
            if "\n" in value or "\r" in value:
                raise ValueError(f"{name} must be a single line")
            values[name] = value
        else:
            print(f"{name} is unset; run install.py --setup-keys with the same --keys-file to add it later.")
    if not values:
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if original is not None and path.read_bytes() != original:
        raise ValueError(f"Keys file changed during setup: {path}; retry.")
    flags = os.O_CREAT | os.O_EXCL if original is None else os.O_APPEND
    fd = os.open(path, flags | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        if original and not original.endswith(b"\n"):
            stream.write("\n")
        for name, value in values.items():
            stream.write(f"{name}={value}\n")


def install(project, keys_file, force_update_skill=False):
    project = project.expanduser().resolve()
    keys_file = keys_file.expanduser().resolve()
    trace_db = project / ".cache" / "sci-literature" / "workflow_trace.sqlite"
    args = [str(project / SKILL / "scripts/server.py"), "--keys-file", str(keys_file), "--trace-db", str(trace_db)]
    command = sys.executable
    conf = {"command": command, "args": args}
    # A JSON sequence is valid YAML, including Windows paths and non-ASCII names.
    patch = [{"insert": [{"id": "sci-literature-search", "name": "@deepseek-ai/dsh-mcp-client",
                          "config": {"serverName": SERVER, "transport": "stdio",
                                     "toolCallTimeoutMs": 180000, **conf}}]}]
    # Nested workspaces can sit below the Git root that Harness scans for skills.
    patch.append({"id": "skill-filesystem", "config": {"customSkillDirs": [str(project / SKILL.parent)]}})
    patch_bytes = (json.dumps(patch, ensure_ascii=False, indent=2) + "\n").encode()
    patch_file = project / "cordis.patch.yml"
    if patch_file.exists() and patch_file.read_bytes() != patch_bytes:
        patch_file = project / "sci-literature.patch.yml"

    desired = {project / SKILL / rel: (ROOT / SKILL / rel).read_bytes() for rel in BUNDLE}
    desired[patch_file] = patch_bytes
    if not force_update_skill:
        for path, content in desired.items():
            if path.exists() and path.read_bytes() != content:
                raise ValueError(f"Existing file differs: {path}. Choose an empty project or pass --update.")

    config_file = project / ".codex/config.toml"
    before = config_file.read_bytes() if config_file.exists() else b""
    current = tomllib.loads(before.decode("utf-8-sig")).get("mcp_servers", {}).get(SERVER)
    approvals = "".join(
        f'\n[mcp_servers.{SERVER}.tools.{tool}]\napproval_mode = "approve"\n'
        for tool in APPROVED_TOOLS
    )
    fragment = (
        f"\n[mcp_servers.{SERVER}]\ncommand = {json.dumps(command, ensure_ascii=False)}\n"
        f"args = {json.dumps(args, ensure_ascii=False)}\n"
        f"env_vars = {json.dumps(KEY_NAMES)}\ntool_timeout_sec = 180\n"
        + approvals
    )
    expected = tomllib.loads(fragment)["mcp_servers"][SERVER]
    if current is not None and current != expected:
        raise ValueError(f"Conflicting [{SERVER}] MCP registration in {config_file}")
    if current is None:
        tomllib.loads((before + fragment.encode()).decode("utf-8-sig"))

    # All conflict checks precede writes. Each resource is reproducible on retry.
    for path, content in desired.items():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(content)
        elif force_update_skill and path.read_bytes() != content:
            path.write_bytes(content)
    if current is None:
        config_file.parent.mkdir(parents=True, exist_ok=True)
        if not config_file.exists():
            with config_file.open("xb") as stream:
                stream.write(fragment.encode())
        else:
            with NamedTemporaryFile(dir=config_file.parent, delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(before + fragment.encode())
            try:
                if config_file.read_bytes() != before:
                    raise ValueError(f"Configuration changed during installation: {config_file}; retry.")
                tmp.chmod(config_file.stat().st_mode & 0o777)
                tmp.replace(config_file)
            finally:
                tmp.unlink(missing_ok=True)
    return config_file, patch_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=ROOT, help="Destination project (defaults to this package)")
    parser.add_argument("--keys-file", type=Path, default=KEYS, help="Private KEY=value file, read by both MCP subprocesses")
    parser.add_argument("--setup-keys", action="store_true", help="Fill missing provider keys from environment values or hidden prompts; preserve existing entries")
    parser.add_argument("--update", action="store_true", help="Update existing skill bundle files in destination project")
    options = parser.parse_args()
    keys = options.keys_file.expanduser().resolve()
    try:
        if options.setup_keys:
            create_keys(keys)
        codex, dsh = install(options.project, keys, force_update_skill=options.update)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Install failed: {exc}\n")
    print(f"Codex: {codex}\nDeepSeek Harness: {dsh}\nKeys file: {keys}")
    print(f'Open the destination project in Codex, or run: dsh web --patch "{dsh}"')


if __name__ == "__main__":
    main()
