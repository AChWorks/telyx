# Telyx — Project specification

Status: accepted product direction; current implementation and qualification are tracked in the open work items.

## Purpose

Telyx is an independently installable Telegram management, testing and automation toolkit for human operators, software and AI agents. It uses actual Telegram clients/protocol libraries on the explicitly selected Main Network or official Test Network for genuine account, bot and chat workflows, rather than implementing another Telegram network simulator. Consumer projects such as AChBot are not development or acceptance dependencies. Qualify Telyx using its own dedicated minimal test bot; it must not depend on another bot project's language, database or business rules.

## Required operating paths

- Human: Linux server installation, guided terminal account authentication, reusable API application and credential setup with automatic private file management (advanced file import remains optional), session management, interactive chat with bots, guided independent bot settings and webhook management on the selected network, noninteractive commands and useful diagnostics.
- Software: a documented API and machine-readable CLI output for interaction, scenario execution and results. Use the existing private REST API.
- Direct AI: Telyx exposes its own MCP server and a supported connection path for ChatGPT, independently of AI Server Agent or MCP Gateway. Qualify the actual ChatGPT client/transport/authentication combination, not just an MCP handshake.
- Agent-mediated AI: an existing AI Server Agent installation is sufficient as the AI connection. If Telyx is absent, the Agent can discover its absence and install/configure it through authorized existing execution/lifecycle tools; if present, reuse it. Operate Telyx through its CLI/local API, without requiring a second ChatGPT MCP connection, separate Telegram session or an Agent upgrade. Guided account authentication remains a legitimate operator interaction; no copying login codes or session secrets into AI chat. Use current Agent terminal, jobs and protected service access where appropriate. If actual testing establishes a gap, propose the smallest optional generic adapter/tool(s) or integration in the Agent's own repository; do not make an Agent change a prerequisite speculatively. Telyx owns Telegram behavior and its own lifecycle. Agent owns generic execution/authority. Gateway is an optional routing mechanism, not a dependency.

## Core behavior

Use one authoritative core for accounts, sessions, projects, registered peers (including bot targets), operations and events. Human/CLI, API and MCP should share that core; clients must not contend for the same session database or silently duplicate external actions. Support multiple explicitly configured accounts and bot targets, including concurrent customer/admin scenarios, isolated project context and exact account/chat/message/button identity. Support the operator-authorized lifecycle of dedicated bots (provisioning, configuration, token management and deletion); evaluate supported BotFather and Managed Bots flows rather than assume their automation is already qualified. One-time human account enrollment and unified account-level AI authority (Full Management includes dedicated bot provisioning; Custom Access selects methods and peers; Read Only permits reads) must not require the operator to create every subsequent bot manually or enable a second provisioning grant. A prepared intent is not authorization to use an unrelated existing peer; reuse the live Core registry and private credential storage. Keep the shared account/session, identity, operation and observation primitives reusable for additional authorized AI-assisted Telegram account-management capabilities, without coupling them to the scenario runner. Develop additional explicitly scoped account/chat capabilities on the same primitives. Product capability approval never grants access to unrelated accounts, chats or external effects; actual authority and scope must be established separately. Present actual message/edit/delete events, keyboards, callback interaction, text and media, waiting/assertions, history and meaningful diagnostic outcomes. Provide reusable deterministic scenario definitions, structured results and CI-friendly execution; integrate product-owned backend assertions by explicit documented hooks rather than embedding any consumer's business logic. Use Telyx-owned qualification fixtures and native provider-boundary tests alongside genuine network and real-client visual/Mini App acceptance. Do not require an unofficial standalone Telegram test tool, build a general-purpose Telegram simulator, or promise production-equivalent behavior of Test Network.

## Required capability foundation

