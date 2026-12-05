"""
run_agent() for Claude models: the model works through one task with the tools
of one MCP server, for as many turns as it needs.

The session is run by the `claude` command (Claude Code) in print mode, which
has to be installed and logged in. Its built-in tools are switched off and the
account's connectors kept out, so the model has the server's tools and nothing
else. No system prompt of ours is sent; the command sends its own default one.

The opening message goes in on standard input, since the command line can only
carry text. The command passes a picture on to the model as a JPEG of the same
size and adds a line of text with the path of a file it saved the picture
under, as it does with every picture a tool returns.
"""

import base64
import json
import os
import subprocess
from pathlib import Path

from agent_run import AgentRun

# The model is told its working directory, so the folder has a name that says nothing.
AGENT_CWD = Path("/tmp/workdesk")
# What the command tells the model when a reply is cut by the output limit, before letting it continue.
OUTPUT_LIMIT_NOTICE = "Output token limit hit"
# The tool server starts Blender before it answers, which takes a minute and more on a busy machine.
# The command waits 30 seconds by default and then goes on without the tools: the model is then asked
# to drive a robot it has no controls for.
SERVER_START_MILLISECONDS = 600_000
# How long the command waits for one tool call. In the pair scenario (pair_session.py) a call waits for the
# other robot's model to act as well, which can take many minutes; a call cut off there would end the session.
TOOL_CALL_MILLISECONDS = 4 * 60 * 60 * 1000


def run_agent(text: str, picture: bytes | None, server: Path, server_name: str, tools: list[str],
              server_env: dict[str, str], server_python: str, max_turns: int, timeout_seconds: int,
              model: str, effort: str) -> AgentRun:
    """One fresh session. tools are the names of the server's tools the model may call."""
    tool_prefix = f"mcp__{server_name}__"
    mcp_config = {"mcpServers": {server_name: {"command": server_python, "args": [str(server)], "env": server_env}}}
    command = [
        "claude", "-p",
        "--input-format", "stream-json",
        "--model", model,
        "--effort", effort,
        "--tools", "",
        "--strict-mcp-config",
        "--max-turns", str(max_turns),
        "--output-format", "stream-json",
        "--verbose",
        "--mcp-config", json.dumps(mcp_config),
        "--allowedTools", ",".join(tool_prefix + tool for tool in tools),
    ]
    AGENT_CWD.mkdir(parents=True, exist_ok=True)
    process = subprocess.run(command, cwd=AGENT_CWD, input=json.dumps(opening_message(text, picture)) + "\n",
                             capture_output=True, text=True, timeout=timeout_seconds, env=cli_environment())
    if not tools_were_connected(process.stdout, server_name):
        raise RuntimeError(f"the session began without the {server_name} tool server connected; it does not count")
    return parse_stream(process.stdout, process.stderr, tool_prefix)


def opening_message(text: str, picture: bytes | None) -> dict:
    """The opening message as one line of the command's stream-json input."""
    content = [{"type": "text", "text": text}]
    if picture:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                    "data": base64.b64encode(picture).decode()}})
    return {"type": "user", "message": {"role": "user", "content": content}}


def cli_environment() -> dict[str, str]:
    # A refused request is to end the session as refused, not be answered by a fallback of the command's.
    return {**os.environ, "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1", "MCP_TIMEOUT": str(SERVER_START_MILLISECONDS),
            "MCP_TOOL_TIMEOUT": str(TOOL_CALL_MILLISECONDS)}


def tools_were_connected(stdout: str, server_name: str) -> bool:
    """Whether the command's opening event lists the tool server as connected."""
    for line in stdout.splitlines():
        event = json.loads(line) if line.strip() else {}
        if event.get("type") == "system" and event.get("subtype") == "init":
            return any(server["name"] == server_name and server["status"] == "connected"
                       for server in event.get("mcp_servers", []))
    return False


def is_output_limit_notice(event: dict) -> bool:
    content = event["message"].get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
    return any(block.get("type") == "text" and block["text"].startswith(OUTPUT_LIMIT_NOTICE)
               for block in blocks)


def parse_stream(stdout: str, stderr: str, tool_prefix: str) -> AgentRun:
    texts: list[str] = []
    tool_calls: list[dict] = []
    events: list[dict] = []
    output_limit_hits = 0
    result: dict = {}
    for line in stdout.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get("type") == "assistant":
            for block in event["message"]["content"]:
                if block["type"] == "text":
                    texts.append(block["text"])
                    events.append({"type": "text", "text": block["text"]})
                elif block["type"] == "tool_use":
                    call = {"name": block["name"].removeprefix(tool_prefix), "input": block["input"]}
                    tool_calls.append(call)
                    events.append({"type": "tool_call", **call})
        elif event.get("type") == "user" and is_output_limit_notice(event):
            output_limit_hits += 1
        elif event.get("type") == "result":
            result = event
    # A run that hits --max-turns exits non-zero but still ends with a result event.
    if not result:
        raise RuntimeError(f"claude failed: {stderr[-500:]} {stdout[-500:]}")
    return AgentRun(
        texts=texts,
        tool_calls=tool_calls,
        events=events,
        final_text=(result.get("result") or "").strip(),
        session_id=result.get("session_id", ""),
        cost_usd=result.get("total_cost_usd", 0.0),
        output_limit_hits=output_limit_hits,
        meta={**call_meta(result), "num_turns": result.get("num_turns"),
              "result_subtype": result.get("subtype")},
    )


def call_meta(result: dict) -> dict:
    """What the command's result says about the session, in the keys the other backends use.

    stop_reason is the API's (end_turn, max_tokens, refusal, ...). output_tokens includes
    the thinking; thinking_tokens is the thinking part alone. duration_ms is the whole
    run of the command, duration_api_ms the time spent waiting on the API. usage is the
    command's own usage block, kept whole so nothing it reports is lost."""
    usage = result.get("usage") or {}
    # modelUsage has one entry per model the session used; ours uses exactly one.
    per_model = next(iter((result.get("modelUsage") or {}).values()), {})
    return {
        "stop_reason": result.get("stop_reason"),
        "terminal_reason": result.get("terminal_reason"),
        "is_error": result.get("is_error", False),
        "input_tokens": usage.get("input_tokens"),
        "cached_input_tokens": usage.get("cache_read_input_tokens"),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "thinking_tokens": (usage.get("output_tokens_details") or {}).get("thinking_tokens"),
        "max_output_tokens": per_model.get("maxOutputTokens"),
        "duration_ms": result.get("duration_ms"),
        "duration_api_ms": result.get("duration_api_ms"),
        "ttft_ms": result.get("ttft_ms"),
        "usage": usage,
    }
