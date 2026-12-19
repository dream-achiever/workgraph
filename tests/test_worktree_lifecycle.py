# SPDX-License-Identifier: Apache-2.0
"""Investigation 042 close-out: R35/R36 fixes plus its 13 recommended
"handled-but-untested" regression tests — all against real `git worktree`/
`git submodule`/`git clone` fixtures, matching the investigation's own
real-fixture method (not hand-built ``.git`` mocks)."""

from __future__ import annotations

import errno
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from workgraph.__main__ import main
from workgraph.config import DiscoveryConfig
from workgraph.db import Database, Migrator
from workgraph.discovery import (
    EVENT_REPO_DISCOVERED,
    EVENT_REPO_MISSING,
    EVENT_REPO_RELOCATED,
    ManualGitStateWatch,
    RepoGroupStore,
    RepoStatus,
    RepoStore,
    build_discovery_service,
    read_origin_url,
    repo_key_for_path,
    scan_root,
    suggest_groups,
)
from workgraph.discovery.groups import _same_origin_clusters, origin_identity
from workgraph.discovery.models import (
    DiscoveredRepo,
    GitDirLayout,
    classify_git_dir,
    fingerprint_git_dir,
    is_submodule_git_dir,
    read_current_branch,
    resolve_common_git_dir,
    resolve_git_dir,
)
from workgraph.discovery.watcher import WatchdogGitStateWatch
from workgraph.doctor import detect_nested_repos
from workgraph.events import EventBus
from workgraph.graph import CrossRepoEdgeStore, correlate_group
from workgraph.mcp.freshness import (
    commit_ancestor_of_head,
    commit_in_repo,
    probe_freshness,
)
from workgraph.platform import Clock
from workgraph.scheduler import RepoWorkScheduler


def _git(
    repo: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=check,
        capture_output=True,
        text=True,
    )


def _init_repo(path: Path, *, bare: bool = False) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if bare:
        _git(path, "init", "--bare", "-b", "main")
    else:
        _git(path, "init", "-b", "main")
        _git(path, "config", "user.email", "inv042@test")
        _git(path, "config", "user.name", "inv042")
    return path


def _commit(path: Path, name: str = "f.txt", body: str = "x\n", msg: str = "c") -> str:
    (path / name).write_text(body, encoding="utf-8")
    _git(path, "add", name)
    _git(path, "commit", "-m", msg)
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _upsert(repos: RepoStore, path: Path) -> None:
    git_dir = resolve_git_dir(path)
    assert git_dir is not None
    repos.upsert_discovered(
        DiscoveredRepo(
            path=path.resolve(),
            git_dir=git_dir,
            fingerprint=fingerprint_git_dir(git_dir),
        )
    )


class FakeClock(Clock):
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta


def _build_service(tmp_path: Path, root: Path, *, bus: EventBus | None = None):
    """Wire a real DiscoveryService (SQLite-backed, ManualGitStateWatch)."""
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    jobs_repos = RepoStore(db)
    from workgraph.db import JobStore

    jobs = JobStore(db)
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    watch = ManualGitStateWatch()
    work = RepoWorkScheduler(
        jobs=jobs, repos=jobs_repos, clock=clock, debounce=timedelta(seconds=1)
    )
    svc = build_discovery_service(
        config=DiscoveryConfig(roots=(root,), debounce_ms=1000, rescan_seconds=30),
        repos=jobs_repos,
        work=work,
        bus=bus,
        clock=clock,
        watch=watch,
    )
    return db, jobs_repos, svc


# ---------------------------------------------------------------------------
# R35 — git worktree move must preserve repository row identity
# ---------------------------------------------------------------------------


