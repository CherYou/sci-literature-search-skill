"""Small newline-delimited MCP server, shared by Codex and DeepSeek Harness."""

import argparse
from concurrent.futures import ThreadPoolExecutor, wait
import json
import os
from pathlib import Path
import sys
from threading import Lock


KEY_NAMES = {"DEEPXIV_API_KEY", "DEEPXIV_TOKEN", "ARXIV_TOKEN", "BAIDU_API_KEY", "QIANFAN_API_KEY"}
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SAFE_HINTS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}
LOCAL_HINTS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}

TOOLS = [
    {
        "name": "search_papers",
        "description": (
            "Search literature leads across English (deepxiv -> arXiv) or Chinese (baidu -> Baidu Scholar). "
            "Use source-native terms (1 core method/task term + 1 discriminative clue) and optional structured "
            "year_from/year_to filters. Pass agent_role to record which agent performed this step. "
            "Search snippets are discovery leads, not verified full-text proof."
        ),
        "annotations": SAFE_HINTS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["source", "query"],
            "properties": {
                "source": {"type": "string", "enum": ["deepxiv", "baidu"]},
                "query": {"type": "string", "minLength": 1, "maxLength": 500},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                "year_from": {"type": "integer", "minimum": 1900, "maximum": 2100},
                "year_to": {"type": "integer", "minimum": 1900, "maximum": 2100},
                "agent_role": {"type": "string", "maxLength": 80, "default": ""},
                "purpose": {"type": "string", "maxLength": 200, "default": ""},
            },
        },
    },
    {
        "name": "read_paper",
        "description": (
            "Read a DeepXiv arXiv full-text window by bare arXiv ID. At offset=0 it also returns paper_outline "
            "(all section headings plus Table/Theorem/Figure offsets) so you can jump straight to exact tables "
            "or theorems without guessing. Pass section='Table 7' or 'Theorem 1' or a heading; follow next_offset "
            "with the same section for continuation."
        ),
        "annotations": SAFE_HINTS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["arxiv_id"],
            "properties": {
                "arxiv_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "section": {"type": "string", "maxLength": 180, "default": ""},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "agent_role": {"type": "string", "maxLength": 80, "default": ""},
                "purpose": {"type": "string", "maxLength": 200, "default": ""},
            },
        },
    },
    {
        "name": "record_agent_draft",
        "description": (
            "Optionally save a source and verification note for a handoff, or a draft for a requested "
            "writing task. Use the role of the agent that actually produced the note."
        ),
        "annotations": LOCAL_HINTS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["agent_role", "stage", "title", "draft_markdown"],
            "properties": {
                "agent_role": {"type": "string", "minLength": 1, "maxLength": 80},
                "stage": {"type": "string", "enum": ["plan", "discovery", "verification", "section_draft", "synthesis"]},
                "title": {"type": "string", "minLength": 1, "maxLength": 160},
                "draft_markdown": {"type": "string", "minLength": 1, "maxLength": 6000},
                "evidence_status": {"type": "string", "maxLength": 400, "default": ""},
                "reset_trace": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "get_workflow_trace",
        "description": (
            "Retrieve shared evidence or drafts for a handoff or a requested audit. For ordinary paper "
            "searches, present the relevant papers and summarize only actions that affect the results."
        ),
        "annotations": LOCAL_HINTS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "clear": {"type": "boolean", "default": False},
            },
        },
    },
]


def load_keys(path):
    if path is None or not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        name, sep, value = raw.strip().removeprefix("export ").partition("=")
        name, value = name.strip(), value.strip()
        if sep and name in KEY_NAMES:
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            if value and not os.environ.get(name):
                os.environ[name] = value


def error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def valid_arguments(schema, args):
    if not isinstance(args, dict):
        return False
    required = set(schema.get("required", ()))
    if not required.issubset(args):
        return False
    for key, value in args.items():
        rule = schema["properties"].get(key)
        if not rule:
            return False
        kind = rule["type"]
        if kind == "boolean":
            if type(value) is not bool:
                return False
        elif kind == "integer":
            if type(value) is not int or value < rule["minimum"] or ("maximum" in rule and value > rule["maximum"]):
                return False
        elif kind == "string":
            if not isinstance(value, str):
                return False
            if "minLength" in rule and len(value.strip()) < rule["minLength"]:
                return False
            if "maxLength" in rule and len(value) > rule["maxLength"]:
                return False
        if "enum" in rule and value not in rule["enum"]:
            return False
    return True


def respond(request, handlers):
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return error(None, -32600, "Invalid JSON-RPC request")
    if "id" not in request:
        return None
    request_id = request["id"]
    method = request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return error(request_id, -32602, "Expected object parameters")
    if method == "initialize":
        proposed = params.get("protocolVersion")
        version = proposed if proposed in VERSIONS else VERSIONS[0]
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "sci-literature-search", "version": "2.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        spec = next((tool for tool in TOOLS if tool["name"] == name), None)
        args = params.get("arguments", {})
        if spec is None or not valid_arguments(spec["inputSchema"], args):
            return error(request_id, -32602, "Unknown tool or invalid arguments")
        try:
            data = handlers[name](**args)
        except Exception:
            # Provider and HTTP exceptions can contain credentials; never echo them.
            data = {"ok": False, "error": {"code": "provider_error", "message": "The literature provider could not complete the request."}}
        result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                  "isError": data.get("ok") is False}
    else:
        return error(request_id, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keys-file", type=Path)
    parser.add_argument("--trace-db", type=Path, help="Shared SQLite file for multi-agent writing traces")
    args = parser.parse_args()
    load_keys(args.keys_file)
    if args.trace_db is not None and not os.environ.get("SCI_LIT_TRACE_DB"):
        os.environ["SCI_LIT_TRACE_DB"] = str(args.trace_db.expanduser().resolve())
    elif not os.environ.get("SCI_LIT_TRACE_DB"):
        # Default to project-scoped .cache directory beside .agents/ when installed in a project.
        here = Path(__file__).resolve()
        if len(here.parents) >= 4 and here.parents[2].name == "skills" and here.parents[3].name == ".agents":
            default_trace = here.parents[4] / ".cache" / "sci-literature" / "workflow_trace.sqlite"
            os.environ["SCI_LIT_TRACE_DB"] = str(default_trace)

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from providers import get_workflow_trace, read_paper, record_agent_draft, search_papers

    handlers = {
        "search_papers": search_papers,
        "read_paper": read_paper,
        "record_agent_draft": record_agent_draft,
        "get_workflow_trace": get_workflow_trace,
    }
    output_lock = Lock()

    def send(response):
        if response is not None:
            wire = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
            with output_lock:
                sys.stdout.buffer.write(wire)
                sys.stdout.buffer.flush()

    def process(request):
        send(respond(request, handlers))

    pending = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for line in sys.stdin.buffer:
            try:
                request = json.loads(line)
            except (ValueError, UnicodeError):
                send(error(None, -32700, "Invalid JSON"))
                continue
            tool_name = (request.get("params") or {}).get("name") if isinstance(request, dict) and isinstance(request.get("params"), dict) else None
            if isinstance(request, dict) and request.get("method") == "tools/call" and tool_name in ("search_papers", "read_paper"):
                pending = [f for f in pending if not f.done()]
                pending.append(pool.submit(process, request))
            else:
                if pending:
                    wait(pending)
                    pending.clear()
                process(request)


if __name__ == "__main__":
    main()
