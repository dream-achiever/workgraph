# SPDX-License-Identifier: Apache-2.0
"""Per-feature quality metrics with a trend (plan v5 H2, ADR-0082)."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.improve import metrics as mx

NOW = dt.datetime(2026, 11, 24, 18, 45)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def good(ctx: Any) -> dict[str, float | None]:
    return {"score": 0.8, "errors": 2.0, "later": None}


def boom(ctx: Any) -> dict[str, float | None]:
    raise RuntimeError("broken metric")


def _toml(folder: Path, body: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / "feature.toml"
    f.write_text(body)
    return f


def test_discover_reads_feature_tomls_and_hub_file(
    paths: HubPaths, tmp_path: Path
) -> None:
    root = tmp_path / "pkg"
    _toml(
        root / "a",
        'feature = "a"\n[[metrics]]\nentry = "m:f"\nlower = ["x"]\ngolden = "g.toml"\n',
    )
    _toml(root / "b" / "__pycache__", '[[metrics]]\nentry = "m:f"\n')
    (paths.agents_dir / "improve").mkdir()
    (paths.agents_dir / "improve" / "metrics.toml").write_text(
        '[[metrics]]\nfeature = "mine"\nrun = "echo {}"\ncwd = "~"\n'
    )
    specs = mx.discover(paths, root)
    assert [s.feature for s in specs] == ["a", "mine"]
    assert specs[0].lower == ("x",) and specs[0].golden == root / "a" / "g.toml"
    _toml(root / "c", '[[metrics]]\nentry = "m:f"\nrun = "x"\n')
    with pytest.raises(ValueError, match="exactly one"):
        mx.discover(paths, root)


def test_builtin_manifests_ship_and_import() -> None:
    import importlib

    specs = mx.discover(HubPaths(Path("/nonexistent")))
    features = {s.feature for s in specs}
    assert {"agents.career", "agents.study"} <= features
    for s in specs:
        module, _, name = s.entry.partition(":")
        assert callable(getattr(importlib.import_module(module), name))
        if s.golden:
            assert s.golden.is_file()


def test_run_records_numbers_skips_none_models_and_isolates_errors(
    paths: HubPaths, tmp_path: Path
) -> None:
    golden = tmp_path / "g.toml"
    golden.write_text("x = 1\n")
    specs = [
        mx.Spec(
            "f",
            tmp_path / "feature.toml",
            entry=f"{__name__}:good",
            lower=("errors",),
            golden=golden,
        ),
        mx.Spec("f", tmp_path / "feature.toml", entry=f"{__name__}:boom"),
        mx.Spec("g", tmp_path / "feature.toml", entry=f"{__name__}:good", models=True),
        mx.Spec(
            "h",
            tmp_path / "feature.toml",
            run=f"{sys.executable} -c "
            "\"import json; print(1); print(json.dumps({'n': 3}))\"",
        ),
    ]
    res = mx.run(paths, specs, now=NOW, with_models=False, version="abc")
    got = {(r["feature"], r["metric"]): r for r in res.rows}
    assert set(got) == {("f", "errors"), ("f", "score"), ("h", "n")}
    assert got[("f", "errors")]["higher"] is False and got[("f", "score")]["higher"]
    assert (
        got[("f", "score")]["inputs"]["golden"]
        and got[("f", "score")]["commit"] == "abc"
    )
    assert res.errors and "broken metric" in res.errors[0]
    assert res.skipped and "needs --models" in res.skipped[0]
    assert len(mx.read(paths)) == 3


def test_run_command_must_print_numbers(tmp_path: Path) -> None:
    spec = mx.Spec("x", tmp_path / "f.toml", run=f"{sys.executable} -c \"print('hi')\"")
    with pytest.raises(ValueError, match="JSON object"):
        mx.evaluate(spec, mx.Context(HubPaths(tmp_path), None, NOW))
    spec = mx.Spec(
        "x",
        tmp_path / "f.toml",
        run=f'{sys.executable} -c "print(\'{{\\"a\\": true}}\')"',
    )
    with pytest.raises(ValueError, match="not a number"):
        mx.evaluate(spec, mx.Context(HubPaths(tmp_path), None, NOW))


def _rows(values: list[float], higher: bool = True) -> list[dict[str, Any]]:
    return [
        {
            "at": f"2026-11-{10 + i:02d}T18:45:00",
            "feature": "f",
            "metric": "m",
            "value": v,
            "higher": higher,
        }
        for i, v in enumerate(values)
    ]


def test_trend_band_and_regression_both_directions() -> None:
    (t,) = mx.trends(_rows([0.80, 0.81, 0.79, 0.80, 0.80]))
    assert not t.regression and t.mean == pytest.approx(0.8, abs=1e-3)
    (t,) = mx.trends(_rows([0.80, 0.81, 0.79, 0.80, 0.60]))
    assert t.regression and t.best == 0.81
    (t,) = mx.trends(_rows([2, 2, 2, 2, 5], higher=False))
    assert t.regression and t.best == 2
    (t,) = mx.trends(_rows([2, 2, 2, 2, 1], higher=False))
    assert not t.regression  # an improvement is never a regression
    (t,) = mx.trends(_rows([0.8, 0.1]))
    assert not t.regression and t.band is None  # too little history to judge
    # only the last WINDOW runs set the band
    (t,) = mx.trends(_rows([0.0] * 5 + [0.9] * 7 + [0.85]))
    assert t.regression


def test_regression_opens_one_work_item_and_reuses_it(paths: HubPaths) -> None:
    from workgraph.agents import worklog

    (t,) = mx.trends(_rows([0.8, 0.8, 0.8, 0.8, 0.5]))
    first = mx.open_work(paths, [t])
    again = mx.open_work(paths, [t])
    assert first == again and len(first) == 1
    item = worklog.get_item(paths, first["f:m"])
    assert "quality regression f m" in item["title"]
    for _ in (1, 2):
        worklog.next_done(paths, first["f:m"], 1)
    worklog.set_status(paths, first["f:m"], "done")
    third = mx.open_work(paths, [t])
    assert third["f:m"] != first["f:m"]


def test_career_and_study_metrics_from_data(paths: HubPaths) -> None:
    from workgraph.agents.career import brag, debrief
    from workgraph.agents.career import metrics as cm
    from workgraph.agents.study import metrics as sm
    from workgraph.agents.study.runner import packs_dir

    ctx = mx.Context(paths, None, NOW)
    assert cm.brag_metrics(ctx) == {"confirmed_share": None, "unsourced_share": None}
    data = brag.load(paths)
    for status, uns in (("confirmed", ["40"]), ("dropped", []), ("confirmed", [])):
        eid = brag._add(
            data,
            {
                "title": "t",
                "action": "a",
                "unsourced": uns,
                "evidence": [],
                "origin": "rule",
            },
            status,
            "x",
        )
        assert eid
    brag.save(paths, data)
    got = cm.brag_metrics(ctx)
    assert (
        got["confirmed_share"] == pytest.approx(2 / 3) and got["unsourced_share"] == 0.5
    )
    debrief.record(paths, "Acme", "r", [{"asked": "Design Acme search"}], now=NOW)
    assert cm.debrief_metrics(ctx)["bank_leaks"] == 0.0
    bank = debrief.load_bank(paths)
    bank["questions"][0]["q"] = "Design Acme search"  # a leak planted by hand
    (debrief.bank_path(paths)).write_text(json.dumps(bank))
    assert cm.debrief_metrics(ctx)["bank_leaks"] == 1.0
    assert cm.mock_golden(ctx) == {"golden_agreement": None, "golden_in_band": None}
    folder = packs_dir(paths) / "2026-11-20-x"
    folder.mkdir(parents=True)
    (folder / "pack.json").write_text(
        json.dumps(
            {
                "questions": [
                    {"q": "a", "check": {"status": "verified"}},
                    {"q": "b", "check": {"status": "disputed", "open": ["x", "y"]}},
                    {"q": "c", "check": {"status": "unchecked"}},
                ]
            }
        )
    )
    got = sm.answer_quality(ctx)
    assert got == {"verified_share": 0.5, "disputed_share": 0.5, "open_points": 1.0}


def test_mock_golden_with_fake_judges(paths: HubPaths) -> None:
    from workgraph.agents.career import metrics as cm

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        strong = "p99 under 50 ms" in user or "Situation: our payment" in user
        lines = [
            "requirements",
            "api",
            "data_model",
            "estimates",
            "tradeoffs",
            "failure_modes",
            "situation",
            "ownership",
            "result",
            "reflection",
            "clarity",
        ]
        return json.dumps(
            {
                "lines": [
                    {"id": i, "score": 8 if strong else 2, "reason": ""} for i in lines
                ],
                "strong": [],
                "fix": [],
            }
        )

    installed = [{"name": "qwen3.5:9b", "size": 2}, {"name": "gemma4:12b", "size": 3}]
    golden = mx.package_root() / "agents" / "career" / "golden.toml"
    ctx = mx.Context(paths, golden, NOW, lambda: (chat, installed))
    got = cm.mock_golden(ctx)
    assert got == {"golden_agreement": 1.0, "golden_in_band": 1.0}
    assert sorted(ctx.used_models) == ["gemma4:12b", "qwen3.5:9b"]


def test_cli_metrics_status_and_schedule(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.__main__ import build_parser
    from workgraph.agents.improve import cli

    def run(*argv: str) -> str:
        args = build_parser().parse_args(["agents", "improve", *argv])
        assert cli.cmd_improve(args, paths) == 0
        return capsys.readouterr().out

    assert "agents.career" in run("metrics", "--list")
    assert "no metric runs yet" in run("status")
    out = run("metrics", "--feature", "agents.career")
    assert "no data yet" in out or "agents.career" in out
    job = json.loads(run("schedule", "print"))
    assert job["requires"] == ["ac-power", "memory"]
    assert "--models" in job["steps"][0]["argv"]


# ---------------------------------------------- tiers and not measured (ADR-0113)


def _tiered(
    values: list[float], tier: str, higher: bool = True
) -> list[dict[str, Any]]:
    return [r | {"tier": tier} for r in _rows(values, higher)]


def test_tiers_read_from_toml_and_recorded(paths: HubPaths, tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    _toml(
        root / "a",
        f'feature = "a"\n[[metrics]]\nentry = "{__name__}:good"'
        '\nlower = ["errors"]\nguardrail = ["errors"]\nobserve = ["later"]\n',
    )
    (spec,) = mx.discover(paths, root)
    assert spec.tier("errors") == "guardrail"
    assert spec.tier("later") == "observe" and spec.tier("score") == "success"
    res = mx.run(paths, [spec], now=NOW, with_models=False, version="abc")
    assert {r["metric"]: r["tier"] for r in res.rows} == {
        "errors": "guardrail",
        "score": "success",
    }


def test_guardrail_any_worsening_is_a_regression_without_a_band() -> None:
    # inside the success band (2 % of the mean): not a success regression ...
    (t,) = mx.trends(_rows([0.0, 0.0, 0.0, 0.0, 0.005], higher=False))
    assert not t.regression
    # ... but a hard rule: one more leak than last run counts, from run two
    (t,) = mx.trends(_tiered([0.0, 1.0], "guardrail", higher=False))
    assert t.regression and t.tier == "guardrail"
    (t,) = mx.trends(_tiered([1.0, 1.0], "guardrail", higher=False))
    assert not t.regression  # still bad, not worse: the open item stays
    (t,) = mx.trends(_tiered([2.0, 0.0], "guardrail", higher=False))
    assert not t.regression


def test_observe_tier_never_regresses_and_old_rows_are_success() -> None:
    (t,) = mx.trends(_tiered([1, 1, 1, 1, 90], "observe", higher=False))
    assert not t.regression and t.tier == "observe"
    (t,) = mx.trends(_rows([0.8, 0.8, 0.8, 0.8, 0.5]))
    assert t.tier == "success" and t.regression  # rows before tiers: unchanged
    (t,) = mx.trends(_tiered([0.8, 0.8, 0.8, 0.8, 0.5], "bogus"))
    assert t.tier == "success"


def test_a_series_missing_from_its_features_latest_run_is_not_measured() -> None:
    rows = _rows([0.8, 0.8, 0.8])
    rows.append(rows[-1] | {"metric": "other", "at": "2026-11-20T18:45:00"})
    elsewhere = rows[0] | {"feature": "g", "at": "2026-11-30T18:45:00"}
    got = {(t.feature, t.metric): t for t in mx.trends([*rows, elsewhere])}
    assert got["f", "m"].stale and not got["f", "other"].stale
    assert not got["g", "m"].stale  # another feature's later run does not count


def test_cli_status_groups_tiers_and_says_not_measured(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.__main__ import build_parser
    from workgraph.agents.improve import cli

    rows = _tiered([1, 1, 1, 1, 90], "observe", higher=False)
    rows += [r | {"metric": "leaks"} for r in _tiered([0.0, 1.0], "guardrail", False)]
    rows += [r | {"metric": "gone", "at": "2026-11-01T18:45:00"} for r in _rows([0.5])]
    path = mx.metrics_path(paths)
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    args = build_parser().parse_args(["agents", "improve", "status"])
    assert cli.cmd_improve(args, paths) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("REGRESSION  guardrail") and "leaks" in out[0]
    assert "NOT MEASURED (was 0.5 at 2026-11-01)" in out[1]
    assert out[2].startswith("observe") and "REGRESSION" not in out[2]