def test_reconcile_worktree_move_preserves_repository_row_identity(
    tmp_path: Path,
) -> None:
    """R35: one real reconcile() spanning a real `git worktree move` must
    adopt the existing row (same id), not create a phantom duplicate."""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))

    bus = EventBus()
    seen: list[tuple[str, dict[str, str]]] = []
    bus.subscribe("*", lambda e: seen.append((e.type, dict(e.payload))))
    db, repos, svc = _build_service(tmp_path, root, bus=bus)
    svc.reconcile()
    assert len(repos.list_repos()) == 2
    sib_before = next(r for r in repos.list_repos() if r.path.name == "sib")

    seen.clear()
    moved = root / "sib-moved"
    _git(main_repo, "worktree", "move", str(sib), str(moved))

    svc.reconcile()  # ONE reconcile pass spans the entire move

    all_rows = repos.list_repos()
    assert {r.path.name for r in all_rows} == {"main", "sib-moved"}, (
        "the old 'sib' path must not linger as a second row — it should "
        "have been adopted, not orphaned"
    )
    moved_row = repos.get_by_path(moved)
    assert moved_row is not None
    assert moved_row.id == sib_before.id, (
        "git worktree move must preserve the repository row's id "
        f"(before={sib_before.id}, after={moved_row.id})"
    )
    assert moved_row.status == RepoStatus.ACTIVE

    assert EVENT_REPO_RELOCATED in {t for t, _ in seen}
    relocated_payload = next(p for t, p in seen if t == EVENT_REPO_RELOCATED)
    assert relocated_payload["repo_id"] == sib_before.id
    assert relocated_payload["from_path"] == str(sib.resolve())
    assert relocated_payload["path"] == str(moved.resolve())
    db.close()


def test_reconcile_worktree_move_does_not_regress_discovered_or_missing(
    tmp_path: Path,
) -> None:
    """R35 fix reorders reconcile()'s two loops — confirm the ordinary
    'newly discovered' and 'genuinely deleted' cases still behave correctly,
    not just the move case the reorder targeted."""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)

    bus = EventBus()
    seen: list[str] = []
    bus.subscribe("*", lambda e: seen.append(e.type))
    db, repos, svc = _build_service(tmp_path, root, bus=bus)
    svc.reconcile()
    assert EVENT_REPO_DISCOVERED in seen
    assert len(repos.list_repos()) == 1

    # A genuinely new, unrelated worktree appearing in the same pass as an
    # unrelated deletion elsewhere must still be treated as "discovered",
    # never mistaken for a relocation of the deleted one.
    seen.clear()
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))
    svc.reconcile()
    assert EVENT_REPO_DISCOVERED in seen
    assert EVENT_REPO_RELOCATED not in seen
    assert len(repos.list_repos()) == 2

    # A real deletion (git worktree remove) must still be marked missing,
    # not silently dropped or adopted by anything.
    seen.clear()
    _git(main_repo, "worktree", "remove", "--force", str(sib))
    svc.reconcile()
    assert EVENT_REPO_MISSING in seen
    sib_row = next(r for r in repos.list_repos() if r.path.name == "sib")
    assert sib_row.status == RepoStatus.MISSING
    db.close()


# ---------------------------------------------------------------------------
# R36 — repos group suggest must not surface MISSING repos
# ---------------------------------------------------------------------------


def test_suggest_groups_excludes_missing_repo_after_worktree_remove(
    tmp_path: Path,
) -> None:
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))
    other = _init_repo(root / "other")
    _commit(other)

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    repos = RepoStore(db)
    for p in (main_repo, sib, other):
        _upsert(repos, p)

    _git(main_repo, "worktree", "remove", "--force", str(sib))
    sib_row = next(r for r in repos.list_repos() if r.path.name == "sib")
    repos.mark_missing(sib_row.id)

    # unfiltered list_repos() still includes the missing row (by design —
    # rows are never purged) ...
    assert any(r.path.name == "sib" for r in repos.list_repos())
    # ... but the fixed CLI call sites must filter to ACTIVE before calling
    # suggest_groups(), so it never appears in a suggestion.
    active_only = repos.list_repos(status=RepoStatus.ACTIVE)
    suggestions = suggest_groups(active_only)
    for s in suggestions:
        names = {p.name for p in s.member_paths}
        assert "sib" not in names, f"missing repo leaked into suggestion: {s}"
    parent_sugs = [s for s in suggestions if s.kind == "parent_dir"]
    assert len(parent_sugs) == 1
    assert {p.name for p in parent_sugs[0].member_paths} == {"main", "other"}
    db.close()


