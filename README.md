# Telyx

Telegram management, testing and automation toolkit for humans, software and AI agents.

Telyx provides genuine Telegram bot interaction and repeatable testing through a Linux terminal, API and standalone MCP server, including use through an existing AI Server Agent connection without a second MCP connection. Its accepted product direction expands management of authorized accounts, peers, chats, bots and Telegram integrations on the same Core; see the [project specification](docs/PROJECT-SPEC.md) and [capability expansion](https://github.com/AChWorks/telyx/issues/22) for scope and remaining implementation/qualification. An accepted or SDK-discovered capability is not necessarily implemented or live-qualified.

Published versions are distributed through [GitHub Releases](https://github.com/AChWorks/telyx/releases).
The `main` branch may include unreleased changes.

## Install or update on Linux

With Bash, Git and curl installed, run the same command for installation or update:

```bash
BOOTSTRAP=$(curl -fsSL https://github.com/AChWorks/telyx/releases/latest/download/telyx-install.sh) && bash -c "$BOOTSTRAP" telyx
```

The release installer is pinned to its published source commit and verifies
the fetched Git commit before installing. For a specific release, use its
`telyx-install.sh` asset instead of the latest-release URL. Review the selected
source before executing it. Stop externally managed Core/adapters using the
selected environment before updating; the installer pauses and restores its
own configured tunnel services. Append `--no-menu` for headless use, or
`--state PATH` / `--venv PATH` for an existing private setup.

Install or update as the intended installation owner. Type `telyx` to open
the full-screen menu; explicit commands such as `telyx status` still work.
The private environment and state selection are retained on subsequent
updates. For use from both a root terminal and that owner, complete the
[one-time shared launcher registration](docs/TERMINAL.md#shared-command-from-root-and-the-installation-owner).
Root then runs the same private installation as its actual owner, not as root.
Existing intentionally root-owned installations have an explicit
[legacy upgrade path](docs/TERMINAL.md#existing-root-owned-installations).
Interactive installation can
optionally configure a persistent OpenAI Secure MCP Tunnel; manage it from
**MCP Tunnel Management** without keeping a terminal open. Local/Agent use
does not require this integration. See the [tunnel setup guide](docs/TERMINAL.md#optional-persistent-mcp-tunnel).
For account setup, the [guided terminal menu](docs/TERMINAL.md#use-the-menu)
supports Main/Test phone-code and QR sign-in and adoption, manages API applications and
private credentials, and provides guided target, interaction, scenario and
evidence workflows. AI-assisted dedicated bot provisioning uses the unified account authority
(Full Management includes provisioning) and the same Core as the terminal. See
[account and bot lifecycle](docs/LIFECYCLE.md). The candidate also supports broader account, peer, chat, Business and native
interaction workflows. See the [runtime guide](docs/RUNTIME.md) for actual
contracts and [current development scope](https://github.com/AChWorks/telyx/issues/22)
for implementation and qualification boundaries.
The local installation owner can create, verify and recover private offline
state snapshots using the [backup and restore commands](docs/RUNTIME.md#private-state-backup-and-restore).
Python 3.11+ with venv/ensurepip
is required; see [installer prerequisites and recovery](docs/TERMINAL.md#install-or-update)
for details. A complete local source checkout can still run `bash install.sh`.

## Your first test

1. Open `telyx`. In **Accounts & sessions > Add account**, select Main or
   Test Network and privately sign in to or adopt your dedicated test account.
   Follow the [account setup guide](docs/TERMINAL.md#use-the-menu).
2. Start or reuse the **Core service**. In **Targets & bot lifecycle**, register
   your test bot or prepare and create a dedicated bot with the authorized
   account; see [bot lifecycle](docs/LIFECYCLE.md).
3. Select the active target and open **Interactive chat**. Send a test message,
   inspect the response and use the available keyboard actions. The same
   selected account/network/peer works for later tests.
4. Open **Scenarios > Quick bot test** to send a test message and verify
   its expected response or button; optionally save the definition. Build
   more advanced scenarios using common actions, task-word search or the
   full action list, or import a JSON plan. Inspect the actual result and
   retained evidence; see [scenario execution](docs/SCENARIOS.md)
   and [interactive test and diagnostics](docs/RUNTIME.md#interactive-test-and-diagnostics).
5. For automation, use the CLI/private API, connect the standalone MCP server,
   or use the existing AI Server Agent without another Telegram session.
   See [MCP paths](docs/RUNTIME.md#mcp-paths). Discover only the relevant
   contract when needed, e.g. `printf '%s\n' '{"query":"create bot"}' | telyx call capabilities`.

## Documentation

- [Project specification](docs/PROJECT-SPEC.md) — scope, integration paths and delivery criteria.
- [Terminal & installer](docs/TERMINAL.md) — install/update, full-screen menu, guided session setup and recovery.
- [Runtime guide](docs/RUNTIME.md) — CLI/API/MCP, private state and validation.
- [Account and bot lifecycle](docs/LIFECYCLE.md) — private registry, dedicated bot management and recovery.
- [Scenario execution](docs/SCENARIOS.md) — reusable definitions, results and recovery.
- [Qualification](qualification/README.md) — independent bot-side evidence, project-owned workload and Mini App fixtures.
- [Issues](https://github.com/AChWorks/telyx/issues) — current work and evidence.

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
