# SPDX-License-Identifier: Apache-2.0
"""Serve the leads board on 127.0.0.1 for one pinned browser tab (ADR-0084).

``GET /`` renders the board from disk on every request, so the tab shows a
new run as soon as it lands (the page also polls ``/api/state``). The
buttons ``POST /api/applied|undo|skip|unskip|reveal|opened`` with a token
made at server start (``opened`` = an apply link was opened: the start of
the apply-time measure, ``applytime``); requests with another ``Host``
(DNS rebinding) or ``Origin`` (another site) are refused. ``reveal`` only
shows a résumé listed in the config. A LaunchAgent keeps the server
running; ``open_in_browser`` opens the URL in the Chrome profile the
developer named by email or folder.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import (
    applylink,
    applytime,
    autofill,
    formfill,
    resumes,
    runner,
)
from workgraph.agents.career.leads import board as boardmod
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads import fetch as fetchmod
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

LABEL = "com.workgraph.career-board"
MAX_BODY = 16 * 1024


def url(cfg: cfgmod.LeadsConfig) -> str:
    return f"http://127.0.0.1:{cfg.port}/"


# ------------------------------------------------------------------ actions


def _lead(paths: HubPaths, lead_id: str) -> Lead:
    lead = runner.find_lead(paths, lead_id)
    if lead.id != lead_id:
        raise ValueError(f"no lead {lead_id!r}")
    return lead


def _resume_for(
    paths: HubPaths, cfg: cfgmod.LeadsConfig, lead: Lead, name: str = ""
) -> tuple[resumes.Suggestion | None, list[str]]:
    """The suggested résumé (or the one named) and the skill names on it."""
    words = boardmod.vocab(cfg)
    terms = boardmod.resume_terms(paths, cfg, words)
    sug = resumes.suggest(lead, cfg.resumes, terms, words)
    if sug and name and name != sug.name:
        hit = next((r for r in cfg.resumes if r.name == name), None)
        if hit is None:
            raise ValueError(f"no résumé named {name!r}")
        sug = resumes.Suggestion(hit.name, hit.path, [], [], [], 0, [])
    skills = [resumes.label(t) for t in terms.get(sug.name, [])] if sug else []
    return sug, skills


def fill_data(paths: HubPaths, lead_id: str) -> dict[str, Any]:
    """A lead's form fields with suggested answers (``GET /api/fill``)."""
    cfg = cfgmod.load(paths)
    lead = _lead(paths, lead_id)
    link = applylink.load(paths).get(lead.id) or applylink.ApplyLink(
        lead.url, "board", "not looked up yet (`career leads resolve`)"
    )
    sug, skills = _resume_for(paths, cfg, lead)
    get = fetchmod.cached(cfgmod.leads_dir(paths) / "cache", cfg.refetch_hours * 3600)
    return formfill.build(paths, cfg, lead, link, sug, get, skills)


def questions_data(paths: HubPaths, company: str, role: str) -> dict[str, Any]:
    """Interview questions ``company`` asked, ``role``'s first, from the
    website index (``GET /api/questions``; read only, cached for the day)."""
    icq = feature_hooks.load("study.index_company_questions")

    if not company.strip():
        raise ValueError("company is missing")
    return cast("dict[str, Any]", icq.for_company(paths, company[:120], role[:200]))


def draft_answer(
    paths: HubPaths, lead_id: str, label: str, resume: str = ""
) -> dict[str, Any]:
    """Ask the local model for one free-text answer (``POST /api/draft``)."""
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.hub import career_config

    label = " ".join(label.split())[:500]
    if not label:
        raise ValueError("no question")
    cfg = cfgmod.load(paths)
    lead = _lead(paths, lead_id)
    sug, _ = _resume_for(paths, cfg, lead, resume)
    if sug is None:
        raise ValueError("add a résumé first: career leads resume add NAME FILE")
    text = resumes.read_text(Path(sug.path).expanduser())
    model = career_cli.try_models(paths, career_config.load(paths))
    if model is None:
        raise ValueError("no local model answers (is Ollama running?)")
    answer, note = formfill.draft(model[0], model[1], label, lead, text)
    if not answer:
        raise ValueError("the model returned nothing; try again")
    formfill.save_draft(paths, lead.id, label, answer, note)
    return {"ok": True, "answer": answer, "note": note}