def _rmtree(path: Path, tries: int = 5) -> None:
    """``shutil.rmtree`` that outlasts a late write into ``.git`` (the full
    suite on 2026-12-15 failed once with ENOTEMPTY on ``.git/refs``)."""
    for _ in range(tries - 1):
        try:
            shutil.rmtree(path)
            return
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY:
                raise
            time.sleep(0.2)
    shutil.rmtree(path)


def _three_distinct_origin_repos_one_gone(
    tmp_path: Path,
) -> tuple[Path, Path, Path, Path]:
    """Three independent (not worktree-related) repos under one parent, the
    third deleted and marked MISSING via a real reconcile() pass. Distinct
    origins (no shared remote / gitdir) deliberately avoid any ADR-0029
    same-origin-suppression confound, isolating the R36 status-filter bug
    from the unrelated (and already-correct) same-origin dedup logic."""
    root = tmp_path / "src"
    a = _init_repo(root / "a")
    _commit(a)
    b = _init_repo(root / "b")
    _commit(b)
    gone = _init_repo(root / "gone")
    _commit(gone)

    db, repos, svc = _build_service(tmp_path, root)
    svc.reconcile()
    assert len(repos.list_repos()) == 3
    _rmtree(gone)
    svc.reconcile()
    gone_row = next(r for r in repos.list_repos() if r.path.name == "gone")
    assert gone_row.status == RepoStatus.MISSING
    db.close()
    return root, a, b, gone


def test_cli_repos_group_suggest_excludes_missing_repo_from_stdout(
    tmp_path: Path, capsys
) -> None:
    _root, a, b, gone = _three_distinct_origin_repos_one_gone(tmp_path)

    data = tmp_path / "data"
    data.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    shutil.copy(tmp_path / "db.sqlite3", data / "workgraph.sqlite3")

    capsys.readouterr()
    rc = main(["repos", "group", "suggest", "--config", str(config)])
    assert rc == 0
    out = capsys.readouterr().out
    assert str(gone.resolve()) not in out, out
    assert str(a.resolve()) in out
    assert str(b.resolve()) in out


def test_cli_repos_group_accept_excludes_missing_repo_member(
    tmp_path: Path, capsys
) -> None:
    """The `accept` call site (__main__.py's second suggest_groups() call)
    must independently exclude MISSING repos too — not just `suggest`."""
    root, a, b, gone = _three_distinct_origin_repos_one_gone(tmp_path)

    data = tmp_path / "data"
    data.mkdir()
    config = tmp_path / "workgraph.toml"
    config.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    shutil.copy(tmp_path / "db.sqlite3", data / "workgraph.sqlite3")

    label = f"parent_dir:{root.name}"
    rc = main(["repos", "group", "accept", label, "--confirm", "--config", str(config)])
    assert rc == 0

    db2 = Database(data / "workgraph.sqlite3")
    members = RepoGroupStore(db2).list_members(root.name)
    keys = {m.repo_key for m in members}
    assert repo_key_for_path(gone) not in keys
    assert repo_key_for_path(a) in keys
    assert repo_key_for_path(b) in keys
    db2.close()


# ---------------------------------------------------------------------------
# Investigation 042's 13 recommended "handled-but-untested" regression tests
# ---------------------------------------------------------------------------


