# Component Diagram

Logical components and trust boundaries. Mermaid source is the normative diagram.

```mermaid
flowchart TB
  subgraph UserSpace["User space"]
    CLI["CLI<br/>workgraph"]
    Hooks["Git hook shims"]
    Tray["Status UI<br/>future"]
  end

  subgraph Daemon["workgraph Daemon"]
    IPC["IPC Server"]
    App["Application<br/>Command/Query Handlers"]
    Domain["Domain Model"]
    Bus["Event Bus"]
    Disc["Repository Discovery"]
    Watch["FS Watcher"]
    Sched["Scheduler"]
    Pool["Worker Pool"]
    Policy["Sync Policy / Coalescer"]
    PHost["Plugin Host"]
    HMgr["Hook Manager"]
    SMgr["Service Manager Port"]
  end

  subgraph Store["Orchestration Store"]
    SQ[(SQLite)]
  end

  subgraph Plugins["Plugin processes"]
    CG["codegraph plugin"]
    GF["graphify plugin"]
    FX["future plugin"]
  end

  subgraph ToolState["Tool-owned storage"]
    CGS[".codegraph/"]
    GFO["graphify-out/"]
  end

  subgraph OS["OS adapters"]
    LD["launchd"]
    SD["systemd --user"]
    WIN["Windows SCM"]
  end

  CLI --> IPC
  Tray -.-> IPC
  Hooks --> IPC
  IPC --> App
  App --> Domain
  App --> Bus
  App --> SQ
  Disc --> Bus
  Watch --> Bus
  Sched --> Bus
  Bus --> Policy
  Policy --> Pool
  Pool --> PHost
  PHost --> CG
  PHost --> GF
  PHost --> FX
  CG --> CGS
  GF --> GFO
  HMgr --> Hooks
  SMgr --> LD
  SMgr --> SD
  SMgr --> WIN
  Pool --> SQ
  Disc --> SQ
```

## Component responsibilities

| Component | Responsibility | Must not |
|-----------|----------------|----------|
| CLI | Parse args, talk to IPC, print results | Embed sync algorithms |
| IPC Server | Authenticate local peer, dispatch commands/queries | Business rules |
| Application | Orchestrate use cases, transactions | OS-specific calls |
| Domain | Invariants, eligibility, coalesce keys | I/O |
| Event Bus | Deliver domain/integration events in-process | Persist (outbox adapter does) |
| Discovery | Find/remove repos under roots | Invoke tools |
| FS Watcher | Emit debounced change signals | Decide sync mode |
| Scheduler | Time-based `SyncRequested` | Run tools inline |
| Policy / Coalescer | Map events → jobs; dedupe | Talk to plugins |
| Worker Pool | Execute jobs with limits/timeouts | Choose *whether* to sync |
| Plugin Host | Spawn, RPC, health, cancel | Interpret tool-specific semantics beyond contract |
| Hook Manager | Install/verify/remove shims | Run sync on hook path (delegate to daemon) |
| Service Manager | Install OS service definitions | Manage plugins |
| SQLite | Durability for orchestration | Store tool graphs |

## Trust boundaries

1. **CLI/hooks → daemon:** same user, filesystem permissions on socket/pipe.
2. **Daemon → plugins:** separate processes; treat stdout as untrusted length; enforce timeouts.
3. **Plugins → tool storage:** plugins may write only under the bound repo (contract + path checks).
