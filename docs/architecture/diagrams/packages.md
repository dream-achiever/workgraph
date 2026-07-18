# Package Diagram

Go packages for the single module. Packages are **capability-oriented**.

```mermaid
flowchart LR
  subgraph cmd
    main["cmd/workgraph"]
  end

  subgraph internal_app["internal/app"]
    cmds["commands"]
    queries["queries"]
  end

  subgraph internal_domain["internal/domain"]
    entities["repo, job, plugin, hook, event"]
  end

  subgraph internal_ports["internal/ports"]
    ifaces["repositories, bus, fs, git, plugin, service, clock"]
  end

  subgraph internal_cap["internal capabilities"]
    discovery["discovery"]
    jobs["jobs"]
    hooks["hooks"]
    watch["watch"]
    schedule["schedule"]
    plugin["plugin"]
    service["service"]
    policy["policy"]
  end

  subgraph internal_adapt["internal/adapters"]
    sqlite["sqlite"]
    busimpl["eventbus"]
    fsimpl["fs"]
    gitimpl["git"]
    osnotify["fsnotify"]
    launchd["launchd"]
    systemd["systemd"]
    winsvc["winservice"]
    ipcsrv["ipc"]
    prochost["pluginhost"]
  end

  subgraph pkg["pkg — stable public Go API if any"]
    pluginapi["pluginapi"]
    protocol["protocol"]
  end

  subgraph plugins_dir["plugins/"]
    cgwrap["codegraph"]
    gfwrap["graphify"]
  end

  main --> cmds
  main --> queries
  main --> ipcsrv
  main --> sqlite
  cmds --> entities
  queries --> entities
  cmds --> ifaces
  queries --> ifaces
  discovery --> ifaces
  jobs --> ifaces
  policy --> entities
  sqlite --> ifaces
  busimpl --> ifaces
  prochost --> pluginapi
  cgwrap --> pluginapi
  gfwrap --> pluginapi
```

## Package rules

1. `internal/domain` imports nothing from `internal/adapters` or `internal/app`.
2. `internal/app` depends on `domain` + `ports` only.
3. Capability packages (`discovery`, `jobs`, …) contain application-adjacent orchestration that is still free of OS detail; OS detail lives in adapters.
4. Only `pkg/pluginapi` (and wire protocol types) are importable by external plugin repos.
5. `cmd/workgraph` is the sole composition root (wire DI manually; no required wire.sh for M1).

## Mapping to hexagonal rings

| Ring | Packages |
|------|----------|
| Domain | `internal/domain` |
| Application | `internal/app/*`, `internal/{discovery,jobs,hooks,watch,schedule,policy}` |
| Ports | `internal/ports` |
| Adapters | `internal/adapters/**` |
| Composition | `cmd/workgraph` |
| Published contract | `pkg/pluginapi` |