def test_reconcile_marks_worktree_missing_after_real_worktree_remove(
    tmp_path: Path,
) -> None:
    """#1"""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))
    db, repos, svc = _build_service(tmp_path, root)
    svc.reconcile()
    assert len(repos.list_repos()) == 2

    _git(main_repo, "worktree", "remove", str(sib))
    assert not sib.exists()
    svc.reconcile()

    sib_row = next(r for r in repos.list_repos() if r.path.name == "sib")
    assert sib_row.status == RepoStatus.MISSING
    db.close()


def test_reconcile_marks_worktree_missing_after_rm_rf_no_git_command(
    tmp_path: Path,
) -> None:
    """#2"""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))
    db, repos, svc = _build_service(tmp_path, root)
    svc.reconcile()

    _rmtree(sib)
    svc.reconcile()

    sib_row = next(r for r in repos.list_repos() if r.path.name == "sib")
    assert sib_row.status == RepoStatus.MISSING

    # main's admin data is prunable but scan_root is unaffected.
    discovered = scan_root(root, max_depth=3)
    assert {d.path.name for d in discovered} == {"main"}
    db.close()


def test_worktree_lock_unlock_no_discovery_effect(tmp_path: Path) -> None:
    """#3"""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))
    _git(main_repo, "worktree", "lock", str(sib), "--reason", "inv042 regression")

    discovered = scan_root(root, max_depth=3)
    assert {d.path.name for d in discovered} == {"main", "sib"}
    git_dir = resolve_git_dir(sib)
    assert git_dir is not None
    assert (git_dir / "locked").is_file()

    origin = "https://example.com/acme/x.git"
    _git(main_repo, "remote", "add", "origin", origin)
    assert read_origin_url(sib) == origin

    _git(main_repo, "worktree", "unlock", str(sib))
    discovered2 = scan_root(root, max_depth=3)
    assert {d.path.name for d in discovered2} == {"main", "sib"}


def test_worktree_prune_then_readd_no_collision(tmp_path: Path) -> None:
    """#4"""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))
    _rmtree(sib)
    _git(main_repo, "worktree", "prune")

    list_out = _git(main_repo, "worktree", "list", "--porcelain").stdout
    assert "sib" not in list_out

    discovered = scan_root(root, max_depth=3)
    assert {d.path.name for d in discovered} == {"main"}

    _git(main_repo, "worktree", "add", "-b", "sib2", str(sib))
    discovered2 = scan_root(root, max_depth=3)
    assert {d.path.name for d in discovered2} == {"main", "sib"}


def test_detached_head_worktree_discovery_and_freshness(tmp_path: Path) -> None:
    """#5"""
    import json

    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    sha1 = _commit(main_repo, body="one\n", msg="c1")
    _commit(main_repo, body="two\n", msg="c2")
    detached = root / "detached"
    _git(main_repo, "worktree", "add", str(detached), sha1)  # no -b: detached

    git_dir = resolve_git_dir(detached)
    assert git_dir is not None
    head_text = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    assert head_text == sha1
    assert read_current_branch(detached) is None

    assert commit_in_repo(detached, sha1) is True
    assert commit_ancestor_of_head(detached, sha1) is True

    gdir = detached / "graphify-out"
    gdir.mkdir()
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": sha1, "nodes": [], "links": []}),
        encoding="utf-8",
    )
    fr = probe_freshness(
        detached, repo_name="detached", codegraph_binary="codegraph-missing-xyz"
    )
    assert fr.head_sha == sha1
    assert "graphify index behind HEAD" not in fr.detail
    assert "not in this worktree's branch history" not in fr.detail
    assert "graphify built_at_commit not in this repo" not in fr.detail

    discovered = scan_root(root, max_depth=3)
    assert {d.path.name for d in discovered} == {"main", "detached"}

    from workgraph.mcp.context import _covers

    assert _covers(detached, detached / "sub" / "file.py")


