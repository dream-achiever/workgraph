# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (read tables and option lists read better unwrapped)
"""Proofs that a command only reads, so the guard never stops a careful prod read.

A shell rule such as ``kube-mutate`` or ``http-mutate`` matches words: ``set`` in
``kubectl get -o custom-columns=SET:.spec.replicas``, ``--data`` in
``curl -G --data-urlencode``, ``start`` in ``aws logs start-query``. Each helper
here looks at the whole command and says ``True`` only when it can prove the
command reads. Anything it cannot read (an unknown flag, a file of SQL, an
interactive client, a statement with a write word) is not proven, and the
rule's decision stays as it was: the proofs only remove false positives.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from urllib.parse import urlsplit

# ---- kubectl / helm / oc ---------------------------------------------------------

_KUBE_READ = frozenset({
    "get", "describe", "logs", "top", "explain", "api-resources", "api-versions",
    "version", "cluster-info", "events", "wait",
})  # fmt: skip
_KUBE_CONFIG_READ = frozenset(
    {"view", "get-contexts", "current-context", "get-clusters", "get-users"}
)
_HELM_READ = frozenset({
    "list", "ls", "get", "status", "history", "show", "inspect", "search", "version",
    "env", "lint", "template",
})  # fmt: skip
_OC_READ = _KUBE_READ | {"whoami", "projects", "status"}
# Global flags that take a value as the next word. An unknown flag before the
# subcommand is not proven (its value could be the word read as the subcommand).
_KUBE_VALUE_FLAGS = frozenset({
    "-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s",
    "--server", "--as", "--as-group", "--as-uid", "--token", "--request-timeout",
    "--cache-dir", "--certificate-authority", "--client-certificate", "--client-key",
    "--tls-server-name", "-v", "--v", "--kube-context", "--kube-apiserver",
    "--kube-token", "--kube-as-user", "--kube-as-group", "--kube-ca-file",
    "--registry-config", "--repository-config", "--repository-cache",
})  # fmt: skip


def kube_read(words: list[str]) -> bool:
    """``kubectl|helm|oc [global flags] <read subcommand> ...``."""
    if not words:
        return False
    prog = words[0].rsplit("/", 1)[-1].lower()
    reads = {"kubectl": _KUBE_READ, "helm": _HELM_READ, "oc": _OC_READ}.get(prog)
    if reads is None:
        return False
    i = 1
    while i < len(words) and words[i].startswith("-"):
        flag = words[i].split("=", 1)[0]
        if flag not in _KUBE_VALUE_FLAGS and flag not in (
            "--insecure-skip-tls-verify",
        ):
            return False  # its value could be the word read as the subcommand
        i += 2 if "=" not in words[i] and flag in _KUBE_VALUE_FLAGS else 1
    rest = _positionals(words[i:], _KUBE_VALUE_FLAGS)
    if not rest:
        return False
    sub = rest[0].lower()
    if sub == "config" and prog in ("kubectl", "oc"):
        return len(rest) > 1 and rest[1].lower() in _KUBE_CONFIG_READ
    if sub == "auth":  # can-i and whoami ask the API server; reconcile writes
        return len(rest) > 1 and rest[1].lower() in ("can-i", "whoami")
    return sub in reads


def _positionals(words: list[str], value_flags: frozenset[str]) -> list[str]:
    out, i = [], 0
    while i < len(words):
        w = words[i]
        if w.startswith("-") and len(w) > 1:
            i += 2 if (w in value_flags and "=" not in w) else 1
            continue
        out.append(w)
        i += 1
    return out


# ---- aws ------------------------------------------------------------------------


def aws_read(service: str, op: str, words: list[str]) -> bool:
    """Operations that read although their name does not say so.

    ``s3 cp``/``s3 sync`` from ``s3://`` to a local path or stdout download.
    ``athena start-query-execution`` runs the SQL it is given: a read when
    that SQL only reads (a CTAS, INSERT or DROP would write)."""
    if service == "s3" and op in ("cp", "sync"):
        paths = [w for w in _positionals(words, _AWS_S3_VALUE_FLAGS) if w != "aws"]
        paths = paths[2:]  # drop "s3" and the operation
        return (
            len(paths) == 2
            and paths[0].lower().startswith("s3://")
            and not paths[1].lower().startswith("s3://")
        )
    if service == "athena" and op == "start-query-execution":
        sql = _opt_values(words, ("--query-string",))
        return len(sql) == 1 and sql_read_only(sql[0])
    return service == "athena" and op == "stop-query-execution"


_AWS_S3_VALUE_FLAGS = frozenset({
    "--profile", "--region", "--output", "--endpoint-url", "--query", "--color",
    "--ca-bundle", "--cli-read-timeout", "--cli-connect-timeout", "--include",
    "--exclude", "--sse", "--sse-c", "--sse-c-key", "--sse-kms-key-id", "--acl",
    "--storage-class", "--grants", "--website-redirect", "--content-type",
    "--cache-control", "--content-disposition", "--content-encoding",
    "--content-language", "--expires", "--metadata", "--metadata-directive",
    "--expected-size", "--request-payer", "--page-size", "--source-region",
    "--checksum-mode", "--checksum-algorithm",
})  # fmt: skip


def _opt_values(words: list[str], names: tuple[str, ...]) -> list[str]:
    """Values of an option given as ``--name value``, ``--name=value`` or, for a
    one-letter option, ``-xvalue``."""
    out, i = [], 0
    while i < len(words):
        w = words[i]
        for name in names:
            if w == name and i + 1 < len(words):
                out.append(words[i + 1])
                i += 1
                break
            if name.startswith("--") and w.startswith(name + "="):
                out.append(w[len(name) + 1 :])
                break
            if len(name) == 2 and w.startswith(name) and len(w) > 2 and w[2] != "-":
                out.append(w[2:])
                break
        i += 1
    return out


# ---- SQL --------------------------------------------------------------------------

_SQL_FIRST = frozenset(
    {"select", "show", "describe", "desc", "explain", "with", "values"}
)
# Any of these words anywhere (outside string literals) and the SQL is not
# proven to read: writes, DDL, locks, server-side files, session changes, and
# EXPLAIN ANALYZE, which runs the statement.
_SQL_WRITE_WORDS = re.compile(
    r"\b(insert|update|delete|replace|merge|upsert|drop|alter|create|truncate|grant|"
    r"revoke|rename|lock|unlock|call|exec|execute|prepare|deallocate|load|handler|set|"
    r"reset|do|copy|into|outfile|dumpfile|kill|shutdown|flush|purge|install|uninstall|"
    r"vacuum|analyze|optimize|repair|cluster|reindex|refresh|notify|listen|import|"
    r"attach|detach|use|begin|commit|rollback|savepoint|start|xa)\b",
    re.I,
)
# Every name before "(" must be a built-in function that only computes, or a
# keyword that opens a list or subquery. A user-defined function can write
# (or sleep, lock, reach outside the database): it is never proven.
_SQL_CALLS_OK = frozenset({
    # keywords followed by a list or a subquery
    "in", "exists", "from", "join", "on", "and", "or", "not", "where", "select",
    "over", "values", "using", "as", "when", "then", "else", "any", "all", "some",
    "having", "by", "with", "lateral", "filter", "within", "is", "between", "like",
    # aggregates and window functions
    "count", "sum", "min", "max", "avg", "group_concat", "string_agg", "array_agg",
    "json_agg", "jsonb_agg", "json_arrayagg", "json_objectagg", "bool_and", "bool_or",
    "stddev", "variance", "percentile_cont", "percentile_disc", "row_number", "rank",
    "dense_rank", "ntile", "lag", "lead", "first_value", "last_value", "nth_value",
    # scalar functions
    "coalesce", "ifnull", "nullif", "isnull", "if", "case", "cast", "convert",
    "greatest", "least", "concat", "concat_ws", "lower", "upper", "length",
    "char_length", "character_length", "octet_length", "substring", "substr", "left",
    "right", "trim", "ltrim", "rtrim", "lpad", "rpad", "instr", "locate", "position",
    "split_part", "regexp_like", "regexp_substr", "regexp_instr", "format", "md5",
    "sha1", "sha2", "hex", "unhex", "round", "floor", "ceil", "ceiling", "abs", "mod",
    "power", "sqrt", "date", "time", "year", "month", "day", "hour", "minute",
    "second", "week", "dayofweek", "dayofmonth", "date_format", "date_add",
    "date_sub", "datediff", "timestampdiff", "timestampadd", "date_trunc", "extract",
    "now", "current_date", "current_time", "current_timestamp", "utc_timestamp",
    "unix_timestamp", "from_unixtime", "str_to_date", "to_char", "to_date",
    "to_timestamp", "to_number", "age", "interval", "json_extract", "json_unquote",
    "json_length", "json_contains", "json_keys", "json_type", "json_valid",
    "json_object", "json_array", "json_value", "json_query", "jsonb_extract_path",
    "json_extract_path", "jsonb_array_length", "json_array_length",
    "jsonb_object_keys", "json_object_keys", "jsonb_typeof", "json_typeof",
    "array_length", "cardinality", "unnest", "generate_series", "char", "ascii",
    "reverse", "repeat", "field", "elt", "find_in_set", "uuid", "bin", "oct", "conv",
})  # fmt: skip
_SQL_CALL = re.compile(r"([A-Za-z_][\w.]*)\s*\(")
_SQL_LITERAL = re.compile(r"'[^'\\]*'|\"[^\"\\]*\"|`[^`\\]*`")
# Comments, escapes and dollar quoting are read differently by each engine
# (MySQL runs the text of ``/*! ... */``; PostgreSQL's ``$$...$$`` holds any
# text; ``$x`` is an unexpanded shell variable): never proven.
_SQL_UNREADABLE = ("/*", "*/", "--", "#", "\\", "$")


def sql_read_only(sql: str) -> bool:
    """Every statement starts with a read keyword, no write word appears and
    every call is an allow-listed built-in function.

    Fails closed on comments, backslashes, ``$``, a quoted name called as a
    function and unclosed quotes. A write word inside a plain string literal
    (``WHERE note = 'drop it'``) is data."""
    if any(mark in sql for mark in _SQL_UNREADABLE):
        return False
    if re.search(r"[\"`]\s*\(", sql):
        return False  # "my_func"(...) or `my_func`(...): a quoted name called
    text = _SQL_LITERAL.sub("''", sql)
    if any(q in _SQL_LITERAL.sub("", text) for q in "'\"`"):
        return False  # an unclosed quote: the statement is not what it looks like
    if _SQL_WRITE_WORDS.search(text):
        return False
    if any(m.group(1).lower() not in _SQL_CALLS_OK for m in _SQL_CALL.finditer(text)):
        return False
    stmts = [s.strip() for s in text.split(";") if s.strip()]
    return bool(stmts) and all(s.split()[0].lower() in _SQL_FIRST for s in stmts)


# psql meta-commands that only describe: \d family, \l, \x, \conninfo
_PSQL_META = re.compile(r"^\\(d[a-z]*\+?|l\+?|x|conninfo)(\s+[\w.\"*]+)?\s*$", re.I)


def _psql_read(sql: str) -> bool:
    sql = sql.strip()
    if sql.startswith("\\"):
        return bool(_PSQL_META.match(sql))
    return sql_read_only(sql)


# ---- redis ------------------------------------------------------------------------

_REDIS_READ = frozenset({
    "get", "mget", "getrange", "strlen", "exists", "type", "ttl", "pttl", "expiretime",
    "pexpiretime", "hget", "hmget", "hgetall", "hkeys", "hvals", "hlen", "hexists",
    "hstrlen", "hscan", "hrandfield", "llen", "lrange", "lindex", "lpos", "scard",
    "smembers", "sismember", "smismember", "srandmember", "sscan", "sinter", "sunion",
    "sdiff", "zcard", "zcount", "zrange", "zrangebyscore", "zrangebylex", "zrevrange",
    "zrevrangebyscore", "zrevrangebylex", "zrank", "zrevrank", "zscore", "zmscore",
    "zscan", "zlexcount", "zrandmember", "xrange", "xrevrange", "xlen", "xinfo",
    "xpending", "scan", "dbsize", "info", "ping", "echo", "time", "lastsave",
    "json.get", "json.mget", "json.type", "json.strlen", "json.arrlen", "json.objkeys",
    "json.objlen", "bitcount", "bitpos", "getbit", "pfcount", "geopos", "geodist",
    "geohash", "geosearch", "role", "dump", "randomkey", "touch",
})  # fmt: skip
_REDIS_READ_PAIRS = frozenset({
    ("memory", "usage"), ("memory", "stats"), ("memory", "doctor"), ("object", "encoding"),
    ("object", "freq"), ("object", "idletime"), ("object", "refcount"), ("client", "list"),
    ("client", "info"), ("client", "getname"), ("config", "get"), ("cluster", "info"),
    ("cluster", "nodes"), ("cluster", "slots"), ("cluster", "shards"),
    ("cluster", "keyslot"), ("cluster", "countkeysinslot"), ("slowlog", "get"),
    ("slowlog", "len"), ("latency", "latest"), ("latency", "history"), ("command", "count"),
    ("command", "info"), ("command", "docs"), ("pubsub", "channels"), ("pubsub", "numsub"),
})  # fmt: skip
_REDIS_VALUE_FLAGS = frozenset({
    "-h", "-p", "-s", "-a", "-u", "-n", "-r", "-i", "-d", "-D", "-t", "--user", "--pass",
    "--sni", "--cacert", "--cacertdir", "--cert", "--key", "--tls-ciphers",
    "--tls-ciphersuites", "--pattern", "--quoted-pattern", "--count",
    "--memkeys-samples", "--hotkeys-samples",
})  # fmt: skip
_REDIS_PLAIN_FLAGS = frozenset({
    "--tls", "--insecure", "--askpass", "--no-auth-warning", "--raw", "--no-raw",
    "--csv", "--json", "--quoted-json", "-c", "-e", "-x", "-3", "-2", "--resp2",
    "--resp3", "--verbose", "--show-pushes",
})  # fmt: skip
# Modes that only scan or measure. --pipe, --eval, --rdb, --replica... are not.
_REDIS_READ_MODES = frozenset({
    "--scan", "--bigkeys", "--memkeys", "--keystats", "--hotkeys", "--stat",
    "--latency", "--latency-history", "--latency-dist",
})  # fmt: skip


def _redis_read(words: list[str]) -> bool:
    i, mode, rest = 1, False, []
    while i < len(words):
        w = words[i]
        if w in _REDIS_READ_MODES:
            mode = True
        elif w in _REDIS_VALUE_FLAGS:
            i += 1
        elif w.startswith("-") and w not in _REDIS_PLAIN_FLAGS:
            return False  # an option the proof does not know
        elif not w.startswith("-"):
            rest = words[i:]
            break
        i += 1
    if not rest:
        return mode  # no command and no scan mode: an interactive session
    cmd = rest[0].lower()
    sub = rest[1].lower() if len(rest) > 1 else ""
    return cmd in _REDIS_READ or (cmd, sub) in _REDIS_READ_PAIRS


# ---- mongo shell ------------------------------------------------------------------

_MONGO_READ_CALLS = frozenset({
    "find", "findone", "aggregate", "count", "countdocuments", "estimateddocumentcount",
    "distinct", "getindexes", "getindexkeys", "getindexspecs", "stats", "datasize",
    "totalindexsize", "storagesize", "totalsize", "getcollection", "getcollectionnames",
    "getcollectioninfos", "getsiblingdb", "getname", "getmongo", "limit", "sort", "skip",
    "project", "projection", "batchsize", "hint", "maxtimems", "comment", "collation",
    "toarray", "foreach", "map", "itcount", "size", "explain", "pretty", "printjson",
    "printjsononeline", "print", "stringify", "parse", "isodate", "date", "objectid",
    "numberlong", "numberint", "numberdecimal", "uuid", "timestamp", "regexp", "hasnext",
    "next", "readpref", "readpreference", "status", "serverstatus", "currentop",
    "hello", "ismaster", "version", "hostinfo", "getreplicationinfo",
    "printreplicationinfo", "printsecondaryreplicationinfo", "getprofilinglevel",
    "getprofilingstatus", "tostring", "keys", "values", "entries", "log", "slice",
    "join", "filter", "includes", "round", "floor", "ceil", "min", "max", "abs",
    "tofixed", "toisostring", "gettime", "now", "tojson", "length", "getdb",
    "showrecordid", "returnkey", "allowdiskuse", "tolowercase", "touppercase",
    "startswith", "endswith", "split", "trim", "push",
})  # fmt: skip
_MONGO_CALL = re.compile(r"([A-Za-z_$][\w$]*)\s*\(")
# Aggregation stages that write, and server-side code that can.
_MONGO_WRITE = re.compile(r"\$(out|merge)\b|\bmapreduce\b", re.I)


# Syntax that can call a method the allow-list never sees: a computed member
# (``db.c["drop"]()``), optional chaining, template strings, escapes, comments.
_MONGO_UNREADABLE = ('["', "['", "?.", "`", "\\", "//", "/*", "eval")


def _mongo_js_read(js: str) -> bool:
    if _MONGO_WRITE.search(js) or any(m in js for m in _MONGO_UNREADABLE):
        return False
    calls = [m.group(1).lower() for m in _MONGO_CALL.finditer(js)]
    # every "(" opens an allowed named call: no ``](``, ``)(`` or ``(x)(``
    # call that has no name, and no grouping parentheses to hide one in
    return len(calls) == js.count("(") and all(c in _MONGO_READ_CALLS for c in calls)


def _mongo_read(words: list[str]) -> bool:
    scripts = _opt_values(words, ("--eval",))
    files = [w for w in words[1:] if w.lower().endswith((".js", ".mongodb"))]
    if not scripts or files or _opt_values(words, ("--file", "-f")):
        return False  # no inline script: an interactive shell or a file
    return all(_mongo_js_read(s) for s in scripts)


# ---- db clients -------------------------------------------------------------------

_REDIRECT_OUT = re.compile(r"^(\d*>>?|&>>?|>&|\d*>&)$")


def _only_output_redirects(text: str, words: list[str]) -> bool:
    """The command text is its words plus output redirections at most: no
    heredoc, here-string or ``< file`` feeds the client statements it cannot see."""
    try:
        toks = shlex.split(text, posix=True)
    except ValueError:
        return False
    if toks[: len(words)] != words:
        return False
    rest = toks[len(words) :]
    if len(rest) % 2:
        return False
    return all(_REDIRECT_OUT.match(op) for op in rest[0::2])


# Options of mysql/mariadb and psql the proof knows; any other (a file of
# statements, --init-command, --defaults-file, an output or log file, a pager,
# an abbreviation) and the client is not proven.
_MYSQL_OPTS = (
    frozenset("sNBtrvEnCHX"),
    {"h": "--host", "u": "--user", "P": "--port", "D": "--database",
     "e": "--execute", "S": "--socket", "p": "--password"},
    frozenset({
        "--batch", "--silent", "--skip-column-names", "--column-names", "--raw",
        "--table", "--vertical", "--compress", "--ssl", "--skip-ssl", "--no-auto-rehash",
        "--quick", "--unbuffered", "--html", "--xml", "--verbose",
    }),
    frozenset({
        "--host", "--user", "--port", "--database", "--execute", "--socket",
        "--ssl-mode", "--ssl-ca", "--ssl-cert", "--ssl-key", "--protocol",
        "--default-character-set", "--connect-timeout",
    }),
    frozenset({"--password"}),
)  # fmt: skip
_PSQL_OPTS = (
    frozenset("AtqXxaeEnwW"),
    {"h": "--host", "U": "--username", "p": "--port", "d": "--dbname",
     "c": "--command", "F": "--field-separator", "R": "--record-separator",
     "P": "--pset", "v": "--set"},
    frozenset({
        "--no-align", "--tuples-only", "--quiet", "--no-psqlrc", "--expanded",
        "--echo-all", "--echo-queries", "--no-password", "--password", "--csv",
        "--html",
    }),
    frozenset({
        "--host", "--username", "--port", "--dbname", "--command",
        "--field-separator", "--record-separator", "--pset", "--set", "--variable",
    }),
)  # fmt: skip


def db_read_only(words: list[str], text: str) -> bool:
    """A database client run once with statements that only read.

    ``mysql -e``, ``psql -c``, ``mongosh --eval``, ``redis-cli
    GET ...``: the statements are on the command line and each one reads. A
    client given a file, stdin or no statement (an interactive session) is not
    proven."""
    if not words or not _only_output_redirects(text, words):
        return False
    prog = words[0].rsplit("/", 1)[-1].lower()
    if prog in ("mysql", "mariadb"):
        parsed = _client_options(words, *_MYSQL_OPTS)
        if parsed is None or len(parsed[1]) > 1:  # [database]
            return False
        sql = [v for n, v in parsed[0] if n == "--execute"]
        return bool(sql) and all(sql_read_only(s) for s in sql)
    if prog == "psql":
        parsed = _client_options(words, *_PSQL_OPTS)
        if parsed is None or len(parsed[1]) > 2:  # [dbname [user]]
            return False
        sql = [v for n, v in parsed[0] if n == "--command"]
        return bool(sql) and all(_psql_read(s) for s in sql)
    if prog in ("mongosh", "mongo"):
        return _mongo_read(words)
    if prog == "redis-cli":
        return _redis_read(words)
    return False


# ---- curl -------------------------------------------------------------------------

# APIs that take a body over POST but only read: search engines, Prometheus,
# Loki and Grafana queries. A path must end with one of them.
_HTTP_READ_PATH = re.compile(
    r"(/_search(/template|/scroll)?|/_msearch(/template)?|/_count|/_field_caps|/_mget|"
    r"/_validate/query|/_explain/[^/]+|/_explain|/_analyze|/_render/template|"
    r"/_plugins/_ppl|/_opendistro/_ppl|"
    r"/api/v1/(query|query_range|query_exemplars|series|labels|label/[^/]+/values|format_query)|"
    r"/loki/api/v1/(query|query_range|series|labels|label/[^/]+/values|index/stats|patterns)|"
    r"/api/ds/query)/?$",
    re.I,
)
# curl options the proof knows. Anything else (an upload -T/-F, a config file
# -K, --next, an abbreviation) and the command is not proven.
_CURL_SHORT_FLAGS = frozenset("sSfiILkvqNGgO46#")
_CURL_SHORT_VALUE = {
    "X": "--request", "H": "--header", "d": "--data", "o": "--output",
    "w": "--write-out", "m": "--max-time", "u": "--user", "A": "--user-agent",
    "e": "--referer", "b": "--cookie", "r": "--range", "x": "--proxy", "E": "--cert",
}  # fmt: skip
_CURL_LONG_FLAGS = frozenset({
    "--silent", "--show-error", "--fail", "--fail-with-body", "--include", "--head",
    "--location", "--insecure", "--verbose", "--compressed", "--get", "--globoff",
    "--no-buffer", "--http1.1", "--http2", "--ipv4", "--ipv6", "--raw",
    "--no-progress-meter", "--remote-name", "--negotiate", "--create-dirs",
})  # fmt: skip
_CURL_LONG_VALUE = frozenset({
    "--request", "--header", "--data", "--data-raw", "--data-binary",
    "--data-urlencode", "--data-ascii", "--json", "--output", "--write-out",
    "--max-time", "--connect-timeout", "--user", "--user-agent", "--referer",
    "--cookie", "--cacert", "--cert", "--key", "--proxy", "--range", "--retry",
    "--retry-delay", "--retry-max-time", "--url", "--resolve", "--aws-sigv4",
    "--oauth2-bearer", "--max-filesize",
})  # fmt: skip


def _curl_options(words: list[str]) -> tuple[list[tuple[str, str]], list[str]] | None:
    return _client_options(
        words, _CURL_SHORT_FLAGS, _CURL_SHORT_VALUE, _CURL_LONG_FLAGS, _CURL_LONG_VALUE
    )


def _client_options(
    words: list[str],
    short_flags: frozenset[str],
    short_value: dict[str, str],
    long_flags: frozenset[str],
    long_value: frozenset[str],
    attached_only: frozenset[str] = frozenset(),
) -> tuple[list[tuple[str, str]], list[str]] | None:
    """``(options as (long name, value), other words)``, or None for an option
    the proof does not know. Short clusters (``-sXDELETE``) are expanded. A long
    option must be spelled out: clients take an unambiguous prefix (``--fil``
    for ``--file``), which an allow-list cannot see. ``attached_only`` options
    take a value only when it is attached (``-pSECRET``, ``--password=x``)."""
    opts: list[tuple[str, str]] = []
    rest: list[str] = []
    i = 1
    while i < len(words):
        w = words[i]
        if w.startswith("--"):
            name, eq, value = w.partition("=")
            if name in attached_only:
                opts.append((name, value))
            elif name in long_flags and not eq:
                opts.append((name, ""))
            elif name in long_value:
                if not eq:
                    if i + 1 >= len(words):
                        return None
                    i += 1
                    value = words[i]
                opts.append((name, value))
            else:
                return None
        elif w.startswith("-") and len(w) > 1:
            j = 1
            while j < len(w):
                c = w[j]
                if c in short_flags:
                    opts.append(("-" + c, ""))
                    j += 1
                elif c in short_value:
                    value = w[j + 1 :]
                    if not value and short_value[c] not in attached_only:
                        if i + 1 >= len(words):
                            return None
                        i += 1
                        value = words[i]
                    opts.append((short_value[c], value))
                    break
                else:
                    return None
        else:
            rest.append(w)
        i += 1
    return opts, rest


def http_read(text: str) -> bool:
    """A ``curl`` that reads: a GET (no method and no body, ``-G``/``--get`` or
    an explicit GET), or a POST whose every URL is a read-only query API
    (``/_search``, ``/api/v1/query``). Fails closed on an option it does not know."""
    try:
        words = shlex.split(text, posix=True)
    except ValueError:
        return False
    parsed = _curl_options(words) if words else None
    if parsed is None:
        return False
    opts, rest = parsed
    names = {n for n, _ in opts}
    methods = [v.upper() for n, v in opts if n == "--request"]
    if any(m not in ("GET", "HEAD", "POST") for m in methods):
        return False
    if methods and all(m in ("GET", "HEAD") for m in methods):
        return True
    data = any(n.startswith("--data") or n == "--json" for n in names)
    if not methods and (not data or names & {"-G", "--get"}):
        return True  # a GET: no body, or the body goes into the query string
    urls = rest + [v for n, v in opts if n == "--url"]
    return bool(urls) and all(
        re.match(r"(?i)https?://", u) and _HTTP_READ_PATH.search(urlsplit(u).path)
        for u in urls
    )


# ---- kafka ------------------------------------------------------------------------


def kafka_read(words: list[str]) -> bool:
    """``kcat -C``/``-L`` (consume, list metadata) and a console consumer that
    joins no named group (a named group commits offsets)."""
    progs = {w.rsplit("/", 1)[-1].lower() for w in words}
    if progs & {"kcat", "kafkacat"}:
        return "-P" not in words and bool({"-C", "-L", "-Q"} & set(words))
    if progs & {"kafka-console-consumer", "kafka-console-consumer.sh"}:
        return not _opt_values(words, ("--group",)) and not any(
            w.startswith("group.id=") for w in words
        )
    return False


# ---- one entry point for the shell rules ------------------------------------------

_READ_CHECKED = frozenset({"kube-mutate", "http-mutate", "cloud-mutate", "db-client"})
_SEP = re.compile(r"[;&|]")


def unproven_match(
    rule_id: str,
    pattern: re.Pattern[str],
    text: str,
    original: str,
    words: list[str],
    whole_text: bool,
    aws_is_read: Callable[[list[str]], bool] | None = None,
) -> re.Match[str] | None:
    """The first match of a shell rule that is not a proven read, else None.

    ``text`` is the command lowered with spaces collapsed (what the rules
    match), ``original`` the command's own text (``-G`` is not ``-g`` to
    curl). With ``whole_text`` the text may hold several commands, so each
    match is cut at the next ``;``, ``&`` or ``|`` and a read match moves the
    search on to the next one: ``kubectl get x; kubectl delete y`` still fires."""
    found = pattern.search(text)
    if found is None or rule_id not in _READ_CHECKED:
        return found
    if rule_id == "db-client":
        if whole_text:
            return found  # quotes are gone: the statements cannot be read
        return None if db_read_only(words, original) else found
    original = " ".join(original.split())
    if len(original) != len(text):
        return found  # lowering changed lengths: positions do not line up
    while found is not None:
        if whole_text:
            cut = _SEP.search(text, found.end())
            end = cut.start() if cut else len(text)
        else:
            end = len(text)
        if not proven_read(rule_id, original[found.start() : end], aws_is_read):
            return found
        found = pattern.search(text, found.start() + 1)
    return None


def _words(text: str) -> list[str] | None:
    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return None


def proven_read(
    rule_id: str, segment: str, aws_is_read: Callable[[list[str]], bool] | None = None
) -> bool:
    """True when ``segment`` (one command, from the program the rule matched
    to the next ``;``, ``&`` or ``|``) is proven to only read.

    ``aws_is_read`` judges an ``aws`` command's words; the caller passes the
    guard's operation table (guard_rules imports this module, not the reverse)."""
    words = _words(segment)
    if not words:
        return False
    if rule_id == "kube-mutate":
        return kube_read(words)
    if rule_id == "http-mutate":
        return http_read(segment)
    if rule_id == "cloud-mutate":
        if words[0].rsplit("/", 1)[-1].lower() != "aws":
            return False  # terraform, gcloud, az: unchanged
        return aws_is_read is not None and aws_is_read(words)
    return False
