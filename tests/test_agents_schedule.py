# SPDX-License-Identifier: Apache-2.0
"""agents schedule: jobs, preconditions, triggers, remedies (ADR-0065)."""

from __future__ import annotations

import datetime as dt
import json
import plistlib
import subprocess
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import cli as scli
from workgraph.agents.schedule import conditions, launchd, remedies, runner
from workgraph.agents.schedule.model import (
    Job,
    Step,
    builtin_job,
    due_reason,
    load_jobs,
    load_state,
    save_jobs,
)

T0 = dt.datetime(2026, 11, 17, 9, 5)  # a Tuesday


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


class Clock:
    def __init__(self, now: dt.datetime) -> None:
        self.t = now

    def now(self) -> dt.datetime:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += dt.timedelta(seconds=s)


def make_env(
    clock: Clock,
    *,
    exits: list[int] | None = None,
    tail: str = "",
    routes: str = "default 192.168.1.1 UGScg en0\n",
    ac: bool = True,
    command_rc: list[int] | None = None,
) -> tuple[runner.Env, list[list[str]], list[tuple[str, str]]]:
    calls: list[list[str]] = []
    notes: list[tuple[str, str]] = []
    queue = list(exits or [0])
    rcs = list(command_rc or [0])

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        calls.append(argv)
        rc = queue.pop(0) if queue else 0
        return runner.StepResult(argv, rc, 0.1, tail if rc else "")

    def command(argv: list[str]) -> int:
        calls.append(["cmd", *argv])
        return rcs.pop(0) if len(rcs) > 1 else rcs[0]

    env = runner.Env(
        probes=conditions.Probes(
            routes=lambda: routes,
            tcp=lambda h, p: "",
            command=command,
            power=lambda: (ac, False),
            idle=lambda: 600.0,
        ),
        step=step,
        now=clock.now,
        sleep=clock.sleep,
        notify=lambda t, m: notes.append((t, m)) or True,
        advise=lambda p, j, t: "[local-draft] restart it",
        repair=lambda argv: 0,
        boot_time=lambda: "boot-1",
        net_fingerprint=lambda: "net-1",
    )
    return env, calls, notes


# ---- model ---------------------------------------------------------------------------
def test_validate_rejects_bad_jobs() -> None:
    with pytest.raises(ValueError, match="when should it run"):
        Job("a", [Step(["true"])]).validate()
    with pytest.raises(ValueError, match="HH:MM"):
        Job("a", [Step(["true"])], at=["9am"]).validate()
    with pytest.raises(ValueError, match="unknown precondition"):
        Job("a", [Step(["true"])], every_minutes=5, requires=["vpn"]).validate()
    with pytest.raises(ValueError, match="lower case"):
        Job("Bad Name", [Step(["true"])], every_minutes=5).validate()
    Job(
        "ok",
        [Step(["true"])],
        every_minutes=5,
        requires=[
            "host:example.org:22",
            "route:10.0.0.0/8",
            "command:true",
            "ac-power",
            "idle-minutes:5",
            "network",
            "not-low-power",
        ],
    ).validate()


def test_jobs_roundtrip(paths: HubPaths) -> None:
    job = Job("sync", [Step(["echo", "hi"], 30)], at=["08:00"], requires=["network"])
    save_jobs(paths, {"sync": job})
    raw = json.loads((paths.agents_dir / "schedule.json").read_text())
    assert raw["jobs"]["sync"]["steps"] == [{"argv": ["echo", "hi"], "timeout_s": 30}]
    back = load_jobs(paths)["sync"]
    assert back.steps[0].argv == ["echo", "hi"] and back.at == ["08:00"]


def test_steps_accept_strings() -> None:
    job = Job.from_json(
        {"name": "x", "steps": ["echo 'a b'", {"run": "ls -l", "timeout_s": 5}]}
    )
    assert job.steps[0].argv == ["echo", "a b"]
    assert job.steps[1].argv == ["ls", "-l"] and job.steps[1].timeout_s == 5


