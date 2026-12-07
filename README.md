# Telyx

**Telegram management, testing and automation for humans, software and AI agents.**

Manage authorized Main and Test Network accounts, bots, groups and channels; interact with native messages and settings; run repeatable tests with durable results and backend assertions. One shared Core owns the Telegram sessions, identities, grants, operations and evidence across all interfaces.

| Interface | Use |
| --- | --- |
| Terminal | Guided account/session setup, AI access, peer and bot management, interactive chat, scenarios and recovery |
| CLI / private REST | Typed machine-readable operations, reusable local automation and Agent workflows |
| Standalone MCP | Direct AI access through an authorized connection, including the optional persistent Secure MCP Tunnel |

Telyx works with an existing AI Server Agent without requiring a second MCP connection or Telegram session. Native provider permissions, account entitlements and network/client support still apply. See the [project specification](docs/PROJECT-SPEC.md) for scope and [GitHub Releases](https://github.com/AChWorks/telyx/releases) for the delivered features and qualification boundaries.

## Install or update on Linux

With Bash and curl installed, run as the intended installation owner (the interactive bootstrap can offer missing Git on APT systems):

```bash
BOOTSTRAP=$(curl -fsSL https://github.com/AChWorks/telyx/releases/latest/download/telyx-install.sh) && bash -c "$BOOTSTRAP" telyx
```

The release asset is pinned to its published source commit and verifies the fetched commit before installation. Review the selected source before executing it; use the asset from a particular [release](https://github.com/AChWorks/telyx/releases) for a pinned version. The same command updates the selected installation. Python 3.11+ with venv/ensurepip is required; the [installer guide](docs/TERMINAL.md#install-or-update) covers prerequisites, headless use (`--no-menu`), custom paths (`--state` / `--venv`), source installation (`bash install.sh`) and interrupted updates. Stop externally managed Core/adapters before updating; the installer pauses and restores its own configured tunnel services.

Open `telyx` for the full-screen menu, or `telyx status` for a readable terminal status (`--json` for explicit machine-readable output). To reach the same installation from a root terminal, follow the [one-time shared launcher registration](docs/TERMINAL.md#shared-command-from-root-and-the-installation-owner). Root then runs the command as the selected owner, not as a second privileged runtime. Existing root-owned installations have their own [supported upgrade path](docs/TERMINAL.md#existing-root-owned-installations).

Published versions are distributed through GitHub Releases; `main` may contain unreleased changes.

## Get started

1. Open `telyx`, then **Accounts & sessions > Add account**. Choose Main or Test Network and privately sign in to or adopt an existing authorized account. See [enrollment](docs/TERMINAL.md#account-enrollment).
2. Start or reuse the **Core service**. Use **Accounts & sessions > Edit account / AI access > Configure AI access** to select the appropriate delegated access for that account. See [authority and scope](docs/RUNTIME.md#configured-authority).
3. Use **Targets & bot lifecycle** to register or provision an authorized dedicated bot, or **Peers & membership** to select a verified peer. See [lifecycle](docs/LIFECYCLE.md) and [native management](docs/MANAGEMENT.md).
4. For a first bot test, open **Interactive chat**, send a test message and inspect the response and buttons. Then use **Scenarios > Quick bot test** to verify an expected reply or button and retain the result. See [scenarios](docs/SCENARIOS.md).
5. For a direct AI connection, configure **MCP Tunnel Management** if needed. Local CLI and Agent use do not require the tunnel. See [tunnel setup](docs/TERMINAL.md#optional-persistent-mcp-tunnel).

Use dedicated accounts/bots and synthetic data for qualification; do not test consequential operations on unrelated live resources.

## Software and AI

Discover the relevant typed contract from the installed runtime without a Telegram call:

```sh
printf '%s\n' '{"query":"read selected account profile"}' | telyx call capabilities
printf '%s\n' '{"method":"account_profile","include_schema":true}' | telyx call capabilities
```

Use the [runtime guide](docs/RUNTIME.md) for the delegated Unix-socket REST API, CLI, MCP and efficient Agent access. Discovery is not authorization or proof that the provider supports an effect.

## Documentation

| Guide | Contents |
| --- | --- |
| [Terminal and installer](docs/TERMINAL.md) | Install/update, root/owner launcher, tunnel, operator menus |
| [Runtime and integrations](docs/RUNTIME.md) | Shared Core, configured authority, CLI/REST/MCP and exact discovery |
| [Development and validation](docs/RUNTIME.md#validation) | Source ownership, test fixtures, local checks and CI impact selection |
| [Native management](docs/MANAGEMENT.md) | Account settings, peers, memberships, chats and groups |
| [Account and bot lifecycle](docs/LIFECYCLE.md) | Private registry, session ownership, dedicated bots and recovery |
| [Interactions](docs/INTERACTIONS.md) | Native content, messages, media, bot actors, Business and observation |
| [Scenarios](docs/SCENARIOS.md) | Reusable tests, backend assertions, run results and recovery |
| [State and recovery](docs/STATE.md) | Uncertain operations, retention, portable settings and private backup/restore |
| [Selected method reference](docs/METHODS.md) | Usage notes; installed capabilities remain the exact schema source |
| [Qualification](qualification/README.md) | Dedicated fixture, provider evidence, offline/fault and Mini App tests |
| [Project specification](docs/PROJECT-SPEC.md) | Durable product direction, architecture and boundaries |

Current work: [open Issues](https://github.com/AChWorks/telyx/issues?q=is%3Aissue+is%3Aopen). Historical delivery evidence: [releases](https://github.com/AChWorks/telyx/releases) and associated PRs. [Development roadmap](https://github.com/AChWorks/telyx/issues/29) prioritizes practical workflows, reliability, AI efficiency and phased native capability coverage; the [v0.2.0 historical inventory](https://github.com/AChWorks/telyx/issues/22) records earlier scope and qualification boundaries.

## License and origin

Telyx-owned code is licensed under [GNU AGPL v3 only](LICENSE), with
[Section 7 attribution terms](NOTICE). Preserve the copyright and original
project reference when redistributing covered material:
https://github.com/AChWorks/telyx. Modified versions must identify their
changes and comply with the AGPL, including corresponding-source obligations.
Forks and independent distribution remain permitted. Dependencies retain
their respective licenses. Package metadata and distribution notices carry
the upstream reference; a release must identify the actual corresponding
source revision.
