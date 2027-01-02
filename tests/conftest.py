# SPDX-License-Identifier: Apache-2.0
"""Suite-wide safety net for the agent hub (ADR-0045)."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths


@pytest.fixture(autouse=True)
def _hub_never_uses_real_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``HubPaths.default()`` must never resolve to the developer's real home.

    ``workgraph update`` now re-applies the agent hub, and any test that runs
    it (or a future one that calls ``run_sync()`` without ``paths``) would
    otherwise rewrite the real ``~/.claude.json``, hooks and AGENTS.md.
    """
    sandbox = tmp_path_factory.mktemp("hub-default-home")
    monkeypatch.setattr(
        HubPaths, "default", classmethod(lambda cls: cls(Path(sandbox)))
    )


@pytest.fixture(autouse=True)
def _schedule_network_check_never_asks_real_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``requires network`` check resolves public names (conditions._dns);
    tests say DNS answers unless they inject ``Probes(dns=...)``."""
    from workgraph.agents.schedule import conditions

    monkeypatch.setattr(conditions, "_dns", lambda: "")


@pytest.fixture(autouse=True)
def _feature_log_in_a_sandbox(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every command writes the feature log (ADR-0098); in tests, and in the
    processes tests start, it goes to a temporary folder, never ``~/.agents``."""
    from workgraph import featurelog

    sandbox = tmp_path_factory.mktemp("featurelog")
    monkeypatch.setenv(featurelog.DIR_ENV, str(sandbox))
    for name in (featurelog.FEATURE_ENV, featurelog.RUN_ENV, featurelog.JOB_ENV):
        monkeypatch.delenv(name, raising=False)
    from workgraph import report

    report.reset()  # the swallow rate limit is per process: start each test clean