def test_due_by_slot_interval_events_and_days() -> None:
    job = Job("j", [Step(["x"])], at=["09:00"])
    assert due_reason(job, {}, T0, set()) == "slot 09:00"
    assert due_reason(job, {"last_attempt": "2026-11-17T09:01:00"}, T0, set()) == ""
    assert due_reason(job, {}, T0.replace(hour=8), set()) == ""
    every = Job("e", [Step(["x"])], every_minutes=30, on=["network-change"])
    assert due_reason(every, {}, T0, set()) == "first run"
    assert due_reason(every, {"last_attempt": "2026-11-17T09:00:00"}, T0, set()) == ""
    assert (
        due_reason(
            every, {"last_attempt": "2026-11-17T09:00:00"}, T0, {"network-change"}
        )
        == "event network-change"
    )
    weekend = Job("w", [Step(["x"])], every_minutes=5, days=["sat", "sun"])
    assert due_reason(weekend, {}, T0, set()) == ""


def test_once_per_day_after_success() -> None:
    job = Job(
        "j",
        [Step(["x"])],
        every_minutes=15,
        on=["wake"],
        once_per_day_after_success=True,
    )
    st = {"last_success": "2026-11-17T08:00:00", "last_attempt": "2026-11-17T08:00:00"}
    assert due_reason(job, st, T0, {"wake"}) == ""
    st = {"last_success": "2026-11-16T08:00:00", "last_attempt": "2026-11-16T08:00:00"}
    assert due_reason(job, st, T0, {"wake"}) == "event wake"


def test_deferred_keeps_slot_and_retries() -> None:
    job = Job("j", [Step(["x"])], at=["09:00"], retry_minutes=15)
    st = {"last_deferred": "2026-11-17T09:00:00"}
    assert due_reason(job, st, T0, set()) == ""  # 5 min later: wait
    assert (
        due_reason(job, st, T0 + dt.timedelta(minutes=11), set())
        == "retry after deferral"
    )


# ---- conditions ----------------------------------------------------------------------
NETSTAT = """Routing tables

Internet:
Destination        Gateway            Flags               Netif Expire
default            192.168.1.1        UGScg                 en0
10.20/16           link#20            UCS                 utun4
127                127.0.0.1          UCS                   lo0
192.168.1          link#11            UCS                   en0
"""


def test_route_and_network_checks() -> None:
    probes = conditions.Probes(routes=lambda: NETSTAT)
    assert conditions.check("route:10.20.5.0/24", probes) == ""
    assert "no route" in conditions.check("route:172.16.0.0/12", probes)
    assert conditions.check("network", probes) == ""
    no_default = conditions.Probes(routes=lambda: "Internet:\n127 127.0.0.1 UCS lo0\n")
    assert conditions.check("network", no_default) == "no default route"


def test_host_command_power_idle_checks() -> None:
    probes = conditions.Probes(
        tcp=lambda h, p: "" if p == 22 else "unreachable",
        command=lambda argv: 0 if argv == ["vpn-check", "--quiet"] else 1,
        power=lambda: (False, True),
        idle=lambda: 30.0,
    )
    assert conditions.check("host:git.example:22", probes) == ""
    assert "unreachable" in conditions.check("host:git.example", probes)
    assert conditions.check("command:vpn-check --quiet", probes) == ""
    assert "exited 1" in conditions.check("command:other", probes)
    assert conditions.check("ac-power", probes) == "on battery"
    assert conditions.check("not-low-power", probes) == "low power mode"
    assert "user active" in conditions.check("idle-minutes:5", probes)


# ---- runs ----------------------------------------------------------------------------
def test_run_ok_writes_report_state_history(paths: HubPaths) -> None:
    env, calls, notes = make_env(Clock(T0))
    job = Job("j", [Step(["a"]), Step(["b"])], every_minutes=5, notify="always")
    r = runner.run_job(paths, job, env=env)
    assert r.status == "ok" and calls == [["a"], ["b"]]
    js = load_state(paths)["jobs"]["j"]
    assert js["last_success"] == js["last_attempt"] == "2026-11-17T09:05:00"
    assert "ok" in runner.report_file(paths, "j").read_text()
    assert len(runner.history_file(paths).read_text().splitlines()) == 1
    assert notes and "ok" in notes[0][0]


def test_precondition_false_defers_and_runs_nothing(paths: HubPaths) -> None:
    env, calls, notes = make_env(Clock(T0), ac=False)
    job = Job("j", [Step(["a"])], every_minutes=5, requires=["ac-power"])
    r = runner.run_job(paths, job, env=env)
    assert r.status == "deferred" and r.deferred == ["ac-power: on battery"]
    assert calls == [] and notes == []
    js = load_state(paths)["jobs"]["j"]
    assert "last_attempt" not in js and js["last_skip_reason"] == "ac-power: on battery"
    forced = runner.run_job(paths, job, env=env, force=True)
    assert forced.status == "ok" and calls == [["a"]]