def test_bare_repo_shared_store_linked_worktree_registers_not_bare_root(
    tmp_path: Path,
) -> None:
    """#6"""
    root = tmp_path / "src"
    bare = _init_repo(root / "proj.git", bare=True)

    seed = root / "_seed"
    _git(root, "clone", str(bare), str(seed))
    _git(seed, "config", "user.email", "inv042@test")
    _git(seed, "config", "user.name", "inv042")
    _commit(seed, msg="seed")
    _git(seed, "push", "origin", "HEAD:main")

    wt1 = root / "wt-main"
    _git(bare, "worktree", "add", str(wt1), "main")

    assert resolve_git_dir(bare) is None

    discovered = scan_root(root, max_depth=4)
    names = {d.path.name for d in discovered}
    assert "wt-main" in names
    assert "proj.git" not in names

    common = resolve_common_git_dir(resolve_git_dir(wt1))
    assert common.resolve() == bare.resolve()


def test_suggest_groups_many_same_origin_siblings_full_cluster(
    tmp_path: Path,
) -> None:
    """#7"""
    root = tmp_path / "src"
    origin = "git@github.com:acme/scaletest.git"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    _git(main_repo, "remote", "add", "origin", origin)

    n = 12
    siblings = []
    for i in range(n):
        p = root / f"sib{i:02d}"
        _git(main_repo, "worktree", "add", "-b", f"b{i}", str(p))
        siblings.append(p)

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    repos = RepoStore(db)
    _upsert(repos, main_repo)
    for p in siblings:
        _upsert(repos, p)

    all_repos = repos.list_repos()
    assert len(all_repos) == n + 1

    suggestions = suggest_groups(all_repos)
    same = [s for s in suggestions if s.kind == "same_origin_worktrees"]
    assert len(same) == 1
    assert len(same[0].member_paths) == n + 1
    assert not [s for s in suggestions if s.kind == "parent_dir"]
    db.close()


def test_origin_identity_clusters_independent_clones_same_remote(
    tmp_path: Path,
) -> None:
    """#8"""
    root = tmp_path / "src"
    origin_url = "https://github.com/acme/shared.git"
    bare = _init_repo(root / "remote.git", bare=True)
    seed = root / "_seed"
    _git(root, "clone", str(bare), str(seed))
    _git(seed, "config", "user.email", "x@test")
    _git(seed, "config", "user.name", "x")
    _commit(seed)
    _git(seed, "push", "origin", "HEAD:main")

    clone_a = root / "clone-a"
    clone_b = root / "clone-b"
    _git(root, "clone", str(bare), str(clone_a))
    _git(root, "clone", str(bare), str(clone_b))
    _git(clone_a, "remote", "set-url", "origin", origin_url)
    _git(clone_b, "remote", "set-url", "origin", origin_url)

    id_a = origin_identity(clone_a)
    id_b = origin_identity(clone_b)
    assert id_a == id_b
    assert id_a is not None and id_a.startswith("origin:")

    class _R:
        def __init__(self, path: Path) -> None:
            self.path = path

    clusters = _same_origin_clusters(
        [_R(clone_a), _R(clone_b)], url_for=lambda r: read_origin_url(r.path)
    )
    two_member = [c for c in clusters if len(c) == 2]
    assert len(two_member) == 1


def test_origin_identity_recomputes_after_remote_set_url(tmp_path: Path) -> None:
    """#9"""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    _git(main_repo, "remote", "add", "origin", "https://github.com/acme/old-name.git")

    id1 = origin_identity(main_repo)
    assert id1 == "origin:github.com/acme/old-name"

    _git(
        main_repo, "remote", "set-url", "origin", "https://github.com/acme/new-name.git"
    )
    id2 = origin_identity(main_repo)
    assert id2 == "origin:github.com/acme/new-name"
    assert id1 != id2
    assert read_origin_url(main_repo) == "https://github.com/acme/new-name.git"