def act(paths: HubPaths, action: str, body: dict[str, Any]) -> dict[str, Any]:
    """One button press. Raises ValueError for a bad request."""
    lead_id = str(body.get("id") or "").strip()
    if not lead_id:
        raise ValueError("no lead id")
    if action == "draft":
        return draft_answer(
            paths, lead_id, str(body.get("label") or ""), str(body.get("resume") or "")
        )
    cfg = cfgmod.load(paths)
    if action == "reveal":
        name = str(body.get("resume") or "")
        hit = next((r for r in cfg.resumes if r.name == name), None)
        if hit is None or not hit.file().is_file():
            raise ValueError(f"no résumé file for {name!r}")
        if sys.platform == "darwin":
            subprocess.run(
                ["/usr/bin/open", "-R", str(hit.file())], check=False, timeout=30
            )
        return {"ok": True, "path": str(hit.file())}
    lead = runner.find_lead(paths, lead_id)
    if lead.id != lead_id:
        raise ValueError(f"no lead {lead_id!r}")
    if action == "applied":
        resume = str(body.get("resume") or "")
        if resume and resume not in {r.name for r in cfg.resumes}:
            raise ValueError(f"no résumé named {resume!r}")
        job = pipeline.mark_applied(
            paths,
            lead_id=lead.id,
            title=lead.title,
            company=lead.company,
            url=lead.url,
            source=lead.source,
            resume=resume,
        )
        _timed(paths, lead.id, "applied")
        return {"ok": True, "job": job["id"], "stage": job["stage"]}
    if action == "undo":
        undone = pipeline.unmark_applied(paths, lead.id)
        if undone:
            _timed(paths, lead.id, "undo")
        return {"ok": True, "job": undone["id"] if undone else ""}
    if action == "opened":  # the card's apply link: starts the clock
        _timed(paths, lead.id, "opened")
        return {"ok": True}
    if action == "skip":
        runner.vote(paths, lead.id, up=False)
        return {"ok": True}
    if action == "unskip":
        return {"ok": True, "removed": runner.unvote(paths, lead.id)}
    raise ValueError(f"unknown action {action!r}")


def _timed(paths: HubPaths, lead_id: str, ev: str) -> None:
    """Note an apply-time event; the measure never breaks a button press."""
    try:
        applytime.record(paths, lead_id, ev)
    except OSError as exc:  # c) optional: the press itself already succeeded
        from workgraph import report

        report.exception(
            "career-board", f"record {ev}", exc, handled=report.Handled.ISOLATE
        )


# ----------------------------------------------------------------- autofill
# One-click fill (ADR-0107): read only, except that the helper window then
# calls ``/api/applied`` like the board's I applied button.


def _page_ok(paths: HubPaths, body: dict[str, Any]) -> str:
    """The page's origin when the helper may fill it: a known application
    site, or one the developer allowed in the helper window."""
    origin = str(body.get("origin") or "")
    if not origin.startswith(("https://", "http://")):
        raise PermissionError("no page origin")
    if origin in autofill.allowed_origins(paths) or body.get("confirmed") is True:
        return origin
    raise PermissionError(f"{origin} is not a known application site")


def autofill_match(paths: HubPaths, body: dict[str, Any]) -> dict[str, Any]:
    """``POST /api/autofill/match``: the lead this page is the form of."""
    _page_ok(paths, body)
    hit = autofill.match(paths, str(body.get("url") or "")[:2000])
    if hit is None:
        return {"lead": None, "choices": autofill.choices(paths, cfgmod.load(paths))}
    lead = _lead(paths, hit.lead_id)
    _file, resume = autofill.resume_path(paths, cfgmod.load(paths), lead)
    return {
        "lead": {"id": lead.id, "title": lead.title, "company": lead.company},
        "how": hit.how,
        "resume": resume,  # for "Mark as applied" on a confirmation page
        "choices": [],
    }


def autofill_answers(paths: HubPaths, body: dict[str, Any]) -> dict[str, Any]:
    """``POST /api/autofill/answers``: an answer for each field on the page."""
    _page_ok(paths, body)
    lead_id = str(body.get("id") or "").strip()
    if not lead_id:
        raise ValueError("no lead id")
    fields = body.get("fields")
    if not isinstance(fields, list):
        raise ValueError("fields must be a list")
    return autofill.answers(paths, lead_id, fields)


