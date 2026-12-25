# Guard rule pack

The guard (ADR-0045) keeps production MCP servers read-only. It works the same
way for everyone, with one exception: your own *server suites*. Those live in a
rule pack in your config, `~/.agents/guard-pack.json`, not in the workgraph
repo.

## What a suite is

A suite is a family of MCP servers that:

- share a name prefix, followed by a data store and an environment, for
  example `acme-mongo-prod`, `acme-mongo-qa`, `acme-grafana-eu`;
- are started by one launcher that proxies them read-only.

On a suite server, only the store's exact read tools pass when the server is
prod (its name or its registry block says so) or when the store always shows
prod data (Grafana, by default). Every other tool is refused, whatever verb its
name starts with. A tool such as `aggregate` or `mysql_query` passes here only
because the suite's proxy checks the query itself.

Every other MCP server gets the general rule: on a prod server, the tool name
must start with a read verb (`get`, `list`, `search`, `find`, ...).

## Format

```json
{
  "version": 1,
  "suites": [
    {
      "prefix": "acme-",
      "always_prod": ["grafana"],
      "read_tools": {"mongo": ["find", "count"], "redis": ["get"]}
    }
  ]
}
```

| Key | Required | Meaning |
|---|---|---|
| `version` | yes | Always `1`. |
| `suites` | no | A list of suites. Empty or missing means no suite. |
| `suites[].prefix` | yes | The lower-case start of the server names, including the separator (`acme-`). The word after it is the store. |
| `suites[].always_prod` | no | Stores treated as prod whatever the server name says. Default `["grafana"]`. |
| `suites[].read_tools` | no | The read tools of each store, by store word. When given, only these stores count. When missing, workgraph's list of read tools for common MCP servers is used (mongo, redis, kafka, mysql, opensearch, cloudwatch, aws, airflow, grafana, zenduty, dynatrace, eks). |

Keys starting with `_` are comments. A full example with placeholder names is
in [`examples/guard-pack.example.json`](examples/guard-pack.example.json).

## How the file is read

- The guard reads the file on every tool call, so a change applies at once.
- **No file:** no suite, as on a fresh install.
- **A broken file** (cannot be read, is not JSON, or breaks the format above):
  the guard *fails closed*. On any server named `<prefix>-<known store>-...`
  that is prod or always-prod, a tool outside the store's read list is refused,
  and on every prod server a tool that does not start with a read verb is also
  refused. The refusal names the file and the problem. Fix the file to get the
  normal behaviour back.
- Agents may not edit the file, the same as `~/.agents/guard.json`. Change it
  yourself.

## Written for you once

`workgraph agents sync` writes the file when it is missing and your MCP registry
(`~/.mcp/servers.json`) shows a suite: at least two servers named
`<prefix><alias>` whose launcher's first argument is `<alias>`, where `<alias>`
starts with a known store (`acme-mongo-prod` runs `<launcher> mongo-prod`). The
file it writes lists the read tools in full, so a later workgraph release never
changes your suite's rules without you seeing it. Sync never overwrites an
existing file. If your registry shows no suite, nothing is written.

The prod-refusal feedback source (`agents feedback`) also uses the first
suite's prefix to name the server that a proxy's `~/.mcp/prod-audit.log`
records.
