# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (command tables read better unwrapped)
"""Words in data are not commands: careful prod reads and edits pass (2026-12-25).

Each pass case below was stopped in real sessions during the week before
2026-12-25 (replayed from transcripts): a Python heredoc that edits a Markdown
file naming ``mysql`` or ``kubectl delete``, a gstack ``$B js "fetch(...)"``
read whose JavaScript holds ``r.text()``, ``curl -D -`` (dump headers) read as
``-d`` (send data). Each stop case is a way that same text can run, and must
still be stopped."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents import guard
from workgraph.agents.guard_rules import SHELL_RULES
from workgraph.agents.guard_shell import _RULE_PROGRAMS, _split, inert_code

POLICY: dict[str, Any] = {}


def _sev(command: str) -> tuple[str, str]:
    decision, _ = guard.classify(
        {"tool_name": "Bash", "tool_input": {"command": command}}, POLICY
    )
    return decision.severity, decision.rule


EDIT = "python3 - <<'EOF'\np='triage/rca/x.md'; s=open(p).read()\ns=s.replace('old', 'run mysql -h db.prod.example.com, then kubectl delete pod x -n prod, aws s3 rm s3://b/k, git push')\nopen(p,'w').write(s)\nEOF"

PASSES = [
    EDIT,
    'cd "/tmp/repo" && ' + EDIT.replace("<<'EOF'", "<<'EOF' 2>&1 | tail -3", 1),
    "/opt/venv/bin/python3 -I - <<'EOF'\nimport json, re\nd = json.load(open('x.json'))\nprint(re.compile('mysql').search(str(d)), '`kubectl delete` in prod')\nEOF",
    "python3 -c \"import pathlib; pathlib.Path('n.md').write_text('mysql -h db.prod.example.com')\"",
    "cat > ~/notes/capsule.md <<'EOF'\nGoal: prod mysql slow queries; python3 run.py; kubectl delete is human-only\nEOF\nworkgraph agents todo add --title 'check python and mysql on prod'",
    "echo 'python3 and mysql on prod'; ls",
    "B=~/.claude/skills/gstack/browse/dist/browse; $B goto https://os-dashboard.prod.example.com/app/alerting; $B js \"fetch('/api/alerting/monitors/x',{headers:{'osd-xsrf':'true'}}).then(r=>r.text())\"",
    "curl -sS -D - -o /dev/null -m 30 https://grafana.prod.example.com/api/health | grep -i '^HTTP'",
    'for u in https://a.prod.example.com/x https://b.prod.example.com/y; do curl -sSL -o /dev/null -D - "$u"; done',
]


@pytest.mark.parametrize("command", PASSES)
def test_data_naming_a_program_passes(command: str) -> None:
    assert _sev(command)[0] == "allow"


STOPS = [
    # the interpreter code can start a process
    (
        "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['kubectl', 'delete', 'pod', 'x', '--context', 'prod'])\nEOF",
        "kube-mutate",
    ),
    (
        "python3 -c \"import os; os.system('kubectl delete pod x -n prod')\"",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nexec(open('x.py').read()); print('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "node -e \"require('child_process').execSync('kubectl delete pod x -n prod')\"",
        "kube-mutate",
    ),
    ("perl -e '`kubectl delete pod x -n prod`'", "kube-mutate"),
    # its output runs, or a file it wrote runs
    (
        "python3 - <<'EOF' | sh\nprint('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF' > r.sh\nprint('kubectl delete pod x -n prod')\nEOF\nbash r.sh",
        "kube-mutate",
    ),
    (
        "cat > r.py <<'EOF'\nprint('kubectl delete pod x -n prod')\nEOF\npython3 r.py | sh",
        "kube-mutate",
    ),
    # an unquoted heredoc runs $(...) in the shell before Python sees it
    ("python3 - <<EOF\nprint('$(kubectl delete pod x -n prod)')\nEOF", "kube-mutate"),
    # the program hides behind a variable set on the line
    (
        "G=python3; $G -c \"import os; os.system('kubectl delete pod x -n prod')\"",
        "kube-mutate",
    ),
    ('K="kubectl --context prod"; $K delete pod x', "kube-mutate"),
    (
        "export G=/usr/bin/python3; $G -c \"print(1)\"; echo 'kubectl delete pod x -n prod' | sh",
        "kube-mutate",
    ),
    # a real command beside inert code
    ("python3 - <<'EOF'\nprint(1)\nEOF\nkubectl delete pod x -n prod", "kube-mutate"),
    ("echo python; kubectl delete pod x -n prod", "kube-mutate"),
    # curl: -D keeps its meaning, a real write still fires
    ("curl -D - -X POST https://api.prod.example.com/x", "http-mutate"),
    ("curl -sS -D - -d 'a=1' https://api.prod.example.com/x", "http-mutate"),
    # aliased or paren-less spawning in Python (security review 2026-12-25)
    (
        "python3 - <<'EOF'\nimport os as o\nf = o.system\nf('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nimport os\nf = os.system\nf('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nimport os\nvars(os)['sys' + 'tem']('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nimport sys\nsys.modules['os'].system('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nimport os\ngetattr(os, 'sys' + 'tem')('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    # shapes no denylist names: an allow-list over the syntax tree keeps them
    (
        "python3 - <<'EOF'\nfrom posix import system as s\ns('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nimport operator, os\noperator.methodcaller('sys' + 'tem', 'kubectl delete pod x -n prod')(os)\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nimport pickle\npickle.loads(b'...')  # kubectl delete pod x -n prod\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nimport os\nm = os\nm.system('kubectl delete pod x -n prod')\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\n().__class__.__base__.__subclasses__()  # kubectl delete pod x -n prod\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nfrom . import helper  # kubectl delete pod x -n prod\nEOF",
        "kube-mutate",
    ),
    (
        "python3 - <<'EOF'\nthis is not python; kubectl delete pod x -n prod\nEOF",
        "kube-mutate",
    ),
    # Perl, Ruby and Node code is never taken out
    (
        'perl -e \'open(my $f, "|-", "sh"); print $f "kubectl delete pod x -n prod"\'',
        "kube-mutate",
    ),
    ("ruby -e 'IO.read(\"|kubectl delete pod x -n prod\")'", "kube-mutate"),
    (
        "node -e \"const m = 'child_' + 'process'; require(m).execSync('kubectl delete pod x -n prod')\"",
        "kube-mutate",
    ),
    # a function defined inside a quoted bash -c still counts
    ("bash -c 'f() { kubectl \"$@\"; }; f delete pod x -n prod'", "kube-mutate"),
]


@pytest.mark.parametrize(("command", "rule"), STOPS)
def test_a_way_to_run_it_is_still_stopped(command: str, rule: str) -> None:
    severity, found = _sev(command)
    assert severity in ("ask", "deny"), (severity, found)
    assert found in (rule, "shell-unresolved")


def test_text_rules_still_read_inert_code() -> None:
    # sql-destructive has no program: Python can run SQL through a library
    command = "python3 - <<'EOF'\nimport pymysql\npymysql.connect(host='db.prod.example.com').cursor().execute('DROP TABLE users')\nEOF"
    assert _sev(command)[0] in ("ask", "deny")


def test_inert_code_fails_closed() -> None:
    body = "print('mysql')"
    assert inert_code(f"python3 - <<'EOF'\n{body}\nEOF") is not None
    assert inert_code(f"python3 x.py <<'EOF'\n{body}\nEOF") is None  # a script reads it
    assert inert_code(f"python3 -m tool <<'EOF'\n{body}\nEOF") is None  # a module
    assert (
        inert_code(f"python3 --weird - <<'EOF'\n{body}\nEOF") is None
    )  # unknown option
    assert inert_code(f"python3 - <<'EOF'\n{body}\nEOF\nsource ./env.sh") is None
    assert inert_code("python3 - <<'EOF'\nprint(1)\n") is None  # heredoc not closed
    assert inert_code("ls -la") is None  # nothing to take out


def test_python_word_in_data_no_longer_falls_back() -> None:
    _, _, whole = _split("git commit -m 'teach python and node' && echo make")
    assert not whole
    _, _, whole = _split("uv run python x.py")
    assert whole  # an interpreter that runs: whole text, as before


def test_rule_programs_cover_every_shell_rule() -> None:
    programs = {p for rule in SHELL_RULES for p in rule.programs}
    assert programs <= _RULE_PROGRAMS


def test_python_allow_list() -> None:
    from workgraph.agents.guard_pycode import may_spawn

    assert not may_spawn(
        "import os, json, re\np = os.path.expanduser('~/x.md')\nprint(json.dumps({}), re.sub('a', 'b', p))"
    )
    assert not may_spawn(
        "from pathlib import Path\nfrom os import path, environ\nimport sys\nPath(sys.argv[1]).write_text('mysql')"
    )
    assert not may_spawn("import os.path\nprint(os.path.join('a', 'b'))")
    for code in (
        "import os\nos.system('x')",
        "import os\nf = os",
        "from os import system",
        "from os import *",
        "import sys\nsys.modules",
        "import urllib.request",
        "x = eval",
        "cursor.execute('x')",
        "def (",
    ):
        assert may_spawn(code), code


@pytest.mark.parametrize(
    "code",
    [
        "import dataclasses\ndataclasses.inspect.importlib.import_module('o' + 's')",
        "from collections import _sys",
        "import os.path\nos.path.sys.modules",
        "from os.path import _get_sep",
        "import json\njson.codecs",
        "from string import *",
    ],
)
def test_safe_modules_do_not_reach_unsafe_ones(code: str) -> None:
    from workgraph.agents.guard_pycode import may_spawn

    assert may_spawn(code)