def test_ensure_then_wait_succeeds(paths: HubPaths) -> None:
    clock = Clock(T0)
    # command precondition fails twice, the ensure call is in between, then passes
    env, calls, _ = make_env(clock, command_rc=[1, 0, 1, 0])
    job = Job(
        "j",
        [Step(["sync"])],
        every_minutes=5,
        requires=["command:vpn-up"],
        ensure=["vpn-connect"],
        ensure_wait_minutes=30,
    )
    r = runner.run_job(paths, job, env=env)
    assert r.status == "ok"
    assert ["cmd", "vpn-connect"] in calls and ["sync"] in calls


def test_ensure_times_out_defers(paths: HubPaths) -> None:
    clock = Clock(T0)
    env, calls, _ = make_env(clock, command_rc=[1])
    job = Job(
        "j",
        [Step(["sync"])],
        every_minutes=5,
        requires=["command:vpn-up"],
        ensure=["vpn-connect"],
        ensure_wait_minutes=2,
    )
    r = runner.run_job(paths, job, env=env)
    assert r.status == "deferred" and ["sync"] not in calls
    assert clock.t - T0 >= dt.timedelta(minutes=2)


def test_failure_matches_remedy_and_runs_allowed_repair(paths: HubPaths) -> None:
    env, calls, notes = make_env(
        Clock(T0), exits=[0, 1], tail="Error: connect ECONNREFUSED 127.0.0.1:11434"
    )
    job = Job("j", [Step(["a"]), Step(["b"]), Step(["never"])], every_minutes=5)
    save_jobs(paths, {"j": job})
    r = runner.run_job(paths, job, env=env)
    assert r.status == "failed" and ["never"] not in calls
    assert r.remedy and r.remedy["name"] == "local-model-runtime-down"
    assert r.repair == "repair start-ollama: exit 0"
    assert notes and "failed" in notes[0][0]
    assert load_state(paths)["jobs"]["j"]["last_exit"] == 1
    assert any("job j failed" in line for line in runner.problem_lines(paths))


DNS_TAIL = (
    "error: Request failed\n  cause: dns error\n  cause: nodename nor servname provided"
)


def test_failure_without_internet_is_deferred_until_the_network_is_back(
    paths: HubPaths,
) -> None:
    env, _, notes = make_env(Clock(T0), exits=[2], tail=DNS_TAIL)
    env.probes.tcp = lambda h, p: "unreachable"  # the Mac is offline
    job = Job("j", [Step(["a"])], at=["10:30"])
    save_jobs(paths, {"j": job})
    r = runner.run_job(paths, job, env=env)
    assert r.status == "deferred" and r.deferred == [runner.OFFLINE_BLOCKER]
    js = load_state(paths)["jobs"]["j"]
    assert "failures" not in js and js["last_skip_reason"].startswith("network")
    assert not any("failed" in t for t, _ in notes)
    # internet up: the same error is the job's own (a dead host) and fails
    env2, _, _ = make_env(Clock(T0), exits=[2], tail=DNS_TAIL)
    assert runner.run_job(paths, job, env=env2).status == "failed"


MID_RUN_TAIL = (
    "ImportError: cannot import name 'siteindex_run' from "
    "'workgraph.agents.study' (/x/workgraph/agents/study/__init__.py)"
)


def test_step_reruns_once_after_workgraph_was_reinstalled_mid_run(
    paths: HubPaths,
) -> None:
    clock = Clock(T0)
    env, calls, _ = make_env(clock, exits=[1, 0], tail=MID_RUN_TAIL)
    busy = [True, True, False]  # the reinstall holds its lock for two polls
    env.installing = lambda: busy.pop(0) if busy else False
    job = Job("study", [Step(["tick"]), Step(["next"])], every_minutes=5)
    r = runner.run_job(paths, job, env=env)
    assert r.status == "ok" and calls == [["tick"], ["tick"], ["next"]]
    assert "reinstalled" in r.repair
    assert clock.t - T0 == dt.timedelta(seconds=2 * runner.ENSURE_POLL_S)


