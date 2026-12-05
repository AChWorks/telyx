# Telyx — Project specification

This is the durable product and engineering contract. Actual implementation, release qualification and outstanding work belong to the [release notes](https://github.com/AChWorks/telyx/releases), associated PRs and [open Issues](https://github.com/AChWorks/telyx/issues?q=is%3Aissue+is%3Aopen). The technical guides describe how to use the implemented product.

## Purpose and boundaries

Telyx is an independently installable Linux toolkit for genuine Telegram management, testing and automation by human operators, software and AI agents. It supports explicitly selected Main Network and official Test Network accounts and their authorized bots, users, groups and channels through native Telegram interfaces. It is not another Telegram network simulator, unrestricted raw RPC proxy, replacement graphical Telegram client or a consumer-specific testing system. Telyx owns its dedicated qualification fixtures; AChBot and other consumer projects are not implementation or acceptance dependencies.

The product direction is broad, practical and extensible. Prioritize successful end-to-end account, chat, membership, bot, message, scenario and operational workflows. Business, Premium, Mini Apps, specialized native features and real-client workflows are valid future directions; sequence coherent packages by observed demand, feasibility, maintenance cost and release value rather than exhaustive Telegram API parity. Preserve useful implemented behavior and legitimate contracts; remove evidenced redundancy rather than impose arbitrary counts. The [current development roadmap](https://github.com/AChWorks/telyx/issues/29) owns prioritized opportunities; the [historical inventory](https://github.com/AChWorks/telyx/issues/22) records earlier qualification boundaries, not an active all-capabilities release gate.

## Operating paths

- **Human:** guided Terminal installation/update, private phone-code/QR sign-in or existing-session adoption, reusable API applications and credentials, account and peer management, interaction, bot lifecycle, scenarios, evidence, recovery and diagnostics. Advanced explicit file imports remain supported.
- **Software:** machine-readable CLI and private Unix-socket REST with exact typed method contracts, reusable scenarios and operation/run reconciliation.
- **Direct AI:** standalone typed MCP and an authorized direct ChatGPT connection independent of AI Server Agent or MCP Gateway. The optional native OpenAI Secure MCP Tunnel is offered during interactive setup and managed by the installed menu, with explicit private credentials, persistent supervision, diagnostics and interruption recovery.
- **Agent-mediated AI:** an existing AI Server Agent connection can discover/install/configure or operate Telyx through authorized existing execution/lifecycle tools, CLI and private Local API. Do not require a second session, MCP connection, Agent upgrade or Gateway. Telyx owns Telegram behavior; Agent owns generic execution and authority. Any necessary new cross-project integration must be justified by actual gaps and owned in its natural repository.

All interfaces share one session-owning Core, registry, method/actor/scope/effect contracts, operation and observation journals, evidence and scenario runner. No competing session databases or parallel execution/catalog systems. Use Telethon MTProto and typed Bot API operations; assess official/native libraries or real clients for demonstrated gaps. Prefer reusable product-local primitives; introduce a shared Foundation, additional service, database or dashboard only for a demonstrated need.

## Capability and interaction principles

- Support multiple explicitly selected accounts, peers and bot targets, concurrent same-network workflows and exact network/user/chat/message/button identity. Retain native formatting, reply/thread context, keyboards, media, verified outgoing changes, message/peer/account events and actionable diagnostics.
- Native Forward/Copy must correlate actual provider acknowledgements to exact destination messages and distinguish native origin, hidden origin and fidelity; do not guess readback or replay uncertain effects. Native dialog/Community discovery must report incomplete provider pagination as incomplete. Metadata for URLs, Mini Apps, contacts and locations is not authorization to navigate or share data.
- Provide operator-authorized dedicated bot provisioning, settings, token management, webhook and deletion through supported BotFather/Managed Bots/Bot API paths. A prepared intent is not authorization to interact with an unrelated existing peer. One-time operator enrollment and the unified account grant should not require repeated manual bot provisioning or a separate provisioning grant.
- Reusable, typed scenarios use the same Core, verified scope, observations, operation identity and recovery; support parameterization, concurrent customer/admin roles, assertions and structured results. Consumer backend evidence is supplied only via configured explicit hooks, not embedded consumer logic.
- Preserve native media and artifact integrity, evidence search/export, configurable retention and private backup/recovery. Do not conflate runtime/schema availability, provider entitlement, local observation, confirmed effect or live qualification.
- Human workflows should be task-oriented, searchable where breadth warrants it and simple to start, with appropriate advanced access. AI tools should have concise intent-oriented descriptions and accurate typed schemas. Prefer supported native selective loading/programmatic calling where actually qualified; measure task success, steps, latency and input/output usage rather than infer billed-token reduction. Discovery never replaces exact method and authority validation.

## Identity, authority and operator control

Authenticate through supported private operator flows; keep credentials, session files, login codes, password, QR tokens and API secrets out of AI chat, shared logs, scenario files, repositories and delegated results. Enrollment or adoption uses the selected Main/Test Network and verified actual identity. Do not silently switch networks or substitute an actor. Explicitly configured identities and peer associations are distinct from provider membership or access.

The operator can select **Full Management** (including dedicated bot provisioning), **Custom Access** (exact methods and optionally peer identities), **Read Only**, or retain existing registered-peer authority. Existing grants are preserved unless explicitly changed. Full Management makes configured account-wide access practical; Custom Access must not silently expand scope. The local operator uses the same Core through a separate private owner transport. Delegated requests and nested scenario actions enforce the effective grant, not a role claimed in JSON. Arbitrary OS execution as the private state owner is administrative access, not sandboxed by application grants.

Actual provider authentication, permissions, protected content, entitlement and consequential-effect requirements still apply. Approval of a capability does not activate access to any installed account or authorize an unrelated external effect. New material public/access contracts, user-visible UI/UX decisions, new or tightened usage restrictions and consequential effects require applicable Owner approval.

## Reliability, recovery and delivery

Use stable operation IDs and retain provider acknowledgement, exact identity, intent and necessary evidence. Distinguish assertion failure, invalid input, provider rejection, entitlement, unavailable connection, timeout and uncertain effect; never report fabricated success or blindly repeat an uncertain effect. Preserve sessions, ownership, concurrent unrelated accounts and recovery across interruption, restart, update and restore. Retention is configurable with explicit maintenance, bounded replay/cursor semantics and safe storage reclamation; do not silently discard unfinished/uncertain evidence or impose permanent tombstones or arbitrary action quotas. Discover provider bounds and preserve intrinsic validation for protocol, authorization, security, data integrity and actual resource needs. No implicit real-customer, financial or production effects.

Qualify independently authorized dedicated Main and Test resources separately. Separate offline/synthetic provider-boundary, installed operator/PTY, actual network and real-client evidence. Actual private sign-in is operator-owned. Test representative native workflows, same-network concurrent accounts, direct ChatGPT and Agent-mediated access, scenario/CLI/REST/MCP parity, supported error/recovery paths and installation/update/restore. Use the Agent-managed browser for official Telegram Web qualification; mobile-sized browser or protocol tests do not establish native mobile/Desktop behavior. Do not claim exhaustive provider/client parity. Prefer focused checks and reuse unaffected valid evidence; independently review code/behavior changes and obtain applicable Owner authorization for integration, publication and rollout.

## Distribution and license

Public repository; independently distributed stable releases through GitHub Releases with pinned source installer assets. The license is [AGPL-3.0-only](../LICENSE) with [Section 7 original-project attribution](../NOTICE). Preserve copyright and origin, identify modifications and provide corresponding source as required. Forks and alternative hosting remain permitted. Public source visibility is not a software release; actual distribution and deployment remain separate decisions.

## Related sources

- [Telegram testing guide](https://core.telegram.org/bots/features#testing-your-bot)
- [Telegram test accounts](https://core.telegram.org/api/auth#test-accounts)
- [TDLib](https://core.telegram.org/tdlib/)
- [AI Server Agent](https://github.com/ach1992/ai-server-agent)
- [Koinon external-effect safety](https://github.com/AChWorks/koinon/blob/main/docs/contracts/external-effect-safety.md)