def autofill_resume(paths: HubPaths, lead_id: str) -> tuple[Path, str]:
    """(file, content type) of the résumé to attach for a lead; only a file
    ``autofill.servable`` allows."""
    cfg = cfgmod.load(paths)
    lead = _lead(paths, lead_id)
    path, _name = autofill.resume_path(paths, cfg, lead)
    if path is None or not autofill.servable(paths, cfg, path):
        raise ValueError("no résumé file to attach for this lead")
    return path, autofill.RESUME_TYPES[path.suffix.lower()]


MAX_FILL_BODY = 256 * 1024  # a long form with its options


# ------------------------------------------------------------------- server


def make_handler(
    paths: HubPaths, port: int, token: str
) -> type[BaseHTTPRequestHandler]:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}
    board_origin = f"http://127.0.0.1:{port}"

    class Handler(BaseHTTPRequestHandler):
        server_version = "workgraph-leads"

        def log_message(self, format: str, *args: Any) -> None:
            if os.environ.get("WORKGRAPH_LEADS_LOG"):  # quiet by default
                super().log_message(format, *args)

        cors = ""  # the allowed cross origin of this request (autofill only)

        def _send(self, code: int, ctype: str, text: str | bytes, **extra: str) -> None:
            data = text.encode("utf-8") if isinstance(text, str) else text
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if self.cors:
                self.send_header("Access-Control-Allow-Origin", self.cors)
                self.send_header("Vary", "Origin")
            for name, value in extra.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(data)

        def _json(self, code: int, obj: dict[str, Any]) -> None:
            self._send(code, "application/json", json.dumps(obj))

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in hosts

        def _token_ok(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Board-Token", ""), token)

        def _fill_origin(self, origin: str | None) -> str:
            """``origin`` when it may call the autofill API across sites."""
            if not origin or not autofill.enabled(cfgmod.load(paths)):
                return ""
            return origin if origin in autofill.allowed_origins(paths) else ""

        def do_OPTIONS(self) -> None:
            """CORS preflight, with Chrome's Private Network Access header,
            for the autofill API only and only from an allowed site."""
            origin = self.headers.get("Origin")
            path = self.path.split("?", 1)[0]
            allowed = self._fill_origin(origin) if self._host_ok() else ""
            if not path.startswith("/api/autofill/") or not allowed:
                self._json(403, {"error": "refused"})
                return
            self.cors = allowed
            extra = {
                "Access-Control-Allow-Methods": "GET, POST",
                "Access-Control-Allow-Headers": "Content-Type, X-Board-Token",
                "Access-Control-Max-Age": "600",
            }
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                extra["Access-Control-Allow-Private-Network"] = "true"
            self._send(204, "text/plain", b"", **extra)

        def _fill_get(self, path: str, cfg: cfgmod.LeadsConfig) -> bool:
            """The autofill GET routes; False when ``path`` is not one."""
            if path not in ("/fill.js", "/fill/bridge", "/api/autofill/resume"):
                return False
            if not autofill.enabled(cfg):
                self._json(404, {"error": "not found"})
                return True
            if path == "/fill.js":
                self._send(
                    200,
                    "text/javascript; charset=utf-8",
                    autofill.script_for(board_origin),
                )
            elif path == "/fill/bridge":
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    autofill.bridge_page(token, autofill.ats_origins()),
                    X_Frame_Options="DENY",
                    Content_Security_Policy="frame-ancestors 'none'",
                )
            else:
                origin = self.headers.get("Origin")
                self.cors = self._fill_origin(origin)
                if (origin and origin != board_origin and not self.cors) or (
                    not self._token_ok()
                ):
                    self._json(403, {"error": "refused"})
                    return True
                query = urllib.parse.parse_qs(self.path.partition("?")[2])
                file, ctype = autofill_resume(paths, (query.get("id") or [""])[0])
                self._send(
                    200,
                    ctype,
                    file.read_bytes(),
                    Content_Disposition=f'attachment; filename="{file.name}"',
                )
            return True

        def do_GET(self) -> None:
            if not self._host_ok():
                self._json(403, {"error": "bad host"})
                return
            path = self.path.split("?", 1)[0]
            try:
                cfg = cfgmod.load(paths)
                if self._fill_get(path, cfg):
                    pass
                elif path == "/":
                    page = boardmod.render(boardmod.build(paths, cfg), cfg, token)
                    self._send(200, "text/html; charset=utf-8", page)
                elif path == "/api/fill":
                    query = urllib.parse.parse_qs(self.path.partition("?")[2])
                    data = fill_data(paths, (query.get("id") or [""])[0])
                    self._send(200, "application/json", json.dumps(data))
                elif path == "/api/questions":
                    query = urllib.parse.parse_qs(self.path.partition("?")[2])
                    data = questions_data(
                        paths,
                        (query.get("company") or [""])[0],
                        (query.get("role") or [""])[0],
                    )
                    self._send(200, "application/json", json.dumps(data))
                elif path == "/api/state":
                    board = boardmod.build(paths, cfg)
                    self._send(200, "application/json", boardmod.state(board))
                else:
                    self._json(404, {"error": "not found"})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except OSError as exc:
                self._json(500, {"error": str(exc)})

        def do_POST(self) -> None:
            origin = self.headers.get("Origin")
            action = self.path.removeprefix("/api/")
            if action.startswith("autofill/"):
                self._fill_post(origin, action)
                return
            if (
                not self._host_ok()
                or (origin is not None and origin not in origins)
                or not secrets.compare_digest(
                    self.headers.get("X-Board-Token", ""), token
                )
            ):
                self._json(403, {"error": "refused"})
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_BODY:
                    raise ValueError("body size")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("body must be an object")
                self._json(200, act(paths, action, body))
            except (ValueError, OSError) as exc:
                self._json(400, {"error": str(exc)})

        def _fill_post(self, origin: str | None, action: str) -> None:
            cfg = cfgmod.load(paths)
            if not autofill.enabled(cfg) or action not in (
                "autofill/match",
                "autofill/answers",
            ):
                self._json(404, {"error": "not found"})
                return
            self.cors = self._fill_origin(origin)
            if (
                not self._host_ok()
                or (origin is not None and origin not in origins and not self.cors)
                or not self._token_ok()
            ):
                self._json(403, {"error": "refused"})
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_FILL_BODY:
                    raise ValueError("body size")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("body must be an object")
                run = autofill_match if action == "autofill/match" else autofill_answers
                self._json(200, run(paths, body))
            except PermissionError as exc:
                self._json(403, {"error": str(exc)})
            except (ValueError, OSError) as exc:
                self._json(400, {"error": str(exc)})

    return Handler