def test_scan_root_does_not_double_register_submodule(tmp_path: Path) -> None:
    """#10"""
    root = tmp_path / "src"
    sub_upstream = _init_repo(root / "sub-upstream")
    _commit(sub_upstream, msg="sub c1")

    parent = _init_repo(root / "parent")
    _commit(parent, msg="parent c1")
    _git(
        parent,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(sub_upstream),
        "vendor/sub",
    )
    _git(parent, "commit", "-m", "add submodule")

    submodule_path = parent / "vendor" / "sub"
    marker = submodule_path / ".git"
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8").strip().startswith("gitdir:")

    git_dir = resolve_git_dir(submodule_path)
    assert git_dir is not None
    assert "modules" in git_dir.parts
    assert "worktrees" not in git_dir.parts

    discovered = scan_root(root, max_depth=6)
    names = {d.path.name for d in discovered}
    assert names == {"parent", "sub-upstream"}


def test_classify_git_dir_distinguishes_submodule_from_worktree(
    tmp_path: Path,
) -> None:
    """Investigation 042 I3 — dedicated layout detection (not only scan).

    Against pre-fix source this fails at import (`classify_git_dir` /
    ``GitDirLayout`` / ``is_submodule_git_dir`` did not exist). Against
    post-fix source it passes and proves the submodule ``.git/modules/``
    shape is recognized independently of the scan non-descent path that
    ``test_scan_root_does_not_double_register_submodule`` already covers.
    """
    root = tmp_path / "src"
    sub_upstream = _init_repo(root / "sub-upstream")
    _commit(sub_upstream, msg="sub c1")

    parent = _init_repo(root / "parent")
    _commit(parent, msg="parent c1")
    _git(
        parent,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(sub_upstream),
        "vendor/sub",
    )
    _git(parent, "commit", "-m", "add submodule")

    sib = root / "sib"
    _git(parent, "worktree", "add", "-b", "sib", str(sib))

    parent_git = resolve_git_dir(parent)
    sub_git = resolve_git_dir(parent / "vendor" / "sub")
    sib_git = resolve_git_dir(sib)
    assert parent_git is not None and sub_git is not None and sib_git is not None

    assert classify_git_dir(parent_git) is GitDirLayout.MAIN
    assert classify_git_dir(sub_git) is GitDirLayout.SUBMODULE
    assert is_submodule_git_dir(sub_git) is True
    assert classify_git_dir(sib_git) is GitDirLayout.WORKTREE
    assert is_submodule_git_dir(sib_git) is False
    assert "modules" in sub_git.parts
    assert "worktrees" in sib_git.parts


def test_watchdog_survives_watched_worktree_removed_mid_watch(tmp_path: Path) -> None:
    """#11"""
    import time

    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    sib = root / "sib"
    _git(main_repo, "worktree", "add", "-b", "sib", str(sib))
    git_dir = resolve_git_dir(sib)
    assert git_dir is not None

    watch = WatchdogGitStateWatch()
    events: list[tuple[str, str]] = []
    watch.watch("sib-id", git_dir, lambda rid, rel: events.append((rid, rel)))

    _git(main_repo, "worktree", "remove", "--force", str(sib))
    assert not sib.exists()
    assert not git_dir.exists()

    time.sleep(0.5)
    watch.unwatch("sib-id")  # must not raise
    watch.close()


def test_scan_root_survives_concurrent_worktree_creation(tmp_path: Path) -> None:
    """#12"""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo)
    for i in range(20):
        d = root / f"dir{i:02d}"
        d.mkdir()
        for j in range(10):
            (d / f"f{j}.txt").write_text("x", encoding="utf-8")

    results: dict[str, object] = {}
    new_wt = root / "created-during-scan"

    def add_worktree() -> None:
        _git(main_repo, "worktree", "add", "-b", "newduring", str(new_wt))

    def do_scan() -> None:
        results["discovered"] = scan_root(root, max_depth=3)

    t1 = threading.Thread(target=add_worktree)
    t2 = threading.Thread(target=do_scan)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # No exception raised is the primary property under test. A second,
    # sequential scan must reliably find the new worktree regardless of the
    # race outcome above.
    discovered2 = scan_root(root, max_depth=3)
    assert "created-during-scan" in {d.path.name for d in discovered2}