def test_step_failing_again_after_rerun_names_the_reinstall(paths: HubPaths) -> None:
    env, calls, _ = make_env(Clock(T0), exits=[1, 1], tail=MID_RUN_TAIL)
    env.installing = lambda: False
    r = runner.run_job(paths, Job("j", [Step(["a"])], every_minutes=5), env=env)
    assert r.status == "failed" and calls == [["a"], ["a"]]
    assert r.remedy and r.remedy["name"] == "updated-mid-run"


def test_other_import_errors_are_not_rerun(paths: HubPaths) -> None:
    env, calls, _ = make_env(
        Clock(T0), exits=[1], tail="ImportError: cannot import name 'x' from 'requests'"
    )
    r = runner.run_job(paths, Job("j", [Step(["a"])], every_minutes=5), env=env)
    assert r.status == "failed" and calls == [["a"]]


def test_unknown_failure_gets_advice_only_when_asked(paths: HubPaths) -> None:
    env, _, _ = make_env(Clock(T0), exits=[2], tail="weird thing happened")
    job = Job("j", [Step(["a"])], every_minutes=5)
    assert runner.run_job(paths, job, env=env).advice == ""
    env, _, _ = make_env(Clock(T0), exits=[2], tail="weird thing happened")
    job.advise = True
    r = runner.run_job(paths, job, env=env)
    assert r.remedy is None and r.advice.startswith("[local-draft]")


def test_exit_3_opens_a_todo(paths: HubPaths) -> None:
    env, _, _ = make_env(Clock(T0), exits=[3])
    r = runner.run_job(paths, Job("sync", [Step(["a"])], every_minutes=5), env=env)
    assert r.status == "review" and r.todo
    from workgraph.agents.todo import list_items

    assert any("scheduled job sync" in str(i) for i in list_items(paths))


def test_gaps_reported(paths: HubPaths, tmp_path: Path) -> None:
    (tmp_path / "repo-a").mkdir()
    env, _, notes = make_env(Clock(T0))
    job = Job(
        "j",
        [Step(["a"])],
        every_minutes=5,
        expects=[str(tmp_path / "repo-a"), str(tmp_path / "repo-b")],
    )
    save_jobs(paths, {"j": job})
    r = runner.run_job(paths, job, env=env)
    assert r.gaps == [f"expected input missing: {tmp_path / 'repo-b'}"]
    assert notes  # gaps notify
    assert any("repo-b" in line for line in runner.problem_lines(paths))


# ---- remedies ------------------------------------------------------------------------
def test_user_rows_first_and_repairs_allow_listed(paths: HubPaths) -> None:
    (paths.agents_dir / "remedies.json").write_text(
        json.dumps(
            {
                "remedies": [
                    {
                        "name": "mine",
                        "match": ["re:quota \\d+"],
                        "remedy": "wait",
                        "repair": "rm -rf /",
                    },
                ]
            }
        )
    )
    found = remedies.match(paths, "Quota 5 exceeded; 401")
    assert found and found.name == "mine" and found.source == "user"
    assert not found.repair_allowed
    ran, msg = remedies.run_repair(found, lambda a: pytest.fail("must not run"))
    assert not ran and "not on the allow-list" in msg
    assert remedies.match(paths, "HTTP 401 Unauthorized").name == "login-expired"  # type: ignore[union-attr]
    assert remedies.match(paths, "Could not resolve host: x").name == "network"  # type: ignore[union-attr]
    assert remedies.match(paths, "all fine") is None
    pull = remedies.Remedy("p", "pull", "pull-model:qwen3:1.7b")
    assert pull.repair_allowed
    seen: list[list[str]] = []
    remedies.run_repair(pull, lambda a: seen.append(a) or 0)
    assert seen == [["ollama", "pull", "qwen3:1.7b"]]


