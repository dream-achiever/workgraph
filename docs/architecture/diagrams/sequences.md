# Sequence Diagrams

## S1. Service install and first start

```mermaid
sequenceDiagram
  actor U as User
  participant CLI as CLI
  participant SM as ServiceManager
  participant OS as OS (launchd/systemd/SCM)
  participant D as Daemon
  participant DB as SQLite

  U->>CLI: workgraph service install
  CLI->>SM: Install(user unit)
  SM->>OS: write unit + enable
  OS-->>SM: ok
  CLI->>SM: Start
  OS->>D: spawn
  D->>DB: migrate + open
  D-->>OS: ready
  CLI->>D: Health (IPC)
  D-->>CLI: ok
  CLI-->>U: service running
```

## S2. Repository discovery → plugin init

```mermaid
sequenceDiagram
  participant Disc as Discovery
  participant Bus as EventBus
  participant Pol as Policy
  participant Q as JobQueue
  participant W as Worker
  participant PH as PluginHost
  participant P as Plugin (e.g. codegraph)

  Disc->>Disc: scan roots
  Disc->>Bus: RepoDiscovered{path}
  Bus->>Pol: handle
  Pol->>Pol: bindings? coalesce key
  Pol->>Q: Enqueue InitRepo (per enabled plugin)
  W->>Q: claim job
  W->>PH: Start(plugin, repo)
  PH->>P: RPC InitRepo
  P-->>PH: ok / already initialized
  PH-->>W: result
  W->>Q: mark succeeded
  W->>Bus: JobSucceeded
```

## S3. Debounced file change → sync

```mermaid
sequenceDiagram
  participant FS as FS Watcher
  participant Bus as EventBus
  participant Pol as Policy
  participant Q as JobQueue
  participant W as Worker
  participant P as Graphify plugin

  FS->>FS: events for repo (100s of files)
  FS->>FS: debounce window (e.g. 2s)
  FS->>Bus: FilesChanged{repo, hint}
  Bus->>Pol: handle
  alt heavy job already queued/running
    Pol->>Q: coalesce / bump not_before
  else new work
    Pol->>Q: Enqueue SyncRepo(graphify)
  end
  W->>Q: claim
  W->>P: RPC SyncRepo
  P-->>W: ok
  W->>Bus: JobSucceeded
```

## S4. Git post-commit hook path

```mermaid
sequenceDiagram
  actor Dev as Developer
  participant Git as git commit
  participant Shim as hook shim
  participant D as Daemon IPC
  participant Pol as Policy
  participant Q as JobQueue

  Dev->>Git: commit
  Git->>Shim: post-commit
  Shim->>D: GitHookTriggered{repo, hook}
  D->>Pol: handle
  Pol->>Q: Enqueue sync jobs (policy)
  Note over Shim: Shim returns quickly; does not wait for sync
  Shim-->>Git: 0
  Git-->>Dev: commit done
```

**Design note:** Hooks are **non-blocking** by default so commits stay fast. Optional `wait=true` config exists for CI-like workflows but is off by default.

## S5. CLI status query (CQRS query path)

```mermaid
sequenceDiagram
  actor U as User
  participant CLI as CLI
  participant IPC as IPC
  participant QH as QueryHandler
  participant DB as SQLite

  U->>CLI: workgraph status
  CLI->>IPC: Query GetDaemonHealth
  IPC->>QH: handle
  QH->>DB: read jobs, repos, plugins
  DB-->>QH: rows
  QH-->>CLI: DTO
  CLI-->>U: render
```

## S6. Plugin crash isolation

```mermaid
sequenceDiagram
  participant W as Worker
  participant PH as PluginHost
  participant P as Plugin process
  participant Bus as EventBus
  participant Q as JobQueue

  W->>PH: SyncRepo
  PH->>P: RPC
  P--xPH: exit non-zero / timeout
  PH->>PH: kill process group
  PH-->>W: error(PluginCrash)
  W->>Q: mark failed + retry policy
  W->>Bus: PluginCrashed
  Note over PH: Daemon remains healthy
```

## S7. Graceful shutdown

```mermaid
sequenceDiagram
  participant OS as Service Manager
  participant D as Daemon
  participant Pool as WorkerPool
  participant PH as PluginHost

  OS->>D: SIGTERM
  D->>D: stop accepting IPC commands (queries ok briefly)
  D->>Pool: Drain(timeout)
  Pool->>PH: Cancel in-flight
  PH-->>Pool: cancelled / finished
  D->>D: flush outbox, close DB
  D-->>OS: exit 0
```