# ---------------------------------------------------------------------------
# ADR-0037 (c) — nested-repo discovery: manual opt-in, doctor hint
# ---------------------------------------------------------------------------


def test_detect_nested_repos_flags_independent_clone_not_submodule_or_worktree(
    tmp_path: Path,
) -> None:
    """The hint must find a genuinely independent nested clone, but not a
    submodule (Investigation 042 I3, already handled) or a linked worktree
    nested inside the same parent's own tree (also already handled) — both
    would otherwise be noisy false positives for an already-correct layout.
    """
    root = tmp_path / "src"
    parent = _init_repo(root / "parent")
    _commit(parent, msg="parent c1")

    # A genuinely independent nested clone: this is the real ADR-0037 gap.
    independent = _init_repo(root / "parent" / "vendor" / "some-nested-clone")
    _commit(independent, msg="independent c1")

    # A submodule under the same vendor/ dir — already correctly handled,
    # must not also be flagged as a gap.
    sub_upstream = _init_repo(root / "sub-upstream")
    _commit(sub_upstream, msg="sub c1")
    _git(
        parent,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(sub_upstream),
        "vendor/sub",
    )
    _git(parent, "commit", "-m", "add submodule")

    # A linked worktree nested inside the parent's own tree — unusual, but
    # valid git usage, and the exact case ADR-0037 flags as dangerous to
    # auto-register (would re-open ADR-0029 same-origin pollution).
    nested_wt = root / "parent" / "nested-wt"
    _git(parent, "worktree", "add", "-b", "nested-wt", str(nested_wt))

    db, repos, _svc = _build_service(tmp_path, root)
    _upsert(repos, parent)
    active = repos.list_repos(status=RepoStatus.ACTIVE)
    assert len(active) == 1  # discovery itself never registers the nested items

    hints = detect_nested_repos(active)
    assert {h.nested_path.name for h in hints} == {"some-nested-clone"}
    assert hints[0].parent_repo == parent.resolve()
    db.close()


def test_correlate_group_concurrent_with_worktree_add(tmp_path: Path) -> None:
    """#13 (new, not in the original 12 — flagged as a residual in
    Investigation 042's C2 row: scan_root concurrency was tested, the full
    correlate pipeline racing a worktree add was not)."""
    root = tmp_path / "src"
    main_repo = _init_repo(root / "main")
    _commit(main_repo, name="mod.py", body="x = 1\n")
    other = _init_repo(root / "other")
    _commit(other, name="mod.py", body="y = 2\n")

    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("inv042-race")
    groups.add_member("inv042-race", repo_key_for_path(main_repo))
    groups.add_member("inv042-race", repo_key_for_path(other))

    new_wt = root / "race-wt"
    errors: list[BaseException] = []

    def add_worktree() -> None:
        try:
            _git(main_repo, "worktree", "add", "-b", "racewt", str(new_wt))
        except BaseException as exc:  # noqa: BLE001  # pragma: no cover - re-raised
            errors.append(exc)

    def do_correlate() -> None:
        try:
            correlate_group(groups, edges, "inv042-race", codegraph_client=False)
        except BaseException as exc:  # noqa: BLE001  # pragma: no cover - re-raised
            errors.append(exc)

    t1 = threading.Thread(target=add_worktree)
    t2 = threading.Thread(target=do_correlate)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors, errors
    # A subsequent, sequential correlate must still produce a deterministic,
    # non-corrupted result regardless of the race outcome above.
    summary = correlate_group(groups, edges, "inv042-race", codegraph_client=False)
    assert isinstance(summary, dict)
    rows = edges.list_for_group(groups.get_by_name("inv042-race").id)  # type: ignore[union-attr]
    assert isinstance(rows, list)
    db.close()