The initial published baseline establishes shared account/session ownership, native interaction, deployment and repeatable qualification. The following requirements continue to govern expansion, not assertions that every capability is already implemented. [Issue #1](https://github.com/AChWorks/telyx/issues/1) retains historical first-release acceptance; open work items own current implementation and evidence.

- Share action contracts, provider/session ownership, scoped identity, operation intent and reconciliation, observations, typed predicates, and runtime discovery across CLI, API, MCP and scenarios.
- Preserve native message content, formatting, reply/thread context and keyboard identities; support verified outgoing edits/deletions and native keyboard actions. Separate observed URL/Mini App/contact/location metadata from actual navigation or sharing and establish explicit authority for those effects.
- Provide reusable scenarios/inputs, multi-account operation, structured assertions and reports; use explicit backend evidence. Extend dedicated-bot management, settings, commands, webhook and menu/profile operations through supported interfaces, with safe account/target/session configuration.
- Extend media fidelity, album and voice/video support, efficient artifact handling, integrity checks, evidence search/export and operator-controlled retention. Keep private data protected and preserve necessary unfinished/uncertain recovery evidence. Permanent test history is not required: use configurable lifetimes, explicit maintenance, bounded replay/cursor semantics and storage reclamation without silently repeating a retired effect or imposing runtime action quotas. Preserve minimal active identity and ownership state; no implicit destructive cleanup or mandatory permanent tombstones.
- Support complementary visual/Mini App and browser workflows, project-owned workload and fault/reconciliation qualification, and appropriately scoped group/channel/account test contexts. Cover concrete initial needs with reusable fixtures and the existing scenario/core contracts; extend only for demonstrated needs. Distinguish real network, synthetic provider-boundary and visual evidence. No unofficial standalone Telegram test-tool dependency, full Telegram simulator or unrestricted provider proxy. Established SDKs and standard browser/execution infrastructure remain suitable.

## Practical management scope and delivery

Owner-approved direction (2026-12-04): maintain broad Telegram management,
testing and automation capability for operators and AI. Prioritize successful
end-to-end bot, account, chat and membership management, interaction, testing,
automation and recovery rather than exhaustive parity with Telegram's native
API. Business, Premium, Mini Apps and specialized client/provider workflows
remain valid product directions; sequence work by actual practical value,
feasibility, maintainability and release readiness. A new SDK method does not
by itself require a new public tool, Terminal item or development task.
Preserve useful implemented behavior and legitimate existing contracts;
remove evidenced redundancy rather than impose arbitrary tool/feature counts.
Release coherent, qualified workflow packages without waiting for every
provider feature. The capability inventory, current priorities and evidence
are owned by [Issue #22](https://github.com/AChWorks/telyx/issues/22).

Keep human workflows task-oriented, searchable where breadth warrants it,
and simple to start; retain appropriate advanced access. Make AI tools
discoverable with concise intent-oriented names, accurate typed schemas and
relevant results. Prefer supported client-native selective tool loading where
qualified. Measure actual task success, steps, latency and token/context use
rather than assume schema size is billed token use. Reuse the same Core and
method metadata rather than build a second execution or catalog system.
Capability discovery is not authorization; keep exact method contracts,
scope, actor identity, effect/replay semantics and private state intact.
Material public/access contract, UI/UX, new restrictions and consequential
effects remain subject to Owner decisions. Assess real SDK, actor, network,
entitlement and client availability; never advertise an unavailable operation
as working or silently expose unrelated resources.

The Owner approved opt-in Full Management, Custom Access and Read Only for AI on selected enrolled accounts. Preserve existing grants when no new grant is configured; make configured account-wide access practical without per-peer manual registration or repetitive approvals. Custom access can select actions and peer identities. The local operator manages the selected account independently through the same Core. Enforce effective delegated authority on direct requests and nested scenarios, never a role claimed in user-supplied JSON. The application-level grant is not an operating-system sandbox: arbitrary execution as the private state owner is administrative access. Preserve actual provider authentication, permissions, privacy/protected content and consequential-effect gates. No architecture approval activates new access on installed accounts.

Native Forward/Copy must correlate the actual provider acknowledgement to exact destination messages, preserve observed origin/header distinctions including hidden origin, and verify actual readback without inventing fidelity or replaying uncertain effects. Native dialog discovery must handle supported typed dialog unions and report incomplete provider pagination as incomplete. Verify the approved full-screen Terminal workflows through real installed PTY use. Use the Agent-managed browser for official Telegram Web qualification; authenticated interactions and genuine native mobile/Desktop acceptance remain separate from protocol or mobile-sized browser tests. The Owner authorized isolated, enrolled Main and Test Network accounts for actual candidate qualification on 2026-12-03; reuse these accounts and keep network-specific evidence boundaries.

Use product-local contracts and shared primitives rather than speculative shared packages or services. Future capabilities should reuse the established identity, operation, observation and adapter contracts. Discover installed native SDK types and actual verified provider capabilities; derive compatible typed handling where possible rather than maintaining redundant per-feature adapters. Keep observation, local contract availability, provider-accepted effects and live qualification distinct. Native schema discovery does not authorize arbitrary RPC calls. Qualify comprehensive single-account and same-network multi-account workflows with separately operator-authorized sessions, without requiring one to finish before the other. Qualify actual supported paths, including guided enrollment and direct hosted MCP access.
The optional native OpenAI Secure MCP Tunnel must be offered during
interactive setup and manageable from the installed terminal menu, with
persistent local supervision across terminal closure and reboot, explicit
private credentials, actionable diagnostics, and recovery of interrupted
configuration/update. Local and Agent use remain independent of this option. Resolve material UX and scope decisions with the Owner before implementing or exercising them. Independent review, checks and explicit release authority remain required.

## Reliability and trust

Use Telegram's supported authentication and an authorized dedicated test identity. Make network/identity selection explicit and prevent accidental cross-network/target confusion; never silently fall back to production. Protect session credentials and tokens at rest and in transit and omit them from general-purpose logs, API/MCP results, scenario files and repositories. Respect provider-directed limits and distinguish actual bot failure, test assertion, unavailable connection/session, timeout, uncertain remote effect and tool/infrastructure failure. Preserve correlation, actual outcomes and enough evidence for recovery; avoid blind duplicate sends when outcomes are uncertain. Across Main and Test Network, every operating path and capability must avoid arbitrary usage limits and hardcoded provider assumptions: discover actual behavior, use native provider decisions, and retain only validation required by real protocol, authorization, security, data integrity or resource needs. Make operator-variable settings configurable where justified. Material new controls and user-visible UI/UX decisions require Owner approval. No implicit real-customer, financial or production effects. Dedicated Main Network test accounts and bots are authorized for qualification; Test Network support remains a product goal, not a prerequisite to initial development. Keep identities and state separate by network.

## Architecture and delivery

The independently distributed Linux toolkit uses a shared session-owning Core, thin CLI/API/MCP adapters, Telethon MTProto and typed Bot API HTTP operations. Reuse the established owner, registry, journal, evidence, scenario and provider contracts; evolve them at concrete capability boundaries rather than add parallel state or services. Evaluate official TDLib/real clients and established Telegram tools for demonstrated unsupported requirements, without sharing a session database across competing owners. Prefer supported native/library functions; retain the smallest custom integration necessary. No Foundation dependency identified as necessary; re-evaluate fit on evidence. No mandatory web dashboard, separate microservices, external database or new Foundation without a demonstrated need.

Qualify independently authorized dedicated Main and Test Network resources, without counting evidence from one network as proof of the other. Keep real network, installed operator, synthetic provider-boundary and real-client evidence distinct. Exercise shared Core/CLI/API/MCP, direct ChatGPT and Agent-mediated access, scenario and concurrent multi-account workflows, error/recovery paths and clean-install/update behavior. Use current Issues for release sequencing and remaining qualification gates; do not duplicate transient version or CI status here. Require independent review and applicable Owner authorization for integration/release/deployment. The repository is public by Owner decision (2026-12-01). The Owner selected AGPL-3.0-only with reasonable original-project attribution under Section 7 (2026-12-02); see the unmodified [license](../LICENSE) and [NOTICE](../NOTICE). Redistributed Telyx-owned material preserves its original repository reference. Forks and alternative hosting remain permitted, and corresponding source must match the distributed or remotely offered version as required by the AGPL. Release channels and publication remain separate Owner decisions; public source visibility does not constitute a software release.

## Related sources

- [Telegram testing guide](https://core.telegram.org/bots/features#testing-your-bot)
- [Telegram test accounts](https://core.telegram.org/api/auth#test-accounts)
- [TDLib](https://core.telegram.org/tdlib/)
- [AI Server Agent](https://github.com/ach1992/ai-server-agent)
- [Koinon intake](https://github.com/AChWorks/koinon/blob/main/docs/workflows/new-project-intake.md) and [external effect safety](https://github.com/AChWorks/koinon/blob/main/docs/contracts/external-effect-safety.md)
