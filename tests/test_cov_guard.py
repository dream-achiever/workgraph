# SPDX-License-Identifier: Apache-2.0
"""Coverage for guard.py: shell lexer edge cases, registries, logging, main."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from workgraph.agents import guard

# ---- lexer errors ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("ls >", "redirection without a target"),
        ("ls | | x", "empty pipeline stage"),
        ("ls ;; x", "case statement"),
        ("ls &> > x", "double redirection"),
        ("ls > > x", "double redirection"),
        ("echo a(b)", "function or array syntax"),
        ("1x=(1 2)", "function or array syntax"),
        ("ls )", "unbalanced )"),
        ("echo 'oops", "unterminated single quote"),
        ('echo "oops', "unterminated double quote"),
        ("echo `oops", "unterminated backtick"),
        ("echo ${oops", "unterminated ${"),
        ("$(echo hi", "unterminated substitution, subshell or heredoc"),
        ("cat <<EOF\nnot closed", "heredoc not closed"),
        ("(cat <<EOF\nhi\n)", "heredoc not closed"),
    ],
)
def test_lexer_rejects_unreadable_shell(text: str, message: str) -> None:
    with pytest.raises(guard.ShellParseError, match=re.escape(message)):
        guard._Lexer(text).parse()


def test_lexer_backtick_escapes_and_herestring() -> None:
    segs = guard._Lexer("echo `a \\` b \\x \\$y`").parse()
    assert segs[0].words == ["echo", guard._SUB]
    assert segs[0].subs == ["a ` b \\x $y"]
    seg = guard._Lexer("cat <<< 'kubectl delete x'").parse()[0]
    assert seg.words == ["cat"] and seg.stdin == ["kubectl delete x"]


def test_analyse_refuses_deep_nesting() -> None:
    with pytest.raises(guard.ShellParseError, match="nested too deep"):
        guard._analyse("ls", "", guard._MAX_DEPTH + 1, [], [])


def test_expansions_skip_escaped_substitutions() -> None:
    assert guard._expansions("a \\$(no) $(yes) `bt`") == ["yes", "bt"]


# ---- splitting -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("cat <<< 'kubectl delete x'", ["cat"]),
        ("cmd 2>/dev/null", ["cmd > /dev/null"]),
        ("ls | ", ["ls"]),
        ("ls ; ;", ["ls"]),
        ("ls &> out.log", ["ls &> out.log"]),
        ("ls &>> out.log", ["ls &>> out.log"]),
        ("(ls; pwd)", ["ls", "pwd"]),
        ("echo `date`", ["date", "echo"]),
        ('echo "a `date` b"', ["date", "echo"]),
        ('echo "a \\$x \\` \\" \\\\ b"', ["echo"]),
        ('echo "line\\\ncont"', ["echo"]),
        ("echo ${HOME}", ["echo"]),
        ("diff <(ls a) <(ls b)", ["ls a", "ls b", "diff '$(...)' '$(...)'"]),
        ("ls \\\nfoo", ["ls foo"]),
        (
            "cat <<EOF\n$(kubectl delete pod x)\n`helm uninstall y`\n\\$z\nEOF",
            ["kubectl delete pod x", "helm uninstall y", "cat"],
        ),
        ("sudo -u root kubectl delete pod x", ["kubectl delete pod x"]),
        ("env FOO=1 -S 'kubectl get pods' ", ["kubectl get pods"]),
        ("env -- ls", ["ls"]),
        ("timeout 5 kubectl delete pod x", ["kubectl delete pod x"]),
        ("env A=1 B=2 ls", ["ls"]),
        ("nice -n 5 FOO=1 ls", ["ls"]),
        (
            "bash -o pipefail -c 'kubectl get pods'",
            ["kubectl get pods", "bash -o pipefail -c"],
        ),
        ("bash script.sh", ["bash script.sh"]),
        ("bash -c", ["bash -c"]),
        ("bash -x", ["bash -x"]),
        (
            "ssh -p 22 host 'kubectl delete pod x'",
            ["kubectl delete pod x", "ssh -p 22 host"],
        ),
        ("ssh host", ["ssh host"]),
        ("ssh -v", ["ssh -v"]),
        ("watch -n 5 kubectl get pods", ["kubectl get pods", "watch -n 5"]),
        ("find . -name x -exec rm {} ;", ["rm {}", "find . -name x -exec rm {}"]),
        ("grep -e foo -e bar file", ["grep file"]),
        ("grep --regexp=foo file", ["grep file"]),
        ("grep -efoo file", ["grep file"]),
        ("grep -A 3 -- pattern file", ["grep -A 3 file"]),
        ("grep -i pat a b", ["grep -i a b"]),
        ("git commit -am 'msg here' file", ["git commit -a file"]),
        ("git commit --message='push origin' x", ["git commit x"]),
        ("git grep -n pattern", ["git grep -n"]),
        ("eval kubectl delete pod x", ["kubectl delete pod x", "eval"]),
        ("if true; then ls; fi", ["true", "ls"]),
        ("ls 2>&1 | cat", ["ls >& 1", "cat"]),
        ("echo hi | bash", ["echo", "hi", "bash"]),
        # a case is parsed (its branch bodies come out) and, as when it fell
        # back, the whole text is still matched first
        ("case x in a) ;; esac", ["case x in a) ;; esac"]),
        ("case $x in k) ls -l;; esac", ["case $x in k) ls -l;; esac", "ls -l"]),
        # a substitution in a case pattern runs: it is checked as a command
        (
            "case x in $(rm -rf x)) ;; esac",
            ["case x in $(rm -rf x)) ;; esac", "rm -rf x"],
        ),
        # unreadable text falls back to the whole command
        ("echo 'oops", ["echo 'oops"]),
    ],
)
def test_executed_commands(command: str, expected: list[str]) -> None:
    assert guard.executed_commands(command) == expected


# ---- aws -------------------------------------------------------------------------


def test_aws_operation_edges() -> None:
    assert guard.aws_operation(["ls", "-l"]) is None
    assert guard.aws_operation(["aws", "--output=json"]) is None
    assert guard.aws_operation(["aws", "--profile", "p", "s3"]) == ("s3", "")
    assert guard.aws_access("s3", "") == "read"
    assert guard._aws_cli(guard._Cmd(["aws", "--debug"], "aws --debug"), True) == (
        guard.Decision()
    )


# ---- registries ------------------------------------------------------------------


def test_load_prod_hosts_skips_bad_entries(tmp_path: Path) -> None:
    agents = tmp_path / ".agents"
    agents.mkdir()
    (agents / "connections.json").write_text(
        json.dumps(
            {
                "connections": {
                    "bad": "not a dict",
                    "db": {"environments": "prod", "hosts": ["DB.Example:5432", " "]},
                    "qa": {"environments": ["qa"], "hosts": ["qa.example"]},
                }
            }
        ),
        encoding="utf-8",
    )
    hosts = guard.load_prod_hosts(tmp_path)
    assert "db.example" in hosts
    assert "qa.example" not in hosts


def test_load_mcp_risk_skips_entries_without_block(tmp_path: Path) -> None:
    mcp = tmp_path / ".mcp"
    mcp.mkdir()
    (mcp / "servers.json").write_text(
        json.dumps(
            {
                "servers": {
                    "plain": {"command": "x"},
                    "Mongo-Prod": {
                        "workgraph": {
                            "access": "read-write",
                            "environments": ["Production"],
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    risk = guard.load_mcp_risk(tmp_path)
    assert risk == {"mongo-prod": {"read_write": True, "production": True}}


# ---- classify --------------------------------------------------------------------


def test_classify_shell_ignores_bad_extra_deny_regex() -> None:
    policy = {"extra_deny": ["(", "forbidden-word"]}
    assert guard.classify_shell("ls", policy).severity == guard.ALLOW
    d = guard.classify_shell("run forbidden-word", policy)
    assert d.severity == guard.DENY and d.rule == "policy-deny"


def test_classify_non_dict_args_and_bad_allow_regex() -> None:
    decision, label = guard.classify({"tool_name": "Bash", "tool_input": "x"}, {})
    assert decision.severity == guard.ALLOW and label == ""
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
    d1, _ = guard.classify(payload, {})
    assert d1.severity != guard.ALLOW
    d2, _ = guard.classify(payload, {"allow": ["(", "git push"]})
    assert d2.severity == guard.ALLOW


# ---- logging and lessons ---------------------------------------------------------


def test_log_swallows_os_errors(tmp_path: Path) -> None:
    (tmp_path / ".agents").write_text("a file, not a folder", encoding="utf-8")
    guard._log(tmp_path, "audit.jsonl", "line")  # no exception
    assert (tmp_path / ".agents").is_file()


def test_record_lesson_failure_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import lessons

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("no lessons")

    monkeypatch.setattr(lessons, "add_lesson", boom)
    guard._record_lesson(tmp_path, guard.Decision(guard.DENY, "r"), "s1")
    text = (tmp_path / ".agents" / "guard" / "errors.log").read_text("utf-8")
    assert "lesson: RuntimeError('no lessons')" in text


# ---- main ------------------------------------------------------------------------


def test_main_prints_decision_for_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    cmd = "kubectl delete pod x -n prod"
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = guard.main(["--client", "gemini"])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.err.startswith("workgraph guard:")
    assert captured.out == ""


def test_main_claude_json_on_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert guard.main([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"


def test_main_allow_prints_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert guard.main(["--client", "cursor"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
