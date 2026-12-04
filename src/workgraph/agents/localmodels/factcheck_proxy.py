# SPDX-License-Identifier: Apache-2.0
"""The fact-check proxy in front of Ollama (ADR-0095).

It listens where Ollama used to (``127.0.0.1:11434``) and passes every request
to Ollama behind it (``127.0.0.1:11435``), so the ``ollama`` command, workgraph,
campaign tools and any editor plug-in all go through it without a change.

What it does to a request depends on who asks:

- **The Ollama CLI** (``User-Agent: ollama/...``, setting ``inline_clients``):
  a careful-answer system prompt is added when there is none, our earlier
  notes are cut from the history it sends back, and under every chat answer
  it prints a "Fact check" note listing wrong and unverified claims.
- **Any other client**: the reply is passed through byte for byte (no added
  wait, no changed body). Plain-text answers are checked afterwards in the
  background and logged. A client that sends ``X-Factcheck: sync`` waits for
  the check and gets a ``factcheck`` object in a non-streamed reply.
- **Never checked**: JSON or schema output (``format``), tool calls and
  ``tools``, ``/v1/messages`` (Claude Code agent runs), embeddings, pulls and
  every other endpoint, and requests with ``X-Factcheck: off``.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import queue
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import factcheck
from workgraph.agents.localmodels import factcheck_runner as runner

HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "host",
}
CHECKED_PATHS = {
    "/api/chat": "chat",
    "/api/generate": "generate",
    "/v1/chat/completions": "openai",
}
UPSTREAM_TIMEOUT = 3600.0
MARK_HEADER = "X-Workgraph-Factcheck"  # on every reply: ``status`` sees the proxy
QUEUE_SIZE = 2  # background checks waiting; more are dropped, not queued

Checker = Callable[[factcheck.Request, str], dict[str, Any]]


@dataclass
class Plan:
    """What to do with one request."""

    api: str = ""  # "" = pass through untouched
    inline: bool = False
    sync: bool = False
    stream: bool = False
    question: str = ""
    model: str = ""
    body: bytes = b""


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # OpenAI content parts
        return " ".join(
            str(p.get("text") or "") for p in content if isinstance(p, dict)
        )
    return ""


def plan(
    path: str, headers: dict[str, str], body: bytes, settings: runner.Settings
) -> Plan:
    """Decide in code (no model) whether and how to check this request."""
    api = CHECKED_PATHS.get(urllib.parse.urlsplit(path).path, "")
    mode = headers.get("x-factcheck", "").strip().lower()
    if not api or mode == "off":
        return Plan(body=body)
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return Plan(body=body)
    if not isinstance(data, dict):
        return Plan(body=body)
    model = str(data.get("model") or "")
    rf = data.get("response_format")
    if (
        data.get("tools")
        or data.get("format")
        or data.get("suffix")
        or (isinstance(rf, dict) and rf.get("type") not in (None, "text"))
        or "embed" in model.lower()
    ):
        return Plan(body=body)
    if api == "generate":
        question = str(data.get("prompt") or "")
    else:
        users = [m for m in data.get("messages") or [] if isinstance(m, dict)]
        question = next(
            (
                _text(m.get("content"))
                for m in reversed(users)
                if m.get("role") == "user"
            ),
            "",
        )
    if not question.strip():
        return Plan(body=body)  # e.g. ``ollama run`` loading the model
    ua = headers.get("user-agent", "")
    inline = api != "openai" and any(ua.startswith(p) for p in settings.inline_clients)
    stream = bool(data.get("stream", api != "openai"))
    if inline:
        data = _prepare_inline(api, data, settings)
        body = json.dumps(data).encode()
    return Plan(
        api=api,
        inline=inline,
        sync=mode == "sync",
        stream=stream,
        question=question,
        model=model,
        body=body,
    )


def _prepare_inline(
    api: str, data: dict[str, Any], settings: runner.Settings
) -> dict[str, Any]:
    """Cut our notes from the history; add the careful-answer prompt."""
    if api == "chat":
        msgs = []
        for m in data.get("messages") or []:
            if isinstance(m, dict) and m.get("role") == "assistant":
                m = {**m, "content": factcheck.strip_footer(_text(m.get("content")))}
            msgs.append(m)
        if settings.guide and not any(
            isinstance(m, dict) and m.get("role") == "system" for m in msgs
        ):
            msgs.insert(0, {"role": "system", "content": factcheck.GUIDE})
        return {**data, "messages": msgs}
    if settings.guide and not data.get("system"):
        return {**data, "system": factcheck.GUIDE}
    return data


def _piece(api: str, line: dict[str, Any]) -> str:
    """The answer text in one streamed (or whole) native/OpenAI object."""
    if api == "chat":
        return str((line.get("message") or {}).get("content") or "")
    if api == "generate":
        return str(line.get("response") or "")
    choices = line.get("choices") or [{}]
    c = choices[0] if isinstance(choices[0], dict) else {}
    return str((c.get("delta") or c.get("message") or {}).get("content") or "")


def _has_tool_calls(api: str, line: dict[str, Any]) -> bool:
    if api == "chat":
        return bool((line.get("message") or {}).get("tool_calls"))
    if api == "openai":
        for c in line.get("choices") or []:
            if isinstance(c, dict) and (
                (c.get("delta") or {}).get("tool_calls")
                or (c.get("message") or {}).get("tool_calls")
            ):
                return True
    return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Proxy

    # ---- plumbing ------------------------------------------------------------
    def log_message(self, format: str, *args: Any) -> None:
        pass  # launchd log stays small; checks go to factcheck.jsonl

    def _body(self) -> bytes:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            out = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline()
                    return out
                out += self.rfile.read(size)
                self.rfile.readline()
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def _chunk(self, data: bytes) -> None:
        if data:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()

    def _start(self, resp: http.client.HTTPResponse, chunked: bool) -> None:
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header(MARK_HEADER, "1")
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

    def _whole(self, resp: http.client.HTTPResponse, body: bytes) -> None:
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header(MARK_HEADER, "1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _relay(self, resp: http.client.HTTPResponse) -> None:
        bodyless = (
            self.command == "HEAD" or resp.status in (204, 304) or resp.status < 200
        )
        self._start(resp, chunked=not bodyless)
        if bodyless:
            return
        while True:
            data = resp.read1(65536)
            if not data:
                break
            self._chunk(data)
        self.wfile.write(b"0\r\n\r\n")

    def _bad_gateway(self, exc: Exception) -> None:
        body = json.dumps(
            {
                "error": f"model runtime not reachable at {self.server.upstream} "
                f"behind the workgraph fact-check proxy ({exc}); "
                "`workgraph agents models factcheck status` checks it"
            }
        ).encode()
        self.send_response(502)
        self.send_header(MARK_HEADER, "1")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- one request ---------------------------------------------------------
    def _handle(self) -> None:
        body = self._body()
        headers = {k.lower(): v for k, v in self.headers.items()}
        p = (
            plan(self.path, headers, body, self.server.settings)
            if self.command == "POST"
            else Plan(body=body)
        )
        fwd = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        if p.api:
            fwd = {k: v for k, v in fwd.items() if k.lower() != "accept-encoding"}
        u = urllib.parse.urlsplit(self.server.upstream)
        conn = http.client.HTTPConnection(
            u.hostname or "127.0.0.1", u.port or 11435, timeout=UPSTREAM_TIMEOUT
        )
        try:
            conn.request(self.command, self.path, body=p.body or None, headers=fwd)
            resp = conn.getresponse()
        except OSError as exc:
            conn.close()
            self._bad_gateway(exc)
            return
        try:
            if not p.api or resp.status != 200:
                self._relay(resp)
            elif p.stream:
                self._streamed(resp, p)
            else:
                self._single(resp, p)
        finally:
            conn.close()

    def _streamed(self, resp: http.client.HTTPResponse, p: Plan) -> None:
        self._start(resp, chunked=True)
        parts: list[str] = []
        tools = False
        held = b""
        for raw in resp:  # native: NDJSON lines; OpenAI: SSE lines
            line = raw.strip()
            if p.api == "openai":
                self._chunk(raw)
                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                    try:
                        obj = json.loads(line[5:])
                    except ValueError:
                        continue
                    parts.append(_piece(p.api, obj))
                    tools = tools or _has_tool_calls(p.api, obj)
                continue
            try:
                obj = json.loads(line) if line else None
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                parts.append(_piece(p.api, obj))
                tools = tools or _has_tool_calls(p.api, obj)
                if obj.get("done") and p.inline:
                    held = raw  # the final line waits for our note
                    continue
            self._chunk(raw)
        answer = "".join(parts)
        if p.inline and held:
            if not tools and factcheck.worth_checking(answer):
                # shown at once, so the wait for the judge is not a silent one
                self._chunk(
                    self._note_line(p, factcheck.MARK + ": checking the claims…\n")
                )
                report = self.server.checker(
                    factcheck.Request(p.question, answer, p.model), self._client()
                )
                note = factcheck.footer(report)[len(factcheck.MARK) :].lstrip(": ")
                self._chunk(self._note_line(p, note or "nothing to check."))
            self._chunk(held)
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()
        if not p.inline and not tools:
            self.server.later(
                factcheck.Request(p.question, answer, p.model), self._client()
            )

    def _note_line(self, p: Plan, text: str) -> bytes:
        model = p.model
        if p.api == "chat":
            obj: dict[str, Any] = {
                "model": model,
                "message": {"role": "assistant", "content": text},
                "done": False,
            }
        else:
            obj = {"model": model, "response": text, "done": False}
        return json.dumps(obj).encode() + b"\n"

    def _single(self, resp: http.client.HTTPResponse, p: Plan) -> None:
        raw = resp.read()
        try:
            obj = json.loads(raw)
        except ValueError:
            self._whole(resp, raw)
            return
        if not isinstance(obj, dict) or _has_tool_calls(p.api, obj):
            self._whole(resp, raw)
            return
        answer = _piece(p.api, obj)
        req = factcheck.Request(p.question, answer, p.model)
        if not (p.inline or p.sync):
            self._whole(resp, raw)
            self.server.later(req, self._client())
            return
        if not factcheck.worth_checking(answer):
            self._whole(resp, raw)
            return
        report = self.server.checker(req, self._client())
        if p.inline:
            note = factcheck.footer(report)
            if p.api == "chat":
                obj["message"] = {**obj.get("message", {}), "content": answer + note}
            else:
                obj["response"] = answer + note
        if p.sync:
            obj["factcheck"] = report
        self._whole(resp, json.dumps(obj).encode())

    def _client(self) -> str:
        return self.headers.get("User-Agent") or "unknown"

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = do_OPTIONS = _handle


class Proxy(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        addr: tuple[str, int],
        paths: HubPaths,
        upstream: str,
        settings: runner.Settings,
        checker: Checker | None = None,
    ) -> None:
        super().__init__(addr, Handler)
        self.paths = paths
        self.upstream = upstream
        self.settings = settings
        self.checker: Checker = checker or (
            lambda req, client: runner.run(paths, req, client, settings)
        )
        self._queue: queue.Queue[tuple[factcheck.Request, str]] = queue.Queue(
            QUEUE_SIZE
        )
        threading.Thread(target=self._worker, daemon=True).start()

    def later(self, req: factcheck.Request, client: str) -> None:
        """Check in the background; drop (and log) when checks pile up."""
        if not self.settings.background or not factcheck.worth_checking(req.answer):
            return
        try:
            self._queue.put_nowait((req, client))
        except queue.Full:
            runner.write_log(
                self.paths,
                {
                    "status": "skipped",
                    "why": "checker busy",
                    "model": req.model,
                    "client": client[:60],
                    "question": req.question[:300],
                },
            )

    def _worker(self) -> None:
        while True:
            req, client = self._queue.get()
            # never let one bad check stop the worker
            with contextlib.suppress(Exception):
                self.checker(req, client)


def serve(
    paths: HubPaths, host: str = "127.0.0.1", port: int = runner.LISTEN_PORT
) -> int:
    upstream = runner.upstream_url()
    try:
        proxy = Proxy((host, port), paths, upstream, runner.load_settings(paths))
    except OSError as exc:
        print(
            f"cannot listen on {host}:{port} ({exc}); is Ollama itself still on "
            "that port? `workgraph agents models factcheck setup` moves it"
        )
        return 1
    print(f"fact-check proxy on http://{host}:{port} -> {upstream}", flush=True)
    try:
        proxy.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        proxy.server_close()
    return 0
