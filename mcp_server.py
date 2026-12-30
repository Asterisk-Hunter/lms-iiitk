#!/usr/bin/env python3
"""
lms-iiitk MCP server - exposes the lms-iiitk CLI as Model Context Protocol tools.

Python 3.9+, standard library only. Speaks MCP over stdio (newline-delimited
JSON-RPC 2.0 on stdin/stdout; diagnostics go to stderr).

    python mcp_server.py            # run the stdio server
    python mcp_server.py --list-tools
    python mcp_server.py --version

Every tool shells out to lms.py (next to this file) with --compact and returns the
CLI's JSON output verbatim as MCP text content. Credentials / session handling are
identical to the CLI: LMS_USERNAME + LMS_PASSWORD env vars, session cache at
~/.lms-iiitk/session.json.

Tools are read-only except lms_submit, which is a DRY-RUN unless the caller passes
confirm=true (and the CLI then requires its own --confirm flag).

Example claude_desktop_config.json:
    {"mcpServers": {"lms-iiitk": {
        "command": "python3",
        "args": ["/path/to/mcp_server.py"],
        "env": {"LMS_USERNAME": "2024BCSxxxx", "LMS_PASSWORD": "..."}
    }}}
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

try:
    import lms as _lms
    VERSION = _lms.VERSION
except Exception:  # pragma: no cover - lms.py missing
    VERSION = "1.1.0"

SERVER_NAME = "lms-iiitk"
DEFAULT_PROTOCOL = "2024-11-05"
CALL_TIMEOUT = 300

INSTRUCTIONS = (
    "IIIT Kottayam UG LMS (Moodle) connector. Start with lms_deadlines to find pending work, "
    "lms_assignment / lms_download to read assignment PDFs, lms_materials to bulk-fetch course "
    "files. lms_submit is a dry-run unless confirm=true: only pass confirm=true after the user "
    "has explicitly reviewed the dry-run plan and asked you to submit. Credentials come from "
    "LMS_USERNAME and LMS_PASSWORD env vars."
)


def _obj(props: dict, required: list | None = None) -> dict:
    schema = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


def _s(desc: str) -> dict:
    return {"type": "string", "description": desc}


def _i(desc: str) -> dict:
    return {"type": "integer", "description": desc}


def _b(desc: str) -> dict:
    return {"type": "boolean", "description": desc}


# Tool catalog. Each entry: name, description, inputSchema, and an argv builder that maps the
# JSON arguments to CLI flags: [(param, flag_or_None_for_positional, kind)].
TOOLS = [
    {
        "name": "lms_whoami",
        "description": "Check the LMS login. Returns userid, name, authenticated, session_saved_at.",
        "inputSchema": _obj({}),
        "command": "whoami", "args": [],
    },
    {
        "name": "lms_login",
        "description": "Force a fresh LMS login (uses LMS_USERNAME/LMS_PASSWORD env vars) and save the session.",
        "inputSchema": _obj({}),
        "command": "login", "args": [],
    },
    {
        "name": "lms_logout",
        "description": "Delete the cached LMS session file on this machine.",
        "inputSchema": _obj({}),
        "command": "logout", "args": [],
    },
    {
        "name": "lms_courses",
        "description": "List enrolled LMS courses with current/past status and course ids.",
        "inputSchema": _obj({
            "classification": {"type": "string", "enum": ["all", "inprogress", "future", "past"],
                               "description": "Filter (default all)"},
        }),
        "command": "courses", "args": [("classification", "--classification", "str")],
    },
    {
        "name": "lms_course",
        "description": "Course sections and activities (assign, quiz, forum, resource, folder, url, feedback) with dates and links.",
        "inputSchema": _obj({"course_id": _i("Moodle course id (from lms_courses)")}, ["course_id"]),
        "command": "course", "args": [("course_id", None, "str")],
    },
    {
        "name": "lms_deadlines",
        "description": "Upcoming/overdue assignments and quizzes with submission state, time remaining and grading status. Primary tool for 'what is due / pending'.",
        "inputSchema": _obj({
            "days": _i("Look ahead N days (default 60)"),
            "past_days": _i("Include items due up to N days ago (default 7)"),
            "course": _i("Only this course id"),
            "all_courses": _b("Include old semester courses too"),
            "no_status": _b("Skip fetching submission status per assignment (faster)"),
        }),
        "command": "deadlines", "args": [
            ("days", "--days", "str"), ("past_days", "--past-days", "str"),
            ("course", "--course", "str"), ("all_courses", "--all-courses", "flag"),
            ("no_status", "--no-status", "flag"),
        ],
    },
    {
        "name": "lms_assignment",
        "description": "Assignment details: opened/due dates, submission status, attachments (question PDFs) to download, description, submitted files.",
        "inputSchema": _obj({"cmid": _s("Course-module id or /mod/assign/view.php?id=... URL")}, ["cmid"]),
        "command": "assignment", "args": [("cmid", None, "str")],
    },
    {
        "name": "lms_download",
        "description": "Download an LMS file (assignment attachment, resource, submission, pluginfile URL or /mod/resource/view.php?id=...). Refuses non-LMS URLs and HTML pages. Returns the local path and byte count.",
        "inputSchema": _obj({
            "target": _s("LMS URL or path (pluginfile.php/..., /mod/resource/view.php?id=...)"),
            "out": _s("Exact output file path"),
            "dir": _s("Directory to save into (default: current directory of the server process)"),
            "force": _b("Also save when the response is HTML"),
        }, ["target"]),
        "command": "download", "args": [
            ("target", None, "str"), ("out", "--out", "str"), ("dir", "--dir", "str"),
            ("force", "--force", "flag"),
        ],
    },
    {
        "name": "lms_announcements",
        "description": "Course announcement forums that have posts, with recent discussions.",
        "inputSchema": _obj({
            "all_courses": _b("Include old semester courses too"),
            "verbose": _b("Include forums with zero posts"),
        }),
        "command": "announcements", "args": [
            ("all_courses", "--all-courses", "flag"), ("verbose", "--verbose", "flag"),
        ],
    },
    {
        "name": "lms_grades",
        "description": "Grade overview across all enrolled courses.",
        "inputSchema": _obj({}),
        "command": "grades", "args": [],
    },
    {
        "name": "lms_calendar",
        "description": "Calendar events for a month (default: current month).",
        "inputSchema": _obj({
            "month": _s("YYYY-MM (default current month)"),
            "course": _i("Course id (default all)"),
        }),
        "command": "calendar", "args": [("month", "--month", "str"), ("course", "--course", "str")],
    },
    {
        "name": "lms_notifications",
        "description": "Recent Moodle notifications (submission receipts, grading, forum posts) and unread count.",
        "inputSchema": _obj({"limit": _i("How many notifications, 1-50 (default 20)")}),
        "command": "notifications", "args": [("limit", "--limit", "str")],
    },
    {
        "name": "lms_ical_url",
        "description": "Generate the Moodle iCal subscription URL. Contains a per-user secret token - treat like a password, never log or share it.",
        "inputSchema": _obj({
            "what": _s("all|courses|categories|groups|user (default all)"),
            "period": _s("recentupcoming|weeknow|monthnow|monthnext (default recentupcoming)"),
        }),
        "command": "ical-url", "args": [("what", "--what", "str"), ("period", "--period", "str")],
    },
    {
        "name": "lms_read",
        "description": "Read any LMS page as the logged-in user and return readable text (+ optional links). Use for forum threads, folder pages, feedback, etc.",
        "inputSchema": _obj({
            "target": _s("LMS path or URL"),
            "max_chars": _i("Max characters of text (default 8000)"),
            "links": _b("Also list links on the page"),
        }, ["target"]),
        "command": "read", "args": [
            ("target", None, "str"), ("max_chars", "--max-chars", "str"), ("links", "--links", "flag"),
        ],
    },
    {
        "name": "lms_materials",
        "description": "List every resource/folder file in a course, with optional bulk download into a directory.",
        "inputSchema": _obj({
            "course_id": _i("Moodle course id"),
            "download": _s("Directory to download all resource and folder files into"),
        }, ["course_id"]),
        "command": "materials", "args": [
            ("course_id", None, "str"), ("download", "--download", "str"),
        ],
    },
    {
        "name": "lms_quiz",
        "description": "Quiz landing-page info: open/close window, attempts allowed, intro, attempt/review links.",
        "inputSchema": _obj({"cmid": _s("Course-module id or /mod/quiz/view.php?id=... URL")}, ["cmid"]),
        "command": "quiz", "args": [("cmid", None, "str")],
    },
    {
        "name": "lms_messages",
        "description": "Moodle message conversations with the latest messages in each (read-only).",
        "inputSchema": _obj({
            "limit": _i("Messages per conversation (default 3, max 20)"),
            "unread": _b("Only unread conversations"),
        }),
        "command": "messages", "args": [("limit", "--limit", "str"), ("unread", "--unread", "flag")],
    },
    {
        "name": "lms_submit",
        "description": (
            "Upload file(s) to an assignment on the LMS. DRY-RUN BY DEFAULT (shows the plan, files, "
            "constraints and existing draft files without changing anything). Set confirm=true ONLY "
            "after the user has explicitly asked to submit and reviewed the dry-run plan; the server "
            "then runs `submit --confirm`. Already-submitted assignments are refused unless "
            "resubmit=true. --replace swaps out pre-existing draft files in the editor."
        ),
        "inputSchema": _obj({
            "cmid": _s("Assignment course-module id or /mod/assign/view.php?id=... URL"),
            "files": {"type": "array", "items": {"type": "string"},
                      "description": "Absolute paths of files to submit (repeatable in CLI)"},
            "replace": _b("Replace any existing draft files in the editor with these files"),
            "resubmit": _b("Allow replacing files of an already-submitted assignment"),
            "confirm": _b("Actually upload and submit on the LMS (default false = dry-run)"),
        }, ["cmid", "files"]),
        "command": "submit",
        "args": [
            ("cmid", None, "str"), ("files", "--file", "list"),
            ("replace", "--replace", "flag"), ("resubmit", "--resubmit", "flag"),
            ("confirm", "--confirm", "flag"),
        ],
    },
]

TOOLS_BY_NAME = {t["name"]: t for t in TOOLS}


def lms_script_path() -> str:
    """Locate lms.py next to this file (or via the imported lms module)."""
    here = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(here, "lms.py")
    if os.path.isfile(candidate):
        return candidate
    mod_file = getattr(_lms, "__file__", None)
    if mod_file and os.path.isfile(mod_file):
        return mod_file
    raise FileNotFoundError("lms.py not found next to mcp_server.py")


def build_argv(tool: dict, arguments: dict | None) -> list:
    """Map MCP JSON arguments to the lms.py CLI argument list (without --compact)."""
    arguments = arguments or {}
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    schema = tool["inputSchema"]
    allowed = set(schema.get("properties", {}).keys())
    unknown = sorted(set(arguments.keys()) - allowed)
    if unknown:
        raise ValueError("Unknown argument(s) for %s: %s" % (tool["name"], ", ".join(unknown)))
    for req in schema.get("required", []):
        if req not in arguments or arguments[req] in (None, ""):
            raise ValueError("Missing required argument: %s" % req)
    argv = [tool["command"]]
    for param, flag, kind in tool.get("args", []):
        if param not in arguments or arguments[param] is None:
            continue
        val = arguments[param]
        if kind == "flag":
            if bool(val) is True:
                argv.append(flag)
            continue
        if kind == "list":
            if not isinstance(val, list) or not val:
                raise ValueError("%s must be a non-empty array of strings" % param)
            for item in val:
                if not isinstance(item, str) or not item:
                    raise ValueError("%s must contain non-empty strings" % param)
                argv.extend([flag, item])
            continue
        if isinstance(val, bool):
            val = "true" if val else "false"
        sval = str(val)
        if flag is None:
            argv.append(sval)
        else:
            argv.extend([flag, sval])
    return argv


def run_cli(argv: list, timeout: int = CALL_TIMEOUT, script: str | None = None) -> tuple:
    """Run lms.py with argv + --compact. Returns (exit_code, stdout_text, stderr_text)."""
    script = script or lms_script_path()
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    cmd = [sys.executable, script] + argv + ["--compact"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return 1, json.dumps({"ok": False, "error": "timeout",
                              "message": "lms.py did not finish within %s seconds" % timeout}), ""
    except OSError as e:
        return 1, json.dumps({"ok": False, "error": "spawn_failed",
                              "message": "Could not run %s: %s" % (script, e)}), ""
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace").strip()
    return proc.returncode, out, err


def call_tool(name: str, arguments: dict | None, timeout: int = CALL_TIMEOUT,
              script: str | None = None) -> dict:
    """Execute one MCP tool call and return an MCP CallToolResult."""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        raise KeyError(name)
    try:
        argv = build_argv(tool, arguments)
    except ValueError as e:
        return {"content": [{"type": "text", "text": json.dumps(
            {"ok": False, "error": "invalid_arguments", "message": str(e)}, ensure_ascii=False)}],
            "isError": True}
    code, out, err = run_cli(argv, timeout=timeout, script=script)
    text = out
    is_error = code != 0
    if out:
        try:
            parsed = json.loads(out)
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                is_error = True
        except Exception:
            pass
    else:
        text = json.dumps({"ok": False, "error": "empty_output",
                           "message": err or "lms.py produced no output"}, ensure_ascii=False)
        is_error = True
    result = {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}
    if err and not out:
        result["content"].append({"type": "text", "text": err})
    return result


# --------------------------------------------------------------------------
# JSON-RPC / MCP stdio loop
# --------------------------------------------------------------------------

def _error(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_message(msg, timeout: int = CALL_TIMEOUT, script: str | None = None):
    """Handle one decoded JSON-RPC message. Returns a response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        req_id = msg.get("id") if isinstance(msg, dict) else None
        return _error(req_id, -32600, "Invalid Request")
    method = msg.get("method")
    params = msg.get("params") or {}
    is_notification = "id" not in msg
    req_id = msg.get("id")

    if is_notification:
        # notifications/initialized, notifications/cancelled, ... - nothing to answer
        return None

    if method == "initialize":
        proto = params.get("protocolVersion") if isinstance(params, dict) else None
        return {"jsonrpc": "2.0", "id": req_id, "result": {
            "protocolVersion": proto or DEFAULT_PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION},
            "instructions": INSTRUCTIONS,
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {
            "tools": [{"name": t["name"], "description": t["description"],
                       "inputSchema": t["inputSchema"]} for t in TOOLS],
        }}
    if method == "tools/call":
        if not isinstance(params, dict) or not params.get("name"):
            return _error(req_id, -32602, "Invalid params: 'name' is required")
        name = params.get("name")
        if name not in TOOLS_BY_NAME:
            return _error(req_id, -32602, "Unknown tool: %s" % name)
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return _error(req_id, -32602, "Invalid params: 'arguments' must be an object")
        result = call_tool(name, arguments or {}, timeout=timeout, script=script)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
    if method in ("shutdown", "exit"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    return _error(req_id, -32601, "Method not found: %s" % method)


def _write(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve(stdin=None, stdout=None, timeout: int = CALL_TIMEOUT, script: str | None = None) -> int:
    """Run the MCP stdio loop. Returns shell-style exit code."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    old_stdout = sys.stdout
    sys.stdout = stdout
    try:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
        for raw in stdin:
            line = (raw or "").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                _write(_error(None, -32700, "Parse error"))
                continue
            try:
                if isinstance(msg, list):
                    responses = []
                    for item in msg:
                        resp = handle_message(item, timeout=timeout, script=script)
                        if resp is not None:
                            responses.append(resp)
                    if responses:
                        _write(responses)
                    continue
                resp = handle_message(msg, timeout=timeout, script=script)
                if resp is not None:
                    _write(resp)
            except Exception as e:  # never die on a single bad message
                req_id = msg.get("id") if isinstance(msg, dict) else None
                _write(_error(req_id, -32603, "Internal error: %s: %s" % (type(e).__name__, e)))
    finally:
        sys.stdout = old_stdout
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="lms-iiitk-mcp",
        description="MCP stdio server exposing the lms-iiitk CLI as tools.",
    )
    p.add_argument("--version", action="version", version="lms-iiitk-mcp " + VERSION)
    p.add_argument("--list-tools", action="store_true", help="Print the tool catalog as JSON and exit")
    p.add_argument("--timeout", type=int, default=CALL_TIMEOUT, help="Per-tool timeout seconds")
    p.add_argument("--lms-script", help="Path to lms.py (default: next to this file)")
    args = p.parse_args(argv)
    if args.list_tools:
        print(json.dumps({"server": SERVER_NAME, "version": VERSION, "tool_count": len(TOOLS),
                          "tools": [{"name": t["name"], "description": t["description"],
                                     "inputSchema": t["inputSchema"]} for t in TOOLS]},
                         ensure_ascii=False, indent=2))
        return 0
    return serve(timeout=args.timeout, script=args.lms_script)


if __name__ == "__main__":
    sys.exit(main())
