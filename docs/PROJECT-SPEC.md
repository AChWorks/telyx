# Telyx — Project specification

Status: accepted product direction; current implementation and qualification are tracked in the open work items.

## Purpose

Telyx is an independently installable Telegram development, testing and automation toolkit for human operators, software and AI agents. It uses actual Telegram clients/protocol libraries on the explicitly selected Main Network or official Test Network for genuine bot interaction, rather than implementing another Telegram network simulator. AChBot is a potential future consumer, not a development or acceptance dependency. Qualify Telyx using its own dedicated minimal test bot; it must not depend on another bot project's language, database or business rules.

## Required operating paths

- Human: Linux server installation, guided terminal account authentication and session management, interactive chat with bots, noninteractive commands and useful diagnostics.
- Software: a documented API and machine-readable CLI output for interaction, scenario execution and results. REST is the proposed initial API style.
- Direct AI: Telyx exposes its own MCP server and a supported connection path for ChatGPT, independently of AI Server Agent or MCP Gateway. Qualify the actual ChatGPT client/transport/authentication combination, not just an MCP handshake.
- Agent-mediated AI: an existing AI Server Agent installation is sufficient as the AI connection. If Telyx is absent, the Agent can discover its absence and install/configure it through authorized existing execution/lifecycle tools; if present, reuse it. Operate Telyx through its CLI/local API, without requiring a second ChatGPT MCP connection, separate Telegram session or an Agent upgrade. Guided account authentication remains a legitimate operator interaction; no copying login codes or session secrets into AI chat. Use current Agent terminal, jobs and protected service access where appropriate. If actual testing establishes a gap, propose the smallest optional generic adapter/tool(s) or integration in the Agent's own repository; do not make an Agent change a prerequisite speculatively. Telyx owns Telegram behavior and its own lifecycle. Agent owns generic execution/authority. Gateway is an optional routing mechanism, not a dependency.

## Core behavior

Use one authoritative core for accounts, sessions, projects, bot targets, operations and events. Human/CLI, API and MCP should share that core; clients must not contend for the same session database or silently duplicate external actions. Support multiple explicitly configured accounts and bot targets, including concurrent customer/admin scenarios, isolated project context and exact account/chat/message/button identity. Support the operator-authorized lifecycle of dedicated bots (provisioning, configuration, token management and deletion); evaluate supported BotFather and Managed Bots flows rather than assume their automation is already qualified. One-time human account enrollment must not require the operator to create every subsequent bot manually. Present actual message/edit/delete events, keyboards, callback interaction, text and media, waiting/assertions, history and meaningful diagnostic outcomes. Provide reusable deterministic scenario definitions, structured results and CI-friendly execution; integrate product-owned backend assertions by explicit documented hooks rather than embedding any consumer's business logic. Optional offline simulator integration (e.g. tgfake) and real-client visual/Mini App acceptance can complement genuine network tests where justified; do not build a new general-purpose Telegram simulator or promise production-equivalent behavior of Test Network.

## Reliability and trust

Use Telegram's supported authentication and an authorized dedicated test identity. Make network/identity selection explicit and prevent accidental cross-network/target confusion; never silently fall back to production. Protect session credentials and tokens at rest and in transit and omit them from general-purpose logs, API/MCP results, scenario files and repositories. Respect provider-directed limits and distinguish actual bot failure, test assertion, unavailable connection/session, timeout, uncertain remote effect and tool/infrastructure failure. Preserve correlation, actual outcomes and enough evidence for recovery; avoid blind duplicate sends when outcomes are uncertain. No arbitrary usage restrictions beyond accepted requirements; material new controls and user-visible UI/UX decisions require Owner approval. No implicit real-customer, financial or production effects. Dedicated Main Network test accounts and bots are authorized for qualification; Test Network support remains a product goal, not a prerequisite to initial development. Keep identities and state separate by network.

## Architecture and delivery

Initial direction is a small, independently distributed Linux toolkit with a shared core and thin CLI, API and MCP adapters. A central session owner/daemon is a candidate to validate, not a fixed public contract. Evaluate established Telegram client libraries (Telethon and official TDLib) and existing telegram-mcp, telegram-mcp-cli, tgtest and relevant multi-account/browser tools before selecting the stack or reusing code. Prefer supported native/library functions; retain the smallest custom integration necessary. No Foundation dependency identified as necessary; re-evaluate fit on evidence. No mandatory web dashboard, separate microservices, external database, or new Foundation in the initial scope.

First establish actual authenticated interaction using an independently authorized dedicated account and bot on the Main Network (Owner decision, 2026-12-01); qualify Test Network independently when its provisioning is feasible. Do not count evidence from one network as evidence from the other. Demonstrate a real message, response, button action and session recovery. Only then settle the implementation stack and iterate through install/CLI, direct MCP and Agent-mediated access, reusable scenarios, concurrent multi-account behavior, error/recovery tests and clean-install/update evidence. See open Issues for current work and gates. Require independent review and applicable Owner authorization for integration/release/deployment. The repository is public by Owner decision (2026-12-01). License, release and distribution arrangements remain undecided; public source visibility does not constitute a software release.

## Related sources

- [Telegram testing guide](https://core.telegram.org/bots/features#testing-your-bot)
- [Telegram test accounts](https://core.telegram.org/api/auth#test-accounts)
- [TDLib](https://core.telegram.org/tdlib/)
- [AI Server Agent](https://github.com/ach1992/ai-server-agent)
- [Koinon intake](https://github.com/AChWorks/koinon/blob/main/docs/workflows/new-project-intake.md) and [external effect safety](https://github.com/AChWorks/koinon/blob/main/docs/contracts/external-effect-safety.md)