# ---- dispatcher ----------------------------------------------------------------------
def test_dispatch_events_and_one_at_a_time(paths: HubPaths) -> None:
    clock = Clock(T0)
    env, calls, _ = make_env(clock)
    save_jobs(
        paths,
        {
            "net": Job("net", [Step(["n"])], on=["network-change"], every_minutes=600),
            "login": Job("login", [Step(["l"])], on=["login"]),
            "clock": Job("clock", [Step(["c"])], at=["09:00"]),
        },
    )
    first = runner.dispatch(paths, env=env)
    assert first["events"] == ["login"]
    assert sorted(r["job"] for r in first["runs"]) == ["clock", "login", "net"]
    calls.clear()
    clock.t += dt.timedelta(minutes=5)
    assert runner.dispatch(paths, env=env)["runs"] == []
    env.net_fingerprint = lambda: "net-2"
    second = runner.dispatch(paths, env=env)
    assert second["events"] == ["network-change"] and [
        r["job"] for r in second["runs"]
    ] == ["net"]
    clock.t += dt.timedelta(minutes=45)
    assert runner.dispatch(paths, env=env)["events"] == ["wake"]
    with runner.machine_lock(paths):
        assert runner.dispatch(paths, env=env)["status"] == "busy"


def test_dispatch_survives_a_broken_job(paths: HubPaths) -> None:
    env, _, _ = make_env(Clock(T0))

    def boom(argv: list[str], t: int, log: Path) -> runner.StepResult:
        raise RuntimeError("bad")

    env.step = boom
    save_jobs(
        paths,
        {
            "a": Job("a", [Step(["x"])], every_minutes=5),
            "b": Job("b", [Step(["y"])], every_minutes=5),
        },
    )
    out = runner.dispatch(paths, env=env)
    assert [r["status"] for r in out["runs"]] == ["failed", "failed"]


def test_run_step_real_process(tmp_path: Path) -> None:
    log = tmp_path / "j.log"
    ok = runner.run_step(["/bin/sh", "-c", "echo hello; exit 4"], 10, log)
    assert ok.exit == 4 and "hello" in ok.tail and "exit 4" in log.read_text()
    slow = runner.run_step(["/bin/sh", "-c", "sleep 5"], 1, log)
    assert slow.timed_out and slow.exit == 124
    missing = runner.run_step(["/no/such/binary"], 5, log)
    assert missing.exit == 127


# ---- LaunchAgent ---------------------------------------------------------------------
def test_plist_one_dispatcher(paths: HubPaths) -> None:
    data = plistlib.loads(
        launchd.render_plist(paths, ["wg", "agents", "schedule", "dispatch"]).encode()
    )
    assert data["Label"] == "com.workgraph.agents-schedule"
    assert data["WatchPaths"] == ["/Library/Preferences/SystemConfiguration"]
    assert data["RunAtLoad"] is True and len(data["StartCalendarInterval"]) == 12
    path = data["EnvironmentVariables"]["PATH"].split(":")
    assert "/usr/sbin" in path and "/sbin" in path
    assert data["StandardOutPath"].endswith(
        "Library/Logs/workgraph/jobs/dispatcher.out.log"
    )


