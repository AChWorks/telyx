# Telyx

Telegram development, testing and automation toolkit for humans, software and AI agents.

Telyx aims to make genuine Telegram bot interaction and repeatable testing available through a Linux terminal, API and standalone MCP server, including use through an existing AI Server Agent connection without a second MCP connection.

**Status:** first-version development candidate; no published release.

## Install or update on Linux

With Bash, Git and curl installed, fetch the current **development** commit
of the official repository and run its installer (not a published stable
release). The same command installs or updates the private environment:

```bash
REV=$(git ls-remote --exit-code https://github.com/AChWorks/telyx.git refs/heads/main) && REV=${REV%%[[:space:]]*} && bootstrap=$(curl -fsSL "https://raw.githubusercontent.com/AChWorks/telyx/$REV/bootstrap.sh") && bash -c "$bootstrap" telyx-bootstrap --revision "$REV"
```

For reproducible installation, set `REV` to the exact reviewed commit instead
of resolving main. The command downloads the bootstrap script from that same revision; the
bootstrap verifies the complete fetched Git commit before delegating to the
existing installer. Review the selected source before executing it. Stop the selected
environment's externally managed Core/adapters before updating. The installer
pauses and restores its own configured tunnel services. Append `--no-menu` for
headless use, or `--state PATH` / `--venv PATH` for an existing private setup.

The default installed launcher is
`${XDG_DATA_HOME:-$HOME/.local/share}/telyx/venv/bin/telyx`.
Run it with `interactive` to reopen the menu. Interactive installation can
optionally configure a persistent OpenAI Secure MCP Tunnel; manage it from
**MCP Tunnel Management** without keeping a terminal open. Local/Agent use
does not require this integration. See the [tunnel setup guide](docs/TERMINAL.md#optional-persistent-mcp-tunnel).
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
