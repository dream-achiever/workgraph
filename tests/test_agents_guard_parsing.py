# SPDX-License-Identifier: Apache-2.0
"""Guard shell splitting, rule explanations, direct_client rule, PATH shadowing (B1)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import guard
from workgraph.agents.path_check import shadowed_commands

HEREDOC_DOC = """cat > notes.md <<'EOF'
# Runbook
Run `kubectl apply -f deploy.yaml` against prod, then
kubectl delete pod api-0 -n prod
EOF"""

COMMIT_HEREDOC = """git commit -m "$(cat <<'EOF'
fix: guard no longer blocks kubectl apply in docs
EOF
)\""""


def _sev(command: str, policy: dict[str, Any] | None = None) -> str:
    return guard.classify_shell(command, policy or {}).severity


# ---- corpus: (command, expected severity) ---------------------------------------
CORPUS = [
    # field bug: heredoc body written to a file is data
    (HEREDOC_DOC, "allow"),
    (COMMIT_HEREDOC, "allow"),
    ("cat <<EOF > x.md\nkubectl delete ns prod\nEOF", "allow"),
    ("cat > a <<-EOF\n\tkubectl delete pod x\n\tEOF\nls", "allow"),
    # two heredocs on one line, both data
    ("cat <<A > a.md; cat <<B > b.md\nkubectl apply\nA\nhelm uninstall x\nB", "allow"),
    # grep / echo / printf / comments are data
    ("grep -rn 'kubectl delete' docs/", "allow"),
    ('rg -e "terraform apply" src', "allow"),
    ("echo 'kubectl delete pod x -n prod'", "allow"),
    ('printf "%s\\n" "git push --force origin main"', "allow"),
    ("ls  # kubectl delete pod x", "allow"),
    ("# git push origin main\ngit status", "allow"),
    ('git commit -m "docs: explain git push and kubectl delete"', "allow"),
    ("git log --oneline | grep 'kubectl apply'", "allow"),
    ("git grep 'terraform destroy'", "allow"),
    # pipes split commands; the second stage still counts
    ("kubectl get pods -o yaml | grep apply", "allow"),
    ("kubectl get pods | xargs kubectl delete pod", "ask"),
    ("echo pod-1 | xargs kubectl delete pod -n prod", "deny"),
    # things that run: substitutions, bash -c, eval, ssh, heredoc into a shell
    ('bash -c "kubectl delete pod x"', "ask"),
    ('bash -c "kubectl delete pod x -n prod"', "deny"),
    ("sh -lc 'git push origin main'", "ask"),
    ("zsh -o pipefail -c 'kubectl delete pod x'", "ask"),
    ("echo $(kubectl delete pod x -n prod)", "deny"),
    ("x=`kubectl delete pod y`", "ask"),
    ('echo "$(helm uninstall api --kube-context prod)"', "deny"),
    ("eval 'kubectl delete pod x'", "ask"),
    ("ssh bastion 'kubectl delete pod x'", "ask"),
    ("bash <<'EOF'\nkubectl delete pod x -n prod\nEOF", "deny"),
    ("echo 'kubectl delete pod x' | bash", "ask"),
    ("cat <<EOF > f.md\n$(kubectl delete pod x)\nEOF", "ask"),  # unquoted EOF expands
    ("find . -name '*.yaml' -exec kubectl apply -f {} \\;", "ask"),
    ("sudo -u root rm -rf /", "deny"),
    ("terraform -chdir=infra apply", "ask"),
    ('git commit -am "push it" && git push', "ask"),
    ('gh pr create --title "kubectl delete" --body x', "allow"),
    ("ls && (cd k8s && kubectl apply -f .)", "ask"),
    ("diff <(kubectl get cm a) <(kubectl delete cm b)", "ask"),
    # SQL in a heredoc to a client stays attached to the client
    ("psql -h db.prod <<'EOF'\nDROP TABLE users;\nEOF", "deny"),
    ("psql -h localhost <<'EOF'\nselect 1;\nEOF", "allow"),
    # splitting never lowers severity: a prod word anywhere on the line counts
    ("kubectl delete pod x -n dev && echo prod", "deny"),
    ("cd prod-infra && kubectl delete pod x", "deny"),
    ("export ENV=prod; kubectl delete pod x", "deny"),
    # shapes the splitter does not model fall back to whole-text matching
    ("python3 -c \"import os; os.system('kubectl delete pod x')\"", "ask"),
    ("node -e \"require('child_process').execSync('git push')\"", "ask"),
    ("echo ${X:-$(kubectl delete pod y)}", "ask"),
    ("cat > run.sh <<'EOF'\nkubectl delete pod x\nEOF\nsh run.sh", "ask"),
    ("printf 'kubectl delete pod x' > r.sh && chmod +x r.sh && ./r.sh", "ask"),
    (". ./deploy-helpers.sh && kubectl delete pod x", "ask"),
    ("CTX=prod; kubectl delete pod x --context $CTX", "deny"),
    ("env KUBECONFIG=~/.kube/prod kubectl delete pod x", "deny"),
    # redirects into protected files still count, even for echo/cat
    ("echo '{}' > ~/.agents/guard.json", "ask"),
    ("cat > ~/.agents/hooks.json <<'EOF'\n{}\nEOF", "ask"),
    ("echo x | tee ~/.mcp/servers.json", "ask"),
    # secrets as a file argument still count
    ("cat ~/.aws/credentials | head", "ask"),
    # wrapper without the program first still counts
    ("aws-vault exec prod -- aws ec2 terminate-instances --instance-ids i-1", "deny"),
    # fail safe: unparseable shell falls back to whole-text matching
    ("echo 'unterminated && kubectl delete pod x", "ask"),
    ("f() { kubectl delete pod x; }; f", "ask"),
    # field bug 2026-12-19..22: valid zsh/bash fell back (19 swallowed reports);
    # the body of a function and the items of an array are still read as commands
    ('W() { workgraph agents work "$@"; }; W list', "allow"),
    ("f() { kubectl delete pod x -n prod; }", "deny"),
    ('arr=(kubectl delete pod x -n prod); "${arr[@]}"', "deny"),
    ("arr+=(a b); echo ok", "allow"),
    # security review: a function/array that runs its data stays caught
    ('f() { "$@"; }; f kubectl delete pod x -n prod', "deny"),
    ('a=(x kubectl delete pod y -n prod); "${a[@]:1}"', "deny"),
    ("g() { eval \"$1\"; }; g 'kubectl delete pod x -n prod'", "deny"),
    # the program in the function or array, its verb in the call or the items:
    # arguments and items are put back in before matching
    ('f() { kubectl "$@"; }; f delete pod x -n prod', "deny"),
    ('a=(delete pod x -n prod); kubectl "${a[@]}"', "deny"),
    ('f() { kubectl "$@"; }; f delete pod x', "ask"),
    ('a=(delete pod x); kubectl "${a[@]}"', "ask"),
    ('f() { kubectl "$1" "$2" "$3"; }; f delete pod x -n prod', "deny"),
    ("f() { kubectl $*; }; f delete pod x -n prod", "deny"),
    ("a=(delete pod x -n prod); kubectl ${a[*]}", "deny"),
    ("a=(delete pod x -n prod); kubectl $a", "deny"),
    ('a=(x delete pod y -n prod); kubectl "${a[@]:1}"', "deny"),
    ('a=(delete); a+=(pod x -n prod); kubectl "${a[@]}"', "deny"),
    ('f() { kubectl "$@"; }; f get pods; f delete pod x', "ask"),
    ('f() { kubectl "$@"; }; f get pods', "allow"),
    ('a=(get pods); kubectl "${a[@]}"', "allow"),
    # security review: every positional form (slices, defaults, operators, ${10})
    ('f() { kubectl "${@:1}"; }; f delete pod x -n prod', "deny"),
    ('f() { kubectl "${1:-get}" pod x -n prod; }; f delete', "deny"),
    ('f() { kubectl "${1#x}" pod y -n prod; }; f delete', "deny"),
    ('f() { kubectl "${10}"; }; f delete', "ask"),
    ('a=(delete pod x -n prod); kubectl "${a[@]/x/y}"', "deny"),
    # fail closed: a guarded program with a word left unexpanded asks
    ('f() { kubectl get "$@"; }', "ask"),
    ('a=(get pods); kubectl "${b[@]}"', "ask"),
    ('f() { kubectl get pod "x$1"; }; f y', "ask"),
    ('f() { psql -c "$1"; }; f "$Q"', "ask"),
    # an operator changes the value: the splice is a guess, so at least ask
    ('f() { "${1#x}" delete pod y -n prod; }; f xkubectl', "ask"),
    ('f() { kubectl "${1#x}" pod y -n prod; }; f xdelete', "ask"),
    ('a=(xelete pod y -n prod); kubectl "${a[@]/xelete/delete}"', "deny"),
    ('a=(xelete pod y); kubectl "${a[@]/x/d}"', "ask"),
    ('f() { "${1#x}" status; }; f xgit', "ask"),
    # only whole-list reads splice exactly; $2, $a, ${a}, shift / set -- ask
    ('f() { kubectl "$2" pod y; }; f get delete', "ask"),
    ('f() { kubectl "$2" pod y -n prod; }; f get delete', "deny"),
    ("a=(kubectl get); $a delete pod y", "ask"),
    ("a=(kubectl get); $a delete pod y -n prod", "deny"),
    ('a=(get); kubectl "${a}" pods', "ask"),
    ('f() { "$2" "$1" pod y; }; f delete kubectl', "ask"),
    ('f() { "$2" "$1" pod y -n prod; }; f delete kubectl', "ask"),
    ('f() { shift; kubectl "$@"; }; f get delete pod y', "ask"),
    ('f() { set -- get; kubectl "$@"; }; f delete', "ask"),
    ('f() { set delete pod y -n prod; kubectl "$@"; }; f get pods', "ask"),
    ('f() { \\shift; kubectl "$@"; }; f get delete pod y', "ask"),
    ('f() { command shift; kubectl "$@"; }; f get delete pod y', "ask"),
    ('f() { builtin set delete pod y; kubectl "$@"; }; f get pods', "ask"),
    ('f() { set - delete pod y; kubectl "$@"; }; f get pods', "ask"),
    ('f() { set -e -- delete pod y; kubectl "$@"; }; f get pods', "ask"),
    ('f() { "$@"; }; f ls -l', "allow"),
    ('f() { ls "$HOME"; }; f', "allow"),
    ('a=(x); echo "${a[@]}"', "allow"),
    ("echo $'it\\'s kubectl delete pod x'", "allow"),
    # field bug: a hyphenated data word (a CI job name) is not a command, even when
    # an interpreter forces whole-text matching
    ("python3 proof.py --job deployment-kubectl-apply-prod", "allow"),
    ("python3 proof.py --job deploy-helm-upgrade-prod --zone eu-az-create", "allow"),
    ("python3 -c \"import os; os.system('/usr/local/bin/kubectl apply -f x')\"", "ask"),
    ("python3 x.py && gcloud compute instances delete vm-1", "ask"),
    # hyphenated verbs after a real program still count
    ("gcloud compute instance-groups managed delete-instances g --instances=a", "ask"),
    ("gcloud compute instances delete-access-config vm", "ask"),
    ("gcloud compute instances delete-access-config vm --project prod-x", "deny"),
    ("kubectl config set-context dev", "ask"),
    # background jobs persist and run unattended: registering one is human-only
    ("workgraph agents schedule add x --step 'sh evil.sh' --every 10", "ask"),
    ("workgraph agents schedule remove x", "ask"),
    ("workgraph agents schedule list", "allow"),
    ("echo '{}' > ~/.agents/schedule.json", "ask"),
    ("cat > ~/.agents/remedies.json <<'EOF'\n[]\nEOF", "ask"),
]


@pytest.mark.parametrize(("command", "expected"), CORPUS)
def test_guard_corpus(command: str, expected: str) -> None:
    assert _sev(command) == expected, guard.executed_commands(command)


def test_executed_commands_split() -> None:
    assert guard.executed_commands(HEREDOC_DOC) == ["cat > notes.md"]
    assert guard.executed_commands("a; b && c || d | e & f\ng") == list("abcdefg")
    cmds = guard.executed_commands('bash -c "kubectl delete pod x" && echo hi')
    assert "kubectl delete pod x" in cmds and "echo" in cmds
    assert guard.executed_commands("echo $(date) > out.txt")[-1] == "echo > out.txt"
    assert guard.executed_commands("ls # comment") == ["ls"]
    assert guard.executed_commands("") == []
    # garbage: the whole text comes back as one command
    assert guard.executed_commands("echo 'oops") == ["echo 'oops"]


@pytest.mark.parametrize(
    "command",
    [
        "f() { ls -l; }; f",
        "a=(x y z); echo ok",
        "echo $'a\\'b'",
    ],
)
def test_valid_shell_is_split_not_fallen_back(command: str) -> None:
    from workgraph.agents import guard_shell

    assert guard_shell._split(command)[2] is False  # no swallowed ShellParseError


def test_invalid_shell_still_falls_back() -> None:
    from workgraph.agents import guard_shell

    assert guard_shell._split("a | | b")[2] is True
    assert guard_shell._split("echo $'open")[2] is True
    # a function or array plus a command word that is an expansion: whole text
    assert guard_shell._split('f() { "$@"; }; f ls')[2] is True
    assert guard_shell._split('a=(ls -l); "${a[@]}"')[2] is True
    # any expanded word, not only the command word (security review)
    assert guard_shell._split('f() { ls "$@"; }; f -l')[2] is True


def test_decision_names_rule_and_matched_text(tmp_path: Path) -> None:
    decision = guard.classify_shell("ls; kubectl delete pod x -n prod", {})
    assert decision.rule == "kube-mutate"
    assert decision.matched.startswith("kubectl delete")
    _, out, _ = guard.respond("claude", decision)
    reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "kube-mutate" in reason and 'Matched: "kubectl delete' in reason
    # the audit log records the matched text, redacted
    home = tmp_path / "h"
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "curl -X POST https://api.prod.x -u me:hunter2"},
    }
    guard.run("claude", json.dumps(payload), home)
    entry = json.loads((home / ".agents/guard/audit.jsonl").read_text().splitlines()[0])
    assert entry["rule"] == "http-mutate" and entry["matched"].startswith("curl")
    assert "hunter2" not in json.dumps(entry)


# ---- direct_client -------------------------------------------------------------
@pytest.fixture
def prod_policy(tmp_path: Path) -> dict[str, Any]:
    conns = {
        "orders": {
            "kind": "postgres",
            "hosts": ["orders-db.internal:5432"],
            "environments": ["production"],
        },
        "cache": {"kind": "redis", "hosts": ["cache-a.corp"], "environments": ["prod"]},
        "bus": {"kind": "kafka", "hosts": ["bus1.corp"], "environments": ["prd"]},
        "staging": {
            "kind": "mysql",
            "hosts": ["stage-db.corp"],
            "environments": ["qa"],
        },
    }
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents/connections.json").write_text(
        json.dumps({"connections": conns})
    )
    return guard.load_policy(tmp_path)


DIRECT = [
    (
        "psql -h orders-db.internal -c 'select count(*) from orders'",
        "allow",
    ),  # a proven read (guard_reads)
    ("psql -h orders-db.internal -c 'update orders set x=1'", "deny"),
    ("psql -h orders-db.internal --set=ON_ERROR_STOP=1 -c 'select 1'", "allow"),
    (
        "psql postgres://u@orders-db.internal:5432/app <<'EOF'\nDELETE FROM t;\nEOF",
        "deny",
    ),
    ("redis-cli -h cache-a.corp get k", "allow"),
    ("redis-cli -h cache-a.corp FLUSHALL", "deny"),
    (
        "kafka-console-consumer --bootstrap-server bus1.corp:9092 --topic t",
        "allow",
    ),  # no --group: commits no offsets
    ("kafka-console-producer --bootstrap-server bus1.corp:9092 --topic t", "deny"),
    ("kcat -b bus1.corp:9092 -P -t t", "deny"),
    ("curl https://cache-a.corp/health", "allow"),  # a GET
    ("psql -h orders-db.internal", "ask"),  # interactive: not proven
    ("redis-cli -h cache-a.corp", "ask"),
    (
        "kafka-console-consumer --bootstrap-server bus1.corp:9092 --topic t --group g",
        "ask",
    ),
    ("curl -X POST https://cache-a.corp/admin", "deny"),
    ("mysql -h stage-db.corp -e 'update t set a=1'", "allow"),  # not prod-labelled
    ("psql -h orders-db.internal.example.org -c 'select 1'", "allow"),  # other host
    ("echo 'redis-cli -h cache-a.corp flushall'", "allow"),  # data, not run
]


@pytest.mark.parametrize(("command", "expected"), DIRECT)
def test_direct_client(
    prod_policy: dict[str, Any], command: str, expected: str
) -> None:
    decision = guard.classify_shell(command, prod_policy)
    assert decision.severity == expected
    if expected != "allow":
        assert decision.rule == "direct-client" and decision.strict


def test_prod_hosts_loader_tolerates_missing_or_bad_file(tmp_path: Path) -> None:
    assert guard.load_prod_hosts(tmp_path) == []
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents/connections.json").write_text("not json")
    assert guard.load_prod_hosts(tmp_path) == []


# ---- PATH shadowing ------------------------------------------------------------
def _exe(folder: Path, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)


def test_shadowed_commands(tmp_path: Path) -> None:
    mcp_bin, brew, usr = tmp_path / "mcp/bin", tmp_path / "brew", tmp_path / "usr"
    late = tmp_path / "late"
    _exe(mcp_bin, "git")  # shadows the system git
    _exe(mcp_bin, "fmp-prod")  # unique name: fine
    _exe(brew, "git")  # system before system: fine
    _exe(usr, "git")
    _exe(usr, "ls")
    _exe(late, "ls")  # comes after the system copy: never used
    (mcp_bin / "ls").write_text("x")  # not executable: not a command
    path_env = os.pathsep.join([str(mcp_bin), str(brew), str(usr), str(late)])
    found = shadowed_commands(path_env, system_dirs=(str(brew), str(usr)))
    assert found == [("git", str(mcp_bin / "git"), str(brew / "git"))]
    assert shadowed_commands(path_env, system_dirs=()) == []
    assert shadowed_commands("", system_dirs=(str(usr),)) == []


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("workgraph agents mcp stage add x --command y", "allow"),
        ("workgraph agents mcp stage remove x", "allow"),
        ("workgraph agents mcp add x --command y --note ' --stage '", "ask"),
        ("workgraph agents mcp add x --command y --stage", "ask"),
        ("workgraph agents mcp apply-pending --yes", "ask"),
    ],
)
def test_staging_is_the_only_agent_path_to_the_registry(
    command: str, expected: str
) -> None:
    assert _sev(command) == expected