def make_server(paths: HubPaths, port: int) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(24)
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(paths, port, token))


# ------------------------------------------------------- restart on new code
# The LaunchAgent keeps one process for days; without this, fixes to the
# board never reached the pinned tab. Under the agent the server returns
# when a loaded workgraph source file changes (and compiles), and launchd
# KeepAlive starts it again on the new code.

CODE_CHECK_S = 30.0


def code_files() -> list[Path]:
    """Source files of the workgraph modules this process has loaded, and the
    ``.toml`` data beside them (e.g. the leads ``keywords.toml`` rules)."""
    out: set[Path] = set()
    for name, mod in list(sys.modules.items()):
        if name != "workgraph" and not name.startswith("workgraph."):
            continue
        f = getattr(mod, "__file__", None)
        if f and f.endswith(".py"):
            out.add(Path(f).resolve())
    for d in {f.parent for f in out}:
        out.update(t.resolve() for t in d.glob("*.toml"))
    return sorted(out)


def code_stamp(files: list[Path]) -> dict[Path, int]:
    stamp: dict[Path, int] = {}
    for f in files:
        try:
            stamp[f] = f.stat().st_mtime_ns
        except OSError:
            stamp[f] = -1
    return stamp


def code_changed(stamp: dict[Path, int]) -> bool:
    """True when a file changed or went away and every changed file compiles.

    A half-saved file waits for the next check, so the agent never restarts
    into a crash loop.
    """
    changed = [f for f, ns in code_stamp(list(stamp)).items() if ns != stamp[f]]
    if not changed:
        return False
    for f in changed:
        if not f.exists() or f.suffix != ".py":
            continue
        try:
            compile(f.read_bytes(), str(f), "exec")
        except (SyntaxError, ValueError, OSError):
            return False
    return True


def under_board_agent() -> bool:
    return os.environ.get("XPC_SERVICE_NAME") == LABEL


def _watch_code(
    server: ThreadingHTTPServer, every: float, log: Callable[[str], None]
) -> threading.Thread:
    stamp = code_stamp(code_files())

    def loop() -> None:
        while True:
            time.sleep(every)
            if code_changed(stamp):
                log("job leads board: code changed, restarting on the new code")
                server.shutdown()
                return

    t = threading.Thread(target=loop, name="board-code-watch", daemon=True)
    t.start()
    return t


