# SPDX-License-Identifier: Apache-2.0
"""Which hosts an MCP server was configured for, and whether they answer."""

from __future__ import annotations

import socket

import pytest

from workgraph.agents import mcp_reach as R


@pytest.mark.parametrize(
    ("env", "want"),
    [
        ({"MYSQL_HOST": "db.test", "MYSQL_PORT": "3306"}, [("db.test", 3306)]),
        ({"REDIS_HOST": "cache.test"}, [("cache.test", None)]),
        ({"PG_HOST": "pg.test:6543"}, [("pg.test", 6543)]),
        ({"MDB_MCP_CONNECTION_STRING": "mongodb://u:p@a.test:27018,b.test/x"},
         [("a.test", 27018)]),
        ({"API_URL": "https://api.test/v1"}, [("api.test", 443)]),
        ({"DB_DSN": "postgresql+psycopg://u:p@pg.test/db"}, [("pg.test", 5432)]),
        ({"MYSQL_HOST": "127.0.0.1", "X_URL": "http://localhost:8080"}, []),  # local
        ({"MYSQL_HOST": "", "PATH": "/bin", "X_URL": "not a url"}, []),
        ({"X_HOST": "a b", "Y_HOST": "/tmp/sock"}, []),  # not a host name
    ],
)  # fmt: skip
def test_endpoints_come_from_the_environment(
    env: dict[str, str], want: list[tuple[str, int | None]]
) -> None:
    assert R.endpoints(env) == want


def test_endpoints_are_capped_and_deduplicated() -> None:
    env = {f"S{i}_HOST": f"h{i}.example.test" for i in range(9)}
    env["A_URL"] = env["B_URL"] = "https://same.example.test"
    found = R.endpoints(env)
    assert (
        len(found) == R.MAX_ENDPOINTS and found.count(("same.example.test", 443)) == 1
    )


def test_unreachable_names_the_first_host_that_does_not_answer() -> None:
    env = {"A_HOST": "up.example.test", "B_HOST": "down.example.test", "B_PORT": "5432"}
    answers = {"up.example.test": "", "down.example.test": "TimeoutError: timed out"}
    why = R.unreachable(env, lambda h, _p: answers[h])
    assert why.startswith("host down.example.test:5432 was not reachable")
    assert why.endswith("(TimeoutError: timed out): network or VPN")
    assert R.unreachable({"A_HOST": "up.example.test"}, lambda h, p: "") == ""
    assert R.unreachable({}, lambda h, p: "never asked") == ""


def test_probe_reports_dns_and_connect_errors() -> None:
    assert "gaierror" in R.probe("nohost.invalid", None)
    with socket.socket() as s:  # a port nobody listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert "ConnectionRefusedError" in R.probe("127.0.0.1", port, timeout=1)
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        assert R.probe("127.0.0.1", srv.getsockname()[1], timeout=1) == ""
