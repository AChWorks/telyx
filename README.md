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
[account and bot lifecycle](docs/LIFECYCLE.md). The comprehensive development
candidate extends native peer discovery and stable association, ordinary
channel/group membership workflows, private invitation inspection and join,
account profile, native account/channel appearance and profile tabs, ordered profile music, ordered privacy rules, global privacy/preferences, native notification defaults, editable/collectible usernames, Close Friends, native session/Web Login/passkey inventory and exact authorization management, two-step verification and consent/content-policy metadata, native contact admission and presence, private-dialog protection/TTL and translation preferences, known-user contacts and main/Stories blocklists, native group/channel/forum
creation and one-way conversion, extended chat settings, reaction policies,
discussion links, native Community configuration, administration, moderation and link-request management, direct-message channel/monoforum
configuration and scoped user-thread reads, topic lifecycle, scoped media/album
and account-specific topic interactions, custom and shared dialog folders with
invite administration, selected import/update/leave and cross-account reference
joins, archive/read/notification/draft management, native Saved Messages source buckets and tags, participant/administrator
rights, join-request decisions, private invite administration/importer history/revoked-link cleanup and automatic
cross-account invite-reference joins, native Forward/Copy, normalized account and peer updates, explicit SDK catch-up and durable scoped observations,
exact topic and user-thread attachment and callback context, native search/polls/scheduled text, files and contact/location messages,
free text/file/contact/location suggested posts and native price observations, Business connection, owned chat links and peer-state management, native Premium/Stars inspection, media autosave and scoped unread-alert actions,
text/file/contact/location Quick Replies, native Managed Bot provisioning and recovery, explicit Bot API actor text/contact/location/media operations, durable update capture, long polling, explicit queue acknowledgement and private authenticated webhook ingress, Business connection sends/edits, configurable AI access and
verified resource references, conditional phases, parallel groups, parameterized matrices, explicit compensation/teardown and cooperative cancellation in scenarios. Native Bot API actor forwarding/copying, poll/quiz, caption/keyboard editing, message actions, typed inline results and edits, guest answers and correlated inline edits, native venue/dice/live-location workflows, structured rich messages with embedded media, temporary drafts, recipient-scoped ephemeral messages, live photos, HTML/inline widgets, bot forum topic lifecycle, Business message operations and manager-side credential replacement extend the same Core. See the
[terminal guide](docs/TERMINAL.md#use-the-menu) and
[runtime guide](docs/RUNTIME.md#configured-authority-development-candidate)
for implemented contracts and [Issue #22](https://github.com/AChWorks/telyx/issues/22)
for the remaining comprehensive development and qualification.
The local installation owner can create, verify and recover private offline
state snapshots using the [backup and restore commands](docs/RUNTIME.md#private-state-backup-and-restore).
Python 3.11+ with venv/ensurepip
is required; see [installer prerequisites and recovery](docs/TERMINAL.md#install-or-update)
for details. A complete local source checkout can still run `bash install.sh`.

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