def serve(
    paths: HubPaths,
    port: int,
    log: Callable[[str], None] = print,
    *,
    restart_on_code_change: bool | None = None,
    check_every: float = CODE_CHECK_S,
) -> None:
    """Serve until ctrl-c; under the board LaunchAgent also until code changes."""
    server = make_server(paths, port)
    log(f"job leads board on http://127.0.0.1:{port}/ (ctrl-c stops)")
    if restart_on_code_change is None:
        restart_on_code_change = under_board_agent()
    if restart_on_code_change:
        _watch_code(server, check_every, log)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def running(cfg: cfgmod.LeadsConfig, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"{url(cfg)}api/state", timeout=timeout) as resp:
            return bool(resp.status == 200)
    except (OSError, ValueError):
        return False


def start_detached(cfg: cfgmod.LeadsConfig, wait: float = 5.0) -> bool:
    """Start ``leads serve`` in the background when nothing answers the port."""
    if running(cfg):
        return True
    from workgraph.daemon import resolve_workgraph_executable

    subprocess.Popen(
        [*resolve_workgraph_executable(), "agents", "career", "leads", "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if running(cfg, 0.5):
            return True
        time.sleep(0.2)
    return False


# --------------------------------------------------------------- LaunchAgent


def install_agent(paths: HubPaths, *, load: bool = True) -> Path:
    from workgraph.daemon import (
        _launchctl_bootout,
        _launchctl_bootstrap,
        plist_path,
        render_plist,
        resolve_workgraph_executable,
    )
    from workgraph.platform import get_platform

    plat = get_platform()
    if plat.name != "darwin":
        raise RuntimeError(f"the board LaunchAgent is macOS-only (this is {plat.name})")
    log_dir = plat.default_paths().log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    dest = plist_path(paths.home, label=LABEL)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        dest,
        render_plist(
            program_argv=[
                *resolve_workgraph_executable(),
                "agents",
                "career",
                "leads",
                "serve",
            ],
            stdout_path=log_dir / "career-board.out.log",
            stderr_path=log_dir / "career-board.err.log",
            workdir=paths.home,
            label=LABEL,
            keep_alive=True,
            run_at_load=True,
            environment={"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        ),
    )
    if load:
        _launchctl_bootout(label=LABEL)
        _launchctl_bootstrap(dest, label=LABEL)
    return dest


def remove_agent(paths: HubPaths) -> bool:
    from workgraph.daemon import _launchctl_bootout, plist_path

    _launchctl_bootout(label=LABEL)
    dest = plist_path(paths.home, label=LABEL)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def agent_installed(paths: HubPaths) -> bool:
    from workgraph.daemon import plist_path

    return plist_path(paths.home, label=LABEL).is_file()


# ------------------------------------------------------------------ browser

CHROME_STATE = Path("Library/Application Support/Google/Chrome/Local State")


def chrome_profiles(home: Path) -> dict[str, str]:
    """Chrome profile folder -> signed-in email (or the profile's name)."""
    with contextlib.suppress(OSError, ValueError):
        data = json.loads((home / CHROME_STATE).read_text(encoding="utf-8"))
        cache = (data.get("profile") or {}).get("info_cache") or {}
        return {
            str(k): str(v.get("user_name") or v.get("name") or "")
            for k, v in cache.items()
            if isinstance(v, dict)
        }
    return {}


def chrome_profile_dir(home: Path, spec: str) -> str:
    """The profile folder for ``spec``: an email, a folder or a profile name."""
    if not spec:
        return ""
    profiles = chrome_profiles(home)
    if spec in profiles:
        return spec
    for folder, who in profiles.items():
        if who.lower() == spec.lower():
            return folder
    raise ValueError(
        f"no Chrome profile signed in as or named {spec!r}; known: "
        + ", ".join(f"{k} ({v})" for k, v in sorted(profiles.items()))
    )


def open_command(home: Path, cfg: cfgmod.LeadsConfig) -> list[str]:
    link = url(cfg)
    folder = chrome_profile_dir(home, cfg.chrome_profile)
    if folder:
        # -n hands the URL to the running Chrome, in that profile's window
        return [
            "/usr/bin/open",
            "-na",
            "Google Chrome",
            "--args",
            f"--profile-directory={folder}",
            link,
        ]
    return ["/usr/bin/open", link]