def test_install_uninstall_with_fake_launchctl(paths: HubPaths) -> None:
    seen: list[list[str]] = []

    def fake(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        out = (
            "state = waiting\nruns = 3\nlast exit code = 0\n"
            if argv[0] == "print"
            else ""
        )
        return subprocess.CompletedProcess(argv, 0, out, "")

    dest = launchd.install(paths, launchctl=fake)
    assert dest.is_file() and str(paths.home) in str(dest)
    assert [a[0] for a in seen] == ["bootout", "bootstrap"]
    st = launchd.status(paths, launchctl=fake)
    assert st["installed"] and st["loaded"] and st["last_exit_code"] == "0"
    assert launchd.uninstall(paths, launchctl=fake) and not dest.exists()


# ---- built-ins, migration, CLI ----
def test_builtin_jobs_valid() -> None:
    for kind in ("brief", "learn"):
        job = builtin_job(kind)
        job.validate()
        assert job.steps[0].argv[0] == "workgraph"


def test_migrate_brief(paths: HubPaths) -> None:
    from workgraph.agents.brief import schedule as brief_schedule

    plist = brief_schedule.plist_file(paths)
    assert str(paths.home) in str(plist)
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    removed: list[HubPaths] = []

    def uninstall(p: HubPaths) -> bool:
        removed.append(p)
        plist.unlink()
        return True

    notes = scli.migrate_brief(paths, uninstall)
    assert "brief" in load_jobs(paths) and removed == [paths] and len(notes) == 2
    assert scli.migrate_brief(paths, uninstall) == []  # idempotent


def _cli(paths: HubPaths, *argv: str) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    scli.add_schedule_parser(parser.add_subparsers(dest="command"))
    return scli.cmd_schedule(parser.parse_args(["schedule", *argv]), paths)


def test_cli_add_list_remove_and_todo(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _cli(
            paths,
            "add",
            "refs",
            "--step",
            "echo one",
            "--step",
            "echo two",
            "--at",
            "07:30",
            "--requires",
            "network",
            "--once-per-day",
            "--json",
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["todo"] and out["job"]["once_per_day_after_success"] is True
    assert _cli(paths, "add", "bad", "--step", "x") == 2
    assert "when should it run" in capsys.readouterr().out
    assert _cli(paths, "add", "learn", "--builtin", "learn") == 0
    assert set(load_jobs(paths)) == {"refs", "learn"}
    assert _cli(paths, "list") == 0 and "refs: at 07:30" in capsys.readouterr().out
    assert _cli(paths, "remove", "refs") == 0 and set(load_jobs(paths)) == {"learn"}
    assert _cli(paths, "remove", "refs") == 2


def test_cli_remedies_match(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "remedies", "--match", "fatal: could not resolve host") == 0
    assert "network" in capsys.readouterr().out
    assert _cli(paths, "remedies", "--match", "nothing known") == 1


def test_guard_makes_install_human_only() -> None:
    from workgraph.agents import guard

    # Registering or installing a job is human-only: jobs run unattended later.
    for sub in ("add x --step 'echo hi' --every 5", "remove x", "install", "uninstall"):
        decision = guard.classify_shell(f"workgraph agents schedule {sub}", {})
        assert decision.rule == "hub-human-only", sub
    for sub in ("list", "status", "logs x"):
        decision = guard.classify_shell(f"workgraph agents schedule {sub}", {})
        assert decision.severity == "allow", sub


def test_review_and_session_show_failed_jobs(paths: HubPaths) -> None:
    from workgraph.agents import review

    env, _, _ = make_env(Clock(T0), exits=[1], tail="boom")
    job = Job("j", [Step(["a"])], every_minutes=5)
    save_jobs(paths, {"j": job})
    runner.run_job(paths, job, env=env)
    assert runner.failed_count(paths) == 1
    assert "1 scheduled job(s) failed" in review.session_block(paths, project="x")
    assert review.job_lines(paths)


def test_quiet_hours_job_runs_only_at_its_times() -> None:
    from workgraph.agents.schedule.model import Job, Step, due_reason

    job = Job(
        "leads",
        [Step(["true"])],
        at=["11:00", "19:30"],
        on=["login"],
        every_minutes=10,
        quiet_hours=True,
    )
    work = dt.datetime(2026, 11, 24, 16, 45)
    last = {"last_attempt": "2026-11-24T11:00:00"}
    # the 16:45 login catch-up and the interval do not run in quiet hours
    assert due_reason(job, last, work, {"login"}, quiet=True) == ""
    deferred = {**last, "last_deferred": "2026-11-24T12:00:00"}
    # a slot deferred (e.g. no network) still retries: the day's run happens
    assert due_reason(job, deferred, work, set(), quiet=True) == "retry after deferral"
    # an `at` time still runs (e.g. the 11:00 "cards off")
    assert due_reason(job, {}, work, set(), quiet=True) == "slot 11:00"
    # outside quiet hours, and for a job without quiet_hours, nothing changed
    assert due_reason(job, last, work, {"login"}, quiet=False) == "event login"
    job.quiet_hours = False
    assert due_reason(job, last, work, {"login"}, quiet=True) == "event login"


def test_dispatch_reads_quiet_hours_from_study_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.schedule.model import Job, Step, save_jobs

    paths = HubPaths(tmp_path)
    save_jobs(
        paths,
        {"leads": Job("leads", [Step(["true"])], on=["login"], quiet_hours=True)},
    )
    monkeypatch.setattr(runner, "detect_events", lambda p, e: {"login"})
    ran: list[str] = []
    monkeypatch.setattr(
        runner, "run_job", lambda p, job, env, reason: ran.append(reason) or _Rep()
    )
    env = runner.Env(now=lambda: dt.datetime(2026, 11, 25, 14, 0))  # Wed, work
    assert runner.dispatch(paths, env=env)["runs"] == [] and ran == []
    env = runner.Env(now=lambda: dt.datetime(2026, 11, 25, 20, 0))
    runner.dispatch(paths, env=env)
    assert ran == ["event login"]


class _Rep:
    def to_json(self) -> dict[str, str]:
        return {"status": "ok"}
