"""Tide 0.3 loopback connection. Never place the episode credential in argv or artifacts."""

import asyncio
import json
import os
import re
import signal
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import aiohttp


class ProtocolError(Exception):
    pass


class Endpoint:
    def __init__(self, address, token):
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", address):
            raise ProtocolError("Expected a loopback episode")
        self.address = address
        self.headers = {"Authorization": "Bearer " + token, "Realtime-Protocol-Version": "0.3.0"}

    async def __aenter__(self):
        self.client = aiohttp.ClientSession(
            headers=self.headers, trust_env=False, timeout=aiohttp.ClientTimeout(total=20)
        )
        return self

    async def __aexit__(self, *args):
        await self.client.close()

    async def call(self, path, body=None, headers=None):
        if path not in ("sheet", "look", "act", "cancel", "mcp"):
            raise ProtocolError("Unknown tool")
        async with self.client.request(
            "GET" if body is None else "POST",
            self.address + "/" + path,
            json=body,
            headers=headers,
            allow_redirects=False,
        ) as r:
            if r.status not in (200, 202):
                raise ProtocolError(f"HTTP {r.status}")
            if path == "mcp" and "Mcp-Session-Id" in r.headers:
                headers["Mcp-Session-Id"] = r.headers["Mcp-Session-Id"]
            if r.status == 202 and path == "mcp":
                return {}
            data = bytearray()
            async for chunk in r.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > 16 * 1024 * 1024:
                    raise ProtocolError("Oversized reply")
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ProtocolError("Invalid response")
            return result

    async def check_mcp(self, streaming):
        # Use the session handshake and JSON replies, never log a goal or a header.
        headers = {"Accept": "application/json, text/event-stream"}

        async def rpc(method, params, idx=None):
            request = {"jsonrpc": "2.0", "method": method, "params": params}
            if idx is not None:
                request["id"] = idx
            answer = await self.call("mcp", request, headers)
            if idx is not None and (answer.get("id") != idx or "result" not in answer):
                raise ProtocolError("MCP handshake failed")
            return answer.get("result")

        info = await rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "doppio", "version": "1"},
            },
            1,
        )
        headers["MCP-Protocol-Version"] = info["protocolVersion"]
        await rpc("notifications/initialized", {})
        tools = await rpc("tools/list", {}, 2)
        required = {"task", "look", "gui_action"}
        if streaming:
            required.add("cancel")
        if not required.issubset({t["name"] for t in tools["tools"]}):
            raise ProtocolError("Missing MCP tools")
        result = await rpc("tools/call", {"name": "task", "arguments": {}}, 3)
        if result.get("isError") or not result.get("content"):
            raise ProtocolError("No MCP task")


def guest_env(env):
    child = {k: os.environ[k] for k in ("HOME", "USER", "PATH", "LANG") if k in os.environ}
    child["PATH"] = str(env.parent / "runtime/usr/bin") + os.pathsep + child["PATH"]
    return child


async def stop_group(proc, grace_s=60):
    # start_new_session makes the leader's PID the group ID. Its exit does
    # not imply that descendants have closed their copies of the output pipe.
    pgid = proc.pid
    try:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.send_signal(signal.SIGINT)
            await asyncio.wait_for(proc.communicate(), grace_s)
    finally:
        with suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)
        # Drain the pipe as well as reaping the leader. A full, paused
        # StreamReader can otherwise keep wait() blocked even after SIGKILL.
        await asyncio.wait_for(proc.communicate(), 5)


@asynccontextmanager
async def serve(env: Path, card: Path, task: str, mode: str, record: dict):
    # Tide reserves and tears down its own lane. Its relay omits the Interface line from logs.
    child = guest_env(env)
    proc = await asyncio.create_subprocess_exec(
        str(env / ".venv/bin/tide"),
        "serve",
        "--task",
        task,
        "--agent-card",
        str(await asyncio.to_thread(card.resolve)),
        "--interaction-mode",
        mode,
        env=child,
        cwd=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(150):
            async for raw in proc.stdout:
                line = raw.decode(errors="replace").strip()
                if line.startswith(task + "\tEpisode:"):
                    root = await asyncio.to_thread(Path(line.rsplit("; ", 1)[-1]).resolve)
                    if root.parent != await asyncio.to_thread((env / "temp").resolve):
                        raise ProtocolError("Unknown output path")
                    record["episode"] = root.name
                if line.startswith(task + "\tInterface: "):
                    address, token = line.split("Interface: ", 1)[1].split()
                    break
            else:
                raise ProtocolError("Episode startup failed")
        async with Endpoint(address, token) as endpoint:
            yield endpoint
        async with asyncio.timeout(90):
            await proc.communicate()
        record["exit_code"] = proc.returncode
    finally:
        await stop_group(proc)
