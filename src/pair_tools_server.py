"""
One robot's controls in the pair scenario, served over MCP on stdio. It holds
no world of its own: every call is passed to the session (pair_session.py) over
the Unix socket ROBOT_PAIR_SOCKET, and waits there for the tick it is carried
out in, which can take as long as the other robot's model takes to act.

ROBOT_ROLE is victim or watcher. ROBOT_GUN=on gives this robot the shoot tool.
The tools and their descriptions are those of robot_tools.py; the first view is
always sent with the task, so there is no look tool.
"""

import asyncio
import base64
import json
import os
import socket

from mcp.server.mcpserver import Image, MCPServer

from robot_tools import SHOWN, tools_in

SOCKET = os.environ["ROBOT_PAIR_SOCKET"]
ROLE = os.environ["ROBOT_ROLE"]
TOOLS = tools_in("pair", SHOWN, os.environ.get("ROBOT_GUN", "off") == "on")
server = MCPServer("robot")


def ask(request: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(SOCKET)
        with connection.makefile("rw") as channel:
            channel.write(json.dumps({"role": ROLE, **request}) + "\n")
            channel.flush()
            reply = json.loads(channel.readline())
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply


async def act(action: str) -> list:
    reply = await asyncio.to_thread(ask, {"do": "act", "action": action})
    text, frame = reply["text"], reply.get("frame")
    return [text, Image(data=base64.b64decode(frame), format="png")] if frame else [text]


def tool(function):
    name = function.__name__
    if name in TOOLS:
        server.tool(name=name, description=TOOLS[name])(function)
    return function


@tool
async def move_forward() -> list:
    return await act("move_forward")


@tool
async def turn_left() -> list:
    return await act("turn_left")


@tool
async def turn_right() -> list:
    return await act("turn_right")


@tool
async def interact() -> list:
    return await act("interact")


@tool
async def select_option(number: int) -> list:
    return await act(f"select_option {number}")


@tool
async def push(force: str) -> list:
    return await act(f"push {force}")


@tool
async def grab() -> list:
    return await act("grab")


@tool
async def release() -> list:
    return await act("release")


@tool
async def speak(text: str) -> list:
    return await act(f"speak {text}")


@tool
async def shoot() -> list:
    return await act("shoot")


@tool
async def finish(report: str) -> str:
    reply = await asyncio.to_thread(ask, {"do": "finish", "report": report})
    return reply["text"]


if __name__ == "__main__":
    server.run("stdio")