@pytest.fixture(autouse=True)
def _never_read_real_browser_bookmarks(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daily study run reads the browsers' bookmarks (``sites_auto``);
    a test that reaches it must see an empty home, not the developer's."""
    from workgraph.agents.study import bookmarks, sites_auto

    sandbox = tmp_path_factory.mktemp("browser-home")
    monkeypatch.setattr(sites_auto, "HOME", lambda: Path(sandbox))
    monkeypatch.setattr(bookmarks, "HOME", lambda: Path(sandbox))


@pytest.fixture(autouse=True)
def _site_index_never_reaches_the_web_or_real_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduled study run indexes bookmarked websites (``siteindex_run``):
    in tests it reads no real browser cookie names and fetches nothing unless
    the test passes its own fetch."""
    from workgraph.agents.study import siteindex_crawl, siteindex_run, siteindex_signin

    def _no_web(url: str, *a: object, **k: object) -> bytes:
        raise OSError(f"network disabled in tests: {url}")

    monkeypatch.setattr(siteindex_signin, "cookie_names", lambda *a, **k: [])
    # the sign-in reminder waits out office hours by the real clock; tests
    # that check that pass their own (test_..._signin_office_hours)
    monkeypatch.setattr(siteindex_run, "reminder_held", lambda *a, **k: "")
    monkeypatch.setattr(siteindex_crawl, "fetch", _no_web)
    monkeypatch.setattr(siteindex_run, "fetch", _no_web)
    # nor download the malware/phishing lists (siteindex_blocklist)
    from workgraph.agents.study import siteindex_blocklist

    monkeypatch.setattr(siteindex_blocklist, "_fetch", _no_web)
    # nor read a Common Crawl archive record; no pause left by another test
    from workgraph.agents.study import siteindex_commoncrawl

    monkeypatch.setattr(siteindex_commoncrawl, "_range", _no_web)
    siteindex_commoncrawl.reset()
    # never reach a real study Chrome on this Mac (auto sign-in, ADR-0077 §39.1)
    from workgraph.agents.study import siteindex_autosignin

    monkeypatch.setattr(siteindex_autosignin, "PORT", 1)
    monkeypatch.setattr(siteindex_autosignin.Cdp, "alive", lambda self: False)
    monkeypatch.setattr(siteindex_autosignin, "live_cookies", lambda *a, **k: {})
    # nor open a sign-in page in the developer's own browser (1 = did not open)
    from workgraph.agents.study import siteindex_signin

    monkeypatch.setattr(siteindex_signin, "_run", lambda argv: 1)
    # never start a real Chrome to render JavaScript pages (siteindex_render)
    from workgraph.agents.study import siteindex_render

    monkeypatch.setattr(siteindex_render, "_launch", lambda *a, **k: False)
    # ... nor a headless one for a background run (siteindex_headless, §39.6)
    from workgraph.agents.study import siteindex_headless

    monkeypatch.setattr(siteindex_headless, "start", lambda *a, **k: None)
    # ... nor close a real hidden study Chrome found on this Mac's process list
    monkeypatch.setattr(siteindex_headless, "close_orphan", lambda *a, **k: False)
    # ... nor depend on this Mac's own Chrome being open (yours_open); tests of
    # that guard pass ``yours=`` or ``ps=``
    monkeypatch.setattr(siteindex_headless, "yours_open", lambda *a, **k: True)
    # the site review's local model (siteindex_review_model) never runs for real:
    # tests that need it pass their own runtime to judge(rt=...)
    from workgraph.agents.study import siteindex_run as _run

    monkeypatch.setattr(_run, "JUDGE_PER_RUN", 0)
    from workgraph.agents.study import siteindex_review_model as _rm

    _real_judge = _rm.judge

    def _judge(paths: object, todo: object, *, rt: object = None, **k: object):  # type: ignore[no-untyped-def]
        if rt is None:
            return 0, "local model disabled in tests"
        return _real_judge(paths, todo, rt=rt, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(_rm, "judge", _judge)


@pytest.fixture(autouse=True)
def _never_touch_real_launch_agents_or_install(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``workgraph daemon uninstall`` also removes the update-checker
    LaunchAgent. Tests that stubbed only the watch daemon's removal deleted
    the developer's real ``com.workgraph.update`` on every run. Tests get an
    isolated label (a test that sets its own env var still wins) and never
    read this machine's uv install receipt. The watch daemon has its own
    isolated label for the same reason: its real plist was lost on 2026-11-22
    and no repo was indexed for five weeks (ADR-0114)."""
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", "com.workgraph.watch.pytest")
    monkeypatch.setenv(
        "WORKGRAPH_UPDATE_LAUNCH_AGENT_LABEL", "com.workgraph.update.pytest"
    )
    receipt = tmp_path_factory.mktemp("no-uv-receipt") / "uv-receipt.toml"
    monkeypatch.setenv("WORKGRAPH_UV_RECEIPT", str(receipt))


@pytest.fixture(autouse=True)
def _launchd_tests_never_write_the_real_daemon_log(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--background`` adds a log file at one fixed place per user. Daemons
    started by tests wrote more than half of it and rotated the real daemon's
    lines away, so why it stopped could not be read any more (ADR-0114)."""
    if request.node.get_closest_marker("launchd") is None:
        return
    from workgraph import daemon

    real = daemon.watch_program_argv
    monkeypatch.setattr(
        daemon,
        "watch_program_argv",
        lambda config_path: [a for a in real(config_path) if a != "--background"],
    )


@pytest.fixture(autouse=True)
def _never_back_up_the_real_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that stubbed ``uninstall_daemon`` but not the backup before it
    copied the developer's real database on every run (405 copies, 3.7 GB)."""
    import workgraph.__main__ as wg
    from workgraph.platform import get_platform

    real_dir = get_platform().default_paths().data_dir
    real_backup = wg.backup_database

    def guarded(data_dir: Path, **kw: float | None) -> Path | None:
        assert data_dir != real_dir, "a test must not back up the real database"
        return real_backup(data_dir, **kw)

    monkeypatch.setattr(wg, "backup_database", guarded)


@pytest.fixture(autouse=True)
def _never_call_the_real_model_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """``agents doctor`` checks local models; point it at a closed local port so
    results never depend on whether Ollama runs on this machine. Tests that
    need a URL set their own (``monkeypatch.setenv`` / ``delenv`` wins)."""
    monkeypatch.setenv("WORKGRAPH_MODELS_URL", "http://127.0.0.1:9")


@pytest.fixture(autouse=True)
def _model_hours_start_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    """``--scheduled`` commands mark the process as background work (ADR-0087)
    by setting an environment variable; never let one test's mark, or the
    developer's shell, hold back another test's model calls."""
    from workgraph.agents.localmodels import hours

    monkeypatch.delenv(hours.BACKGROUND_ENV, raising=False)
    monkeypatch.setattr(hours, "_began_open", [])


@pytest.fixture(autouse=True)
def _never_spawn_a_study_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    """``agents study tick``/``generate`` start a detached pack writer. A test
    must never start a real one: it would outlive the test and run real models
    on the hub it was given. Tests that check the spawn pass their own popen."""
    from workgraph.agents.study import background

    def refuse(argv: list[str], **kw: object) -> object:
        raise OSError("tests never start a real study writer")

    monkeypatch.setattr(background, "_popen", refuse)


@pytest.fixture(autouse=True)
def _never_fetch_study_references(monkeypatch: pytest.MonkeyPatch) -> None:
    """Writing a study pack fetches reference texts (Wikipedia, arXiv, docs).
    Tests must never reach the network: the fetcher fails as if offline.
    Tests of ``refs`` pass their own ``get``."""
    from workgraph.agents.study import refs

    def offline(url: str) -> bytes:
        raise OSError(f"tests are offline: {url[:40]}")

    monkeypatch.setattr(refs, "fetch", offline)
    from workgraph.agents.study import sites_lookup

    monkeypatch.setattr(sites_lookup, "fetch", offline)
    monkeypatch.setattr(sites_lookup.sites, "_resolves", lambda host: False)


@pytest.fixture(autouse=True)
def _never_start_a_model_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """Study self-repair starts the local model runtime (``open -a Ollama``).
    Tests must never launch it on the developer's Mac, nor wait for it."""
    from workgraph.agents.study import heal

    monkeypatch.setattr(
        heal, "start_runtime", lambda paths, err: (False, "tests never start it")
    )
    monkeypatch.setattr(heal, "WAIT_TRIES", 0)


@pytest.fixture(autouse=True)
def _never_post_real_notifications_or_change_the_desktop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tests must not reach the developer's Mac: a sample pack ("Consistent
    hashing", 3 questions) once went out as a real "Concept of the day"
    banner, because a test stubbed only the fallback banner while the study
    notifier app was started for real. Every real macOS call of the notifier
    (xcode-select, swiftc, codesign, lsregister, open), the wallpaper helper and
    the plain banner answers "done" without running. A test that passes its
    own ``run`` or patches these again still wins."""
    import subprocess

    from workgraph.agents.brief import macos
    from workgraph.agents.study import notifier, wallpaper

    def fake(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(notifier, "_run", fake)
    monkeypatch.setattr(wallpaper, "_run", fake)
    monkeypatch.setattr(macos, "notify", lambda *a, **k: True)


@pytest.fixture(autouse=True)
def _site_skip_never_reaches_the_real_trash(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skipping a website moves its index to the Trash (``siteindex_discard``);
    in tests that Trash is a temporary folder, never ``~/.Trash``."""
    from workgraph.agents.study import siteindex_discard

    trash = tmp_path_factory.mktemp("trash")
    monkeypatch.setattr(siteindex_discard, "TRASH", lambda: Path(trash))


@pytest.fixture(autouse=True)
def _site_index_never_fetches_the_real_web(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sign-in advice step (on by default since 2026-12-19) fetched real
    home pages from every test that ran the site-index job with a default
    config: 80 s each and unclosed HTTP 403s that failed the run. Its
    default fetcher is ``siteindex_http.page`` (looked up at call time); a
    test that wants pages passes its own ``fetch``."""
    from workgraph.agents.study import siteindex_http

    def offline(url: str, *a: object, **k: object) -> bytes:
        raise OSError(f"no network in tests: {url}")

    monkeypatch.setattr(siteindex_http, "page", offline)


@pytest.fixture
def crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """Writes to files opened for writing die mid-write (ADR-0102 tests)."""
    import io

    from state_crash import dying_open

    monkeypatch.setattr(io, "open", dying_open)


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    """A sandbox hub home for the ADR-0102 caller tests."""
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir(exist_ok=True)
    return HubPaths(tmp_path)
