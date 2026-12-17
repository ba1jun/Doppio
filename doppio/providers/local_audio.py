"""Opt-in system HTTP client for keyless batch speech on trusted local endpoints."""

import asyncio
import json
import os
from contextlib import suppress

from ..config import Speech
from ..domain.decisions import LocalAudioError, Rejected


async def post(cfg: Speech, operation: str, body: bytes) -> bytes:
    # Fixed executable, no shell, no credentials, no redirect, no proxy, no disk spool.
    if cfg.key or cfg.wire != "batch" or not (cfg.local or cfg.private_http):
        raise Rejected("The system speech transport requires a keyless local batch endpoint")
    if operation == "transcriptions":
        timeout, limit = 12, 65536
        options = [
            ("form-string", "model=" + cfg.model),
            ("form-string", "response_format=json"),
            ("form", "file=@-;filename=speech.wav;type=audio/wav"),
        ]
        if cfg.language != "auto":
            options.append(("form-string", "language=" + cfg.language))
    elif operation == "speech":
        timeout, limit = 35, 2880000
        options = [("header", "Content-Type: application/json"), ("data-binary", "@-")]
    else:
        raise Rejected("Unknown audio operation")
    if os.name != "posix" or not 0 < len(body) <= 6400000:
        raise Rejected("System speech transport unavailable or input too large")
    options.append(("url", cfg.url("audio/" + operation)))
    if any(c in v for _, v in options for c in "\r\n\0"):
        raise Rejected("Invalid audio endpoint")
    params = "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in options).encode()
    if len(params) > 2048:
        raise Rejected("Audio configuration too large")
    # The private configuration travels on an inherited pipe. Only PCM/WAV or
    # the JSON body goes to stdin. No endpoint, model or audio appears in argv.
    r, w = os.pipe()
    try:
        try:
            if os.write(w, params) != len(params):
                raise Rejected("Incomplete audio configuration")
        finally:
            os.close(w)
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/curl",
            "-q",
            "-fsS",
            "--proto",
            "=http,https",
            "--globoff",
            "--noproxy",
            "*",
            "--connect-timeout",
            "5",
            "--max-time",
            str(timeout),
            "--max-filesize",
            str(limit),
            "--config",
            f"/dev/fd/{r}",
            "--write-out",
            "%{http_code}",
            pass_fds=(r,),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin"},
        )
    finally:
        os.close(r)
    try:
        async with asyncio.timeout(timeout + 1):
            out, _ = await proc.communicate(body)
        if proc.returncode or out[-3:] != b"200" or not 3 < len(out) <= limit + 3:
            status = int(out[-3:]) if len(out) >= 3 and out[-3:].isdigit() else 0
            raise LocalAudioError(proc.returncode, status=status)
        return out[:-3]
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
