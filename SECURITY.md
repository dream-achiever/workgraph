# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.1.x   | Yes (scaffold / pre-daemon) |
| < 0.1   | No |

Until Milestone 2 ships a network-facing daemon socket, the practical attack surface is limited to local source and CI supply chain. Still report anything that could affect future releases.

## Reporting a vulnerability

**Do not open a public GitHub issue for security reports.**

Please report vulnerabilities privately via one of:

1. GitHub **Security Advisories** (preferred): Repository → Security → Advisories → New draft advisory
2. Email the maintainers listed in [CODEOWNERS](./.github/CODEOWNERS) if advisory filing is unavailable

Include:

- Description and impact
- Affected versions / commit if known
- Reproduction steps or proof of concept
- Any suggested fix

We aim to acknowledge reports within **7 days** and to provide a remediation plan or status update within **30 days**. Timelines may change for complex issues; we will keep reporters informed.

## Safe harbor

We will not pursue legal action against good-faith security research that:

- Avoids privacy violations, data destruction, and service disruption
- Reports findings promptly through the channels above
- Gives us reasonable time to remediate before public disclosure

## Supply chain

Dependencies are updated via Dependabot. Review PRs carefully; prefer pinned actions with SHA digests where practical in CI.
