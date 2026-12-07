# Terminal and installer

Telyx is a Linux toolkit for authorized Telegram management, testing and automation. The Terminal is the operator client of the same Core used by the machine CLI, private REST API and MCP. For delegated access and runtime contracts see the [runtime guide](RUNTIME.md).

**On this page**

- [Install or update](#install-or-update)
- [Release installer asset](#release-installer-asset)
- [Optional persistent MCP tunnel](#optional-persistent-mcp-tunnel)
- [Use the menu](#use-the-menu)
  - [Account enrollment](#account-enrollment)
  - [Account, session and access management](#account-session-and-access-management)
  - [Peer and membership management](#peer-and-membership-management)
  - [Bot targets, settings and integrations](#bot-targets-settings-and-integrations)
  - [Interactive messaging](#interactive-messaging)
  - [Scenarios](#scenarios)
  - [Evidence and retention](#evidence-and-retention)
  - [Recovery after interruption or disconnect](#recovery-after-interruption-or-disconnect)
  - [Bot actor and Managed Bot tasks](#bot-actor-and-managed-bot-tasks)

## Install or update

Use the [one-line release installer](../README.md#install-or-update-on-linux)
for a new Linux installation or update. A release asset is pinned to its
corresponding source commit. For reproducible source-based development,
fetch bootstrap.sh from an explicitly selected complete upstream commit
and pass that same commit as --revision. Bash and curl are needed for the
remote entry point. If Git is missing, the interactive bootstrap can offer to
install only Git with APT after confirmation. If Git is installed but unavailable
on PATH, repair that setup; on headless or unsupported systems install Git
using the distribution tools and rerun. No package-index refresh or OS upgrade
is automatic. No global Python package install is performed. The remote
bootstrap downloads an exact Git commit into a temporary source directory,
checks the fetched commit identity, calls the existing checkout installer,
and removes only that temporary source on normal exit or handled interruption.
The bootstrap discards inherited Git repository/index/object-store selectors
so that a caller's existing checkout is not changed; ordinary Git network
configuration remains available.
The persistent environment defaults to `${XDG_DATA_HOME:-$HOME/.local/share}/telyx/venv`;
`--venv` can reuse another compatible environment. The initial default private state
remains `${XDG_STATE_HOME:-$HOME/.local/state}/telyx`; an explicit `--state`
selects the intended state. After registration, the selected environment, state and
user service paths are reused unless an explicit separate installation is requested.
The same release command updates the selected environment to the latest
published stable release; a version-specific release asset remains pinned. An interrupted fetch does not touch the
environment; an installation failure preserves private state and reports the
failed stage. Rerun the verified revision after addressing that failure or
choose a separate environment with `--venv`. A power loss may leave a temporary
source directory; it is not runtime state. Do not remove another active
installer's files. To recover package versions after a failed update, follow
the journal compatibility guidance below rather than restoring state blindly.

The command substitution in README preserves the caller's stdin/TTY for the
existing menu and prerequisite confirmation. In a script or CI, append
`--no-menu`. The checkout-local installer remains available for a complete,
trusted source checkout (including independently distributed source):

```sh
bash install.sh
# automation / CI: an isolated environment without changing the native selection
bash install.sh --no-menu --no-launcher --venv .venv --state /private/test-state
# select a private state and optionally a different project environment
bash install.sh --state /private/telyx --venv /private/telyx-env
```

The checkout installer operates on the **current checkout**, not a remote branch or
automatically downloaded release. Select the intended source revision before
rerunning it for an update. Stop owners using the selected environment before
updating and follow the [journal migration and backup guidance](STATE.md#journal-migration-and-recovery).
The installer does not stop external services or change private Telegram
runtime data; selected Telyx-managed tunnel services are paused and restored
as described below.

It detects a usable Python 3.11+ and reuses a compatible existing virtual
environment. Before creating a new environment, the installer checks the known
persistent and applicable checkout-local defaults. It reuses an unambiguous
existing Telyx installation. A fresh checkout install uses `.venv`; a fresh
release install uses the persistent environment. If more than one applicable
legacy installation exists, select the intended `--venv` explicitly. On Debian/Ubuntu, when no suitable installed interpreter
with venv/ensurepip exists, it offers the missing packages from the existing
APT index and asks before any privileged install. It does not run an OS
upgrade, routine package-index refresh, or automatic global Python update.
APT may need additional dependencies; review its proposed changes.
On unsupported package-manager setups or headless missing-system-prerequisite
cases it reports what must be installed rather than guessing or elevating.

For Python packages it uses the declared requirements and pip's normal
only-if-needed strategy, not forced dependency reinstall/upgrade. Missing
pip in an existing environment is bootstrapped locally if possible. Before
an actual package install, the installer asks pip to satisfy the advisory
remediation recommendation (pip >= 26.2) in the selected virtual environment,
without upgrading already sufficient pip or any runtime dependency for this
check. This covers the reviewed installation-tool advisories, including
[CVE-2026-8643](https://github.com/advisories/GHSA-wf93-45jw-7689) and
[CVE-2026-13346](https://github.com/advisories/GHSA-qwm4-qh6w-59xr).
The check uses the existing configured index, wheelhouse and constraints;
it does not bypass offline or private sources. If the recommended pip
wheel is unavailable, the installer warns and may continue with the
existing functional pip. The operator can install a reviewed pip wheel
using the selected environment's Python and existing trusted sources,
or prepopulate the offline wheelhouse before retrying. This is not a
minimum runtime version or a guarantee that arbitrary packages/indexes
are trustworthy. Use trusted source and package repositories; pip can
execute package build/install code. A no-op installation performs no
tooling upgrade. A matching source fingerprint, installed source parity, dependency check
and CLI smoke test skip package installation entirely. A changed checkout
updates Telyx and only the dependencies needed to meet its requirements.
An incompatible or damaged existing environment is not deleted; choose
another path with --venv or repair it. A failed package update is reported;
private account state is not reset and a failed environment is not claimed
ready. Build isolation may fetch the declared build requirements when needed.
The installer holds an OS-released exclusive lease on the selected venv
directory across package installation, recovery and launcher registration.
Concurrent installers for that same environment must finish separately;
a failure or normal exit releases the lease without stale lock files.
A new environment is published with its lease already held and a
private initialization record for the selected path. If initialization
is interrupted, retry the same verified installer and path; only a
matching installer-owned initialization can be resumed. Unrelated
directories and damaged user-managed environments are preserved.
The lease is released before the interactive menu. A failed install may leave
partially updated packages; correct the reported failure and rerun the
verified installer. The existing managed-service recovery record is
retained until package verification and service restoration succeed.
When a previous package replacement left the installed CLI unusable,
the trusted source installer can reestablish the stopped/disabled
state using the same verified managed-unit transaction, without loading
the damaged runtime or changing private account state. Conflicting unit
ownership, setup state or an invalid recovery record stops that repair.

On a capable TTY, successful installation/update (including an already-ready
environment) opens the full-screen menu, clearing the visible screen and
restoring the prior terminal buffer on exit. Open a new login shell and type:

```sh
telyx
telyx interactive
telyx --help
telyx status
telyx --state /private/telyx enroll
```

The owner launcher is installed in `~/.local/bin/telyx` and records the
selected environment, state, and user service directories (no secrets).
It is not an alias and uses the selected environment's Python, even when
installation was invoked from another activated environment or the selected
path contains spaces. Most Linux login shells include this directory when it
exists. If PATH does not resolve to the selected launcher (including when a
foreign or unrelated system command takes precedence), the installer reports
that conflict and prints the actual owner command. Use that command or correct
your login PATH once; the installer never edits shell profiles. The existing virtual-environment console command
remains available for explicitly configured automation.

An existing registration is reused, including custom paths, even when the
update is launched from a different checkout. For a legacy unregistered install,
the known defaults are the persistent XDG/home locations and the applicable
Telyx checkout's `.venv` (including a bootstrap invoked from that checkout).
A unique installed runtime is preferred over an unrelated development venv.
When multiple applicable installations or default state directories exist,
select `--venv` or `--state` explicitly before updating. Arbitrary old custom
paths cannot be inferred; pass those existing paths explicitly. A damaged
shared registration is not treated as absence: recover it, use an intact
owner registration, or specify both intended paths. Use `--no-launcher` with explicitly separate paths for
a development or secondary environment; that does not change the selected
native command. The installer never replaces an unrelated command, follows
a launcher symlink, or silently changes a registered selection.

### Shared command from root and the installation owner

Install/update the runtime as the actual non-root owner; do not run pip or
an owner's checkout as root. To enable the same command from an ordinary
root login shell, an administrator runs the trusted release installer once,
with the actual account name (obtain it with `id -un` in the owner's shell):

```bash
BOOTSTRAP=$(curl -fsSL https://github.com/AChWorks/telyx/releases/latest/download/telyx-install.sh) && bash -c "$BOOTSTRAP" telyx --register-owner USER
```

Replace `USER` with the installation owner. This registration-only operation
installs the protected root-owned `/usr/local/bin/telyx`; it does not run pip,
open an enrollment session, create another Core, or require sudo for routine
invocation. For an existing installation without a registered launcher, select
its actual owner and pass its existing absolute `--venv PATH --state PATH`
if customized. For a legacy custom user-service environment, first update as
the owner with its original environment so the service selection is recorded.
If the legacy default state does not exist, explicitly specify the intended
state. When several installations exist, choose the intended owner and paths;
the installer does not scan other users' private directories or guess.

The system command switches all process user/group IDs to the recorded owner
before accessing owner-writable runtime files. It uses the recorded state and
service directories, sets the owner's HOME and user-manager context, and
preserves the terminal and standard streams without evaluating shell profiles
or inheriting the root environment. If the root working directory is
inaccessible to that owner, the launcher uses the owner's home. A different
non-root user cannot launch this installation. For root invocation use the
protected system command, never add an owner's writable bin directory to
root's PATH.

To restore a missing registration, rerun the verified installer with the
same intended paths. For damaged metadata, restore the correct registration
or explicitly remove only the verified damaged Telyx launcher before
re-registering. If an unrelated command or different selection is reported,
leave it untouched until the administrator and owner explicitly reconcile
PATH precedence or the old selection. Do not remove the runtime, state or
service files.
Re-register from the trusted release if a later release changes the shared
launcher itself. Routine package updates as the selected owner retain the
same system command, state and user service identity.
The installer and launcher select the current owner's XDG service context,
even when invoked through an administrator's inherited login environment.
Usable custom XDG directories are preserved; a relative or inaccessible
foreign base directory is not used as an owner default. The effective
runtime is selected again on each invocation because the user manager's
runtime may be absent until login/linger starts it. A foreign D-Bus address
is never inherited for the managed service operation. Explicit installation
paths and existing registration identity remain unchanged.

### Existing root-owned installations

An intentional pre-existing root-owned runtime is not forced to
change ownership. For that installation only, an administrator can upgrade
it from a trusted root-owned checkout or pinned release by explicitly
selecting the existing environment and intended private state:

```sh
bash install.sh --no-menu --venv /existing/root-owned/venv --state /existing/root-owned/state
```

Use the actual paths, not these examples. The same arguments work with
the release installer. The runtime must already exist and its reachable
application code and directory ancestry must remain protected from non-root
writes. No root virtual environment is created by this upgrade path, and
no state or session ownership is transferred. The owner launcher is
root-only in effect; use the printed command if it is not on PATH. If there
is no conflicting shared command, an administrator may register this
existing root-owned installation with `--register-owner root --venv PATH
--state PATH` to use the protected system command. This does not grant
non-root access to root-owned state. A registered non-root installation
remains the shared command's selected owner until deliberately reconciled;
do not replace it to update an unrelated root installation.

## Release installer asset

For a reviewed and authorized release, build the public `telyx-install.sh`
asset from the exact corresponding source commit using:

```sh
bash scripts/build-release-installer.sh "$REV" > telyx-install.sh
```

Set `REV` to the complete released commit. The builder reads that commit's
tracked bootstrap, not the working copy, and inserts the exact default
revision. Attach the generated script to the matching GitHub Release (not
a moving branch or a second hand-maintained installer). Verify that the
asset's default commit, release tag, package metadata and source correspond,
and test the asset before publishing. The downloaded script preserves the
caller's stdin and terminal; an explicit `--revision` remains available
for a verified source-based install. Follow the existing journal guidance
before downgrading an installation with retained state.

## Optional persistent MCP tunnel

During interactive installation or update, if a local tunnel is not already
configured, the installer offers **MCP Tunnel Setup**. Skip it for ordinary
local use or use through AI Server Agent; no tunnel client or service is
required for either path. Reopen **MCP Tunnel Management** from the installed
main menu to configure or change it later.

Create or select the tunnel in
[OpenAI Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels)
and obtain a scoped runtime API key with Tunnels Read + Use. Associate the
intended Platform organization and ChatGPT workspace, then select that tunnel
when adding your private MCP plugin. See the [official setup guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).
Enter the tunnel ID and runtime key only in the trusted operator terminal.
The selected private Telyx registry determines the accounts and targets
available to authorized callers; do not attach unrelated registries.

Telyx reuses a compatible installed official tunnel-client or downloads the
official latest Linux asset for the detected supported architecture and
verifies its published SHA-256. It runs the native doctor checks, stores the
key separately in a mode-0600 file under the private state directory, and
creates per-state systemd user units. No new public MCP or health listener is
opened: MCP uses native stdio and the health listener uses a private Unix
socket. The Core remains independent of the tunnel; stopping the tunnel
does not stop the Core. The menu never stops an unrelated external Core.
An existing foreground/externally supervised owner must be stopped by its
operator before adopting this managed setup.

Linux systemd/logind and a usable user service manager are required for this
optional integration. If linger is not already enabled, setup explains the
user-wide effect and asks before enabling it through loginctl (with normal
local administrator authorization if needed). Linger keeps services running
after logout; enabling tunnel auto-start additionally starts the configured
tunnel and its Core dependency after boot. Disabling auto-start does not
stop a running tunnel. If service setup is unavailable, local Telyx still
works without this integration. No systemd requirement is imposed on local
only installations.

**MCP Tunnel Management** provides status, configure/edit, start, stop,
restart, diagnostics and auto-start settings. Status distinguishes systemd
process state, native readiness, successful control-plane polling, and
observed MCP discovery; a running process or successful local doctor is not
proof of a working ChatGPT connection. Status inspection can succeed even
when the tunnel is stopped. Start/restart reports a nonzero CLI exit with
service/health evidence for a failed or unconfirmed local startup or an
explicit control-plane rejection. An active service with unconfirmed remote
polling remains usable locally; the result reports connection confirmation
separately. Confirm a real tool call after setup
and refresh the ChatGPT tool catalog after changes. The native client owns
transport retry/backoff, and Telyx preserves original operation IDs when
results cannot be confirmed.

Editing reuses the existing key if selected, or stores a new private key
reference. Invalid settings or a rejected replacement preserve the previous
configuration; if a replacement of an active connection cannot be confirmed
during setup, the previous configuration is restored. An interrupted setup
retains a private recovery record: choose **Configure / edit tunnel > Restore
previous settings**. Neither the registry nor its Telegram session and
operation evidence are erased. Removing local tunnel configuration stops the
managed services, removes their own unit files and selected runtime key, and
does not delete the remote OpenAI tunnel, revoke the key remotely, or disable
user-wide linger. The downloaded client remains available for reuse. If
local removal is interrupted, the same **Configure / edit tunnel** screen
offers to finish it, or retry the CLI `tunnel remove` / `tunnel recover`
action. Completed cleanup steps are not repeated against unrelated files.

The installer stops and disables the selected managed units before changing
their package, saves the prior running/boot state and restores it after
successful installation. A failed/interrupted update keeps that recovery
record until the intended local running and boot state is verified; rerun
the installer to complete it. Package recovery and remote authentication
are separate: when the local services and boot policy are restored, an
explicit remote rejection is reported as a connection error, not a failed
package update or a successful tunnel start. Correct it in the existing
**Configure / edit tunnel** screen; standalone Core use does not depend on
remote authentication. If local service restoration itself fails after
package verification, the saved intent remains available for retry. The
same screen can correct the connection or explicitly remove the optional
integration; an unsuccessful correction keeps the original recovery
intent. During package replacement the existing service-start and
configuration guards remain in effect. Unrelated environments and external
service supervisors remain the operator's responsibility. For
headless installation the existing `--no-menu` option never asks for tunnel
credentials or provisions the optional service. For local automation the
CLI has `tunnel status`, `start`, `stop`, `restart`, `doctor`, `enable`,
`disable`, `recover` and `remove` actions; normal interactive setup needs
none of those commands.

## CLI reports and automation

On a terminal, `telyx status`, `configure`, `backup`, `retention` and the
local `tunnel` management actions display human-readable status and grouped
evidence. The normal report does not imply a provider operation succeeded
merely because local inspection succeeded. Tunnel service state, local HTTP
readiness, OpenAI polling and observed MCP evidence are distinct. An
unobserved MCP check is not a successful ChatGPT call or proof of a fault.
`telyx tunnel doctor` verifies local client configuration, not remote
authentication.

Use the same commands with `--json` to always emit the original structured
result, or `--verbose` for the detailed human report, including tunnel
diagnostic fields. Redirected and piped stdout defaults to JSON for
compatibility; `NO_COLOR` and `TERM=dumb` disable report colors. The human
reports do not clear the terminal or wait for input. `call`, `operator-call`,
`poll-updates`, `serve`, `mcp` and the native `tunnel run` service entry
remain machine/protocol oriented, including on a TTY. Exit codes and
operation/plan semantics are unchanged. For example:

```sh
telyx tunnel status
telyx tunnel status --verbose
telyx tunnel status --json
telyx status --json
```

Interactive reports use the same presentation of safe structured fields,
including scenario step outcomes, expected errors, validation details,
settings and observed content. JSON remains available through the existing
advanced input, private evidence export and plan files. The installer uses
the verified new package's report for the captured service-restoration
result on a terminal; prior-package/pre-install recovery diagnostics can
still be JSON when the new package is not yet available.

## Use the menu

The standard header shows installed version, source project, core availability,
selected network/account/target and local transport state. Compact screens
prioritize task and scope over repeated branding. A connected
transport is not proof that an account or target was just verified.
The main menu provides Accounts & sessions, Targets & bot lifecycle,
Interactive chat, Scenarios, Evidence & retention, Diagnostics, Core
service, Select active target, MCP Tunnel Management and Peers & membership.

- Choose numbered actions; 0 returns to the previous menu or exits at the
  main menu. Long lists and short terminals support n/p paging. Invalid
  input is explained and requested again. Enter cancels most required
  fields; optional blank fields say so. Ctrl+C cancels the current action
  or wait. NO_COLOR disables semantic colors; a non-TTY or TERM=dumb
  uses plain text without screen-control sequences.

### Account enrollment

- Select **Main Network** or **Test Network**, then **Sign in to existing
  account** or **Adopt existing authorized session** in the trusted operator
  terminal. Under Sign in, select **Phone code** or **QR code**. Select or create your
  Telegram API application from [my.telegram.org](https://my.telegram.org): choose
  **Add new API application**, enter its name and positive API ID, then the
  hidden API Hash. Telyx creates and saves its private files automatically.
  Choose **Reuse existing API application** for another account (including
  after a cancelled login or removal of the last account), or **Import
  existing API JSON file (advanced)** to use an already prepared owner-only
  file in place. The registry continues to store references; application
  credentials are not exposed through the Core API or MCP.
  New login uses a unique private session directory, actual network/user
  verification and hidden two-step verification password in both methods.
  Phone-code login uses visible local phone/code entry, without automatic
  resend. QR login uses a local pure-Python QR encoder (no image files or
  external QR service), renders the code in the trusted terminal's screen
  and listens for the native Telegram login-token update. In an already
  signed-in Telegram app on the chosen network, open Settings > Devices >
  Link Desktop Device, scan the code and approve the requested session.
  Follow the terminal's resize guidance if needed. The QR refreshes on
  native token expiry, not on transport uncertainty; Enter or Ctrl+C
  cancels the wait. The code is cleared on expiry, acceptance or cancel.
  Screen-capable interactive TTYs are required for this visual method;
  use Phone code if unavailable. NO_COLOR continues to disable semantic
  colors, not the black/white QR symbol. Neither method falls back to the
  other network. Use a trusted, unrecorded terminal: authentication values
  and QR tokens are never written to application logs, recovery references,
  API or MCP responses.
  Explicit provider-directed DC migration continues the same rejected
  request after native Telethon switches DC; ambiguous server or transport
  failures are not retried by the enrollment layer. Provider rejection
  permits the operator to correct the code/password; expired or uncertain
  phone-code login is not silently retried. QR expiry refresh follows the
  [native QR protocol](https://core.telegram.org/api/qr-login); an ambiguous
  export/import response is not retried. The private session locator is saved
  before the first code request or QR export and remains available after
  interruption, including before registry registration. A local locator
  publication failure retains the session and reports that no login was
  submitted; an inconsistent native authorization/user result is not
  registered. Adopt only after
  verifying the intended session. A verified fresh login clears its recovery
  reference after registration. Adoption keeps the reference until
  **Verify account identity** confirms the selected network and user.
  When the current Core is running, adding an independent account uses its
  existing private operator socket and acquires the new session lease
  without interrupting other accounts. An exact registry version is checked;
  a lost commit response is reconciled against the exact saved entry,
  never by requesting a new Telegram login.
  For Test Network, create the account using the official Telegram client
  first; Telyx does not register Telegram accounts. On iOS, tap Settings ten
  times, then Accounts > Login to another account > Test. See the
  [official Telegram test environment guide](https://core.telegram.org/bots/webapps#using-bots-in-the-test-environment)
  for Desktop and macOS entry points. A new Test session uses the native
  [Telethon Test DC bootstrap](https://docs.telethon.dev/en/stable/developing/test-servers.html);
  subsequent redirects are provider-directed and network-verified.
  Never reuse a Main authorization key in Test or vice versa. For actual enrollment and network-specific qualification boundaries see the [release evidence](https://github.com/AChWorks/telyx/releases).

### Account, session and access management

- In **Accounts & sessions**, use **Add account** to sign in or adopt, and
  **Remove account** to remove only the selected local registry entry. Review
  its target/backend-hook reference counts and confirm. The Telegram account,
  session file, credentials, backend evidence and journal remain intact.
  A running Core disconnects and releases only the selected idle account;
  other accounts and their active operations remain available. Adopt the
  retained session again if needed; use the original alias only for the same
  identity. Existing ownership and atomic registry checks apply.
  **API applications** lists saved/imported applications and their account
  references, supports new applications, replacement/reassignment, rename,
  and removal of unused managed applications. Existing referenced
  credentials are preserved. Removing an unused managed application uses the
  existing live Core and the existing confirmation. Active enrollment and
  registered accounts retain their application; retained recovery references
  are shown before confirmation and are not discarded by removal.
  Application reassignment uses the running
  Core without restarting unrelated accounts; a changed application
  reconnects only its selected idle session on the next native request.
  **Edit account / AI access**
  changes the selected account's API application, verifies a replacement
  authorized session before publishing it, and configures unified AI access.
  Session replacement preserves the previous file, transfers only the selected
  idle account owner and does not restart Core; verification failure preserves
  the existing registration.
  **Configure AI access** selects Full Management (including bot creation),
  Custom Access (methods and native marked peer IDs), Read Only
  or existing registered-peer access. Review the selected account and grant
  before saving. A running Core applies this local access change without
  restarting its session; previously submitted effects are not cancelled.
  No change is made when cancelled. See [lifecycle](LIFECYCLE.md#ai-assisted-dedicated-target-provisioning).
- **Accounts & sessions > Sessions & security > Log out current Telyx session**
  reads the current verified device for the selected network and account.
  Review the consequence and confirm or cancel. Only that exact authorization
  is eligible. Telegram logout ends the remote authorization; the local session
  file, registry, access grants and history are retained. Re-enroll or replace
  with verified same-actor identity before reuse. A native acknowledgement is
  shown separately from local disconnect and identity invalidation, which may
  be unconfirmed. Recover an uncertain operation by its original operation ID
  via the existing account-scoped recovery path; do not repeat it blindly.
  This action is private to the local operator, not a public AI or scenario tool.

### Peer and membership management

- **Peers & membership** selects an enrolled account, browses or searches
  actual dialogs, and resolves an exact marked ID or public username.
  Native result pages and terminal display pages are distinct; partial
  provider results are labeled. Selecting a verified peer automatically
  reuses or creates its local association and makes it the active target;
  this does not change remote membership. **Selected peer membership**
  verifies identity, reads own role/membership, joins an ordinary
  channel/supergroup or leaves a group/channel. Pending approval and
  uncertain provider outcomes are shown separately. The original operation
  ID is retained for recovery. **Inspect private invitation** accepts a
  hidden private invite hash/link and previews the actual provider response.
  Cancel leaves membership unchanged; joining explicitly submits the
  invitation and shows the verified, pending or uncertain result. Paid
  subscription invitations do not trigger purchases. After verified join,
  the peer can be selected as a local association. **Inspect account
  operation** recovers the original account-scoped operation ID without
  requiring a target. The **Accounts & sessions** task groups expose profile/preferences,
  privacy/security/session authorizations, contacts, Close Friends, blocklists,
  folders/shared invitations, Business configuration, connected bot/peer
  state, owned Business chat links and text, file and contact/location Quick Replies,
  native autosave and autodownload settings, transient own presence, profile
  photo/video inventory and lifecycle, saved notification sound inventory and
  upload/removal, notification category/peer/topic sound choice and native
  exception inventory, entitlement and Stars
  inspection, including owned/received Star Gifts, using the same typed
  Core contracts. Account-owned file operations
  accept inline content or an existing staged artifact and its explicit source
  scope. Paid operations are not
  triggered by inspection. Dialog, topic and user-thread read/notification
  groups expose their exact native unread alert actions. They work without a target when account-scoped.
  **Peers & membership** additionally exposes native creation, chat settings,
  participants, invite administration, forum topics, monoforum reads and
  Community management. Select a newly created verified peer to associate it
  locally. Private invitations retain their existing explicit hidden-input
  and reference-based paths.

### Bot targets, settings and integrations

- **Targets & bot lifecycle > Inventory > Manage target registrations** adds existing
  bots or explicit group/channel peers, edits selectors, and removes local
  registrations. Group/channel registration and changed selectors are
  verified before publication. Local removal preserves remote peers,
  credentials and journal evidence; remote bot deletion remains separate.
  Prepared bot targets can be created and corrected through the live Core;
  retained creation/rotation credentials can be reconciled using the
  original operation ID.
- **Targets & bot lifecycle > Settings > Inspect bot / Configure bot setting**
  provides guided forms for the supported typed settings: names and
  descriptions (language selection), commands (audience and language),
  Menu Button & Mini App (default or selected account), native features,
  suggested default administrator rights, and static/animated profile
  photos or removal. The menu reads the selected setting first. Feature
  patches include native observed compatible boolean fields; omitted
  fields are not intentionally changed. Command lists are replacements,
  with guided entry, JSON entry or explicit clear.
- **Targets & bot lifecycle > Integrations > Webhook Management** is available on both configured networks, with
  inspection, configuration, removal, delivery diagnostics and a local
  private secret entry/reference. The selected account determines the
  provider network; the terminal does not choose another route. The
  guided form exposes the existing typed delivery options, including
  optional public certificate, connection count, IP and update types.
  Pending updates are kept unless the operator explicitly requests
  discarding them. The display reports observed delivery errors and
  pending counts, not an inferred delivery success. See [native setting
  semantics](LIFECYCLE.md) for provider readback and receipt limitations.
  **Add bot target** offers an unmanaged target, hidden Bot Token entry,
  automatic unused token storage for a future dedicated bot, or an advanced
  existing private file/destination. **Private bot token reference** and
  **Private webhook secret reference** accept hidden values, save owner-only
  files automatically, or reuse explicit private paths. Changing or removing
  a local reference neither changes Telegram nor overwrites/deletes the old
  file. Private managed credentials live under the selected state directory
  in `credentials/` (0700 directories, 0600 files); entered values are
  not printed. Registry changes follow the existing owner/restart and atomic
  configuration checks. If a new credential is saved but its registry update
  fails, its private path is retained in the diagnostic; check the current
  target before reusing it through the advanced file option. Media, public
  certificates, existing sessions, advanced registry imports and imported
  scenario plans still take real file inputs.

### Interactive messaging

- **Interactive chat** groups history/search, send/reply/media, forward/copy,
  draft/read/notifications and native interactions. The verified active forum
  topic or monoforum user thread is retained for the exact selected peer and
  passed to supported operations; switching peers clears it. Peer-wide
  operations are identified separately. Draft/read controls match the
  conversation kind. Native-options send forms allow selection of an eligible
  Send As identity for the operation. Telegram may persist the choice as
  its chat default; inspect or intentionally set that default through the
  existing Native interactions actions.
  Chat history displays message IDs, text, media summaries and keyboard
  labels. Select a current observed inline callback or ordinary reply-keyboard
  button, or explicitly enter contact/location test data for a supported
  request button. Client-only buttons (for example URL and Mini App) display
  their metadata rather than pretending to invoke a client. The selected
  topic or user thread is also carried into attachment capture/read/staging,
  artifact management and current keyboard actions. Native interactions
  includes scheduled file and contact/location creation/replacement and free
text/file/contact/location suggested-post proposal/read/decision; the existing
  confirmation distinguishes approval that can publish or schedule content.
  Send
  text/slash commands verbatim, reply, edit/delete an exact outgoing message,
  construct native UTF-16 formatting spans, send media/album/voice/video
  notes, inspect an attachment digest, read events or wait with exact
  fields or a typed predicate. The menu reuses the same scoped Core and
  journal. Local media, photos and public certificates use the existing
  chunked artifact store; no new file-size quota or Telegram owner.
- Token rotation/deletion retains the existing exact-target confirmation
  and lifecycle checks. All new settings and chat forms use the same
  mutation/recovery path, not a second network client.
- Large native task menus (account profile, native interactions and Bot
  Actor) group actions by task. Use `s` (Find an action) at the parent to
  search all its actions, or inside a category to search that category.
  Results use the original typed action and selected scope. Numeric
  choices and `n` / `p` paging remain available; `0` returns or cancels.
- Guided forms distinguish required values, optional fields and omitted
  defaults. Follow the type and range hints. Use **Review / edit entered
  fields** to change an entered value or remove an optional field; **Finish**
  validates the draft before any action is submitted. Correct invalid values
  in the same form; compact terminals page validation details before returning
  to the draft. Entered empty text is distinct from an omitted field.
- Where the typed contract supports it, select a local file (with a proposed
  filename), an existing scoped artifact or advanced inline base64. Bot
  media also supports provider file IDs and HTTP(S) URLs. The chosen
  source is exclusive. A local file selection is retained in the editable
  draft and staged on Finish, using its final selected network/account/target
  and applicable topic or user-thread route, including literal Scenario routes.
  Invalid paths and staging failures can be corrected without discarding other
  fields. A future Scenario thread cannot be staged before its identity is
  known; use inline media or an artifact reference in the resolved route.
  Whole-forum staging remains supported where the Core already supports it.
  Bot API destination fields do not change the acting bot's artifact namespace.
  Staging alone does not send a message; cancelling Apply may retain staged
  local evidence. Account-only operations retain their explicit source requirements.
- Compact terminals page menus, previews and evidence. The selected actor
  and applicable target remain explicit; Bot API destination IDs are
  distinct from the acting bot. For a consequential action review the
  displayed intent before Apply; invalid confirmation input redisplays the
  same intent or repeats its paged review. Partial results and provider acknowledgements
  are not automatically full effect confirmation. Use Diagnostics > Inspect
  operation with the original ID for an uncertain result.

### Scenarios

- **Scenarios > Quick bot test** sends a message and verifies expected
  incoming text and/or a button at a selected row/column using an ordinary
  checkpoint/send/wait scenario. It shows the selected network/account/target
  and any selected topic/thread, supports a user-chosen timeout, exact reply
  correlation or an explicitly unthreaded observation, and can save the
  definition for later runs. Unthreaded evidence does not prove causality;
  use a unique expected response for concurrent chats. No button is clicked
  by this test. Inspect the original run after interruption.
- **Scenarios > Build reusable scenario** presents common actions, Find an
  action (shared task-word search) and Browse all actions. The existing
  typed forms, explicit scopes, native action arguments, assertions and
  prior-step result references remain. Save, edit,
  inspect and run definitions, browse recorded runs and recover the
  exact retained run plan. JSON import remains available. Private authored
  definitions and original run inputs are kept separately from Core
  results; they contain no credential values. A new intent receives a new
  run ID; an interrupted intent keeps the original ID.

### Evidence and retention

- **Evidence & retention** searches scoped events and operations, browses
  scenario runs, downloads and manages private artifacts, and exports
  JSON or digest-verified attachment bytes into the private exports
  directory. Edit the existing retention policy and preview eligible
  maintenance before explicitly applying it. The confirmed preview must
  still match the eligible set. Existing managed service state is restored.
  Reusable definitions, original run inputs and explicit exports are
  operator-managed files, not automatically deleted by journal retention.
  Failures explain the stage and operation/run ID. For unknown or
  interrupted effects, inspect the original operation/run and history;
  the menu never automatically repeats a mutation.

### Recovery after interruption or disconnect

The terminal saves a minimal locator before dispatching an operation or
scenario. These references survive terminal exit, SIGTERM/SIGHUP, a lost
connection, or a result that was not acknowledged. On reopening the same
state directory:

- **Diagnostics > Inspect operation** (also available in Interactive chat)
  offers saved operation IDs and their exact network/account/target scope.
- **Scenarios > Inspect saved run** offers saved run IDs. Status lookup
  uses the original run and does not execute the plan again.
- **Accounts & sessions > Add account > [network] > Adopt existing
  authorized session** shows retained session paths for the selected network. Verify the intended authorization before adoption; do not request
  another login merely because the first result was lost.

References are owner-only JSON files in `operator-recovery/` under the
selected private state directory. They contain only the original operation
scope and ID, run ID, or network and session path; no request bodies,
credentials, results, or message history. The existing Core journal and
registry remain authoritative. Acknowledged confirmed operation results,
provider-rejected and known not-submitted operations, and passed runs, remove their references.
After inspecting any other result, keep the reference or explicitly
remove only that reference; the journal is unchanged. Independent
operations are not blocked by unresolved references. If a retained
enrollment is deliberately abandoned, its matching recovery JSON can be
removed after checking the session; this does not delete the session.
Invalid or unreadable recovery files are reported, not silently removed.

The menu reuses an existing local core. A feature needing the core can
start a private menu-owned process; Core service also permits explicit
start/reuse, status refresh or stop of that owned process. Registry edits
use the existing atomic configure transaction with a snapshot comparison;
a menu-owned Core or the exact Telyx-managed service is gracefully
restarted if needed, restoring the prior tunnel state. An unrelated external
owner must be stopped by its operator before a registry edit. On exit the
menu releases only its temporary child; the managed persistent services
remain running. It does not force-kill a Core still finalizing work.
No public listener is created.

Offline tests cover input recovery, rendering and terminal controls,
session adoption and synthetic provider login (including native DC
migration and asynchronous cancellation), identity/scope and operation
correlation, existing owner preservation, and real local CLI/Core scenarios.
PTY termination tests with delayed local responses verify operation/run
lookup after reopening without repeating the original effect.
No synthetic account or local client test proves live Telegram enrollment,
second-account behavior or actual ChatGPT connection.

### Bot actor and Managed Bot tasks

Use **Targets & bot lifecycle > Integrations > Bot actor operations** to
verify an actor, inspect chat/member/Business state, observe pending updates
without acknowledgement, capture scoped Journal observations, explicitly
acknowledge a captured queue prefix, send text/contact/location/media,
edit/delete exact messages, forward/copy, edit captions/keyboards, send
and close polls, pin/react, send chat actions, answer observed inline
queries/callbacks, manage verified Business messages or inspect/modify
managed-bot access. The same group includes bot Stars balance, seller
transactions, captured paid-media purchase inspection and priced photo/video
sending. Use the existing typed media source (file ID, URL or scoped upload);
review the explicit price and destination before Apply. Acknowledgement is
not proof of purchase or settlement. The **Interactive chat > Native
interactions** group exposes paid-message Stars revenue for the selected
private peer or seller thread. See the [seller-side workflow](SCENARIOS.md#seller-side-stars-and-paid-media)
for transaction, purchase and provider continuation semantics.
Queue acknowledgement is a native effect: use it only
for a polling workflow you own, after inspecting the captured projections.
It does not take over or change existing webhooks or subscriptions. The acting bot appears in the
existing scope header; destination chat/message IDs are separate native
arguments. **Lifecycle > Create managed bot** reuses the prepared-target
workflow and selects a configured manager bot in the same account. Use
existing operation recovery for an uncertain creation, not another create
request. No credentials are displayed.

**Lifecycle > Rotate managed bot token** requires the exact target alias
and an existing configured manager. Recover an uncertain replacement
with the original operation ID. **Scenarios > Request cooperative
cancellation** requests a stop at a safe runner boundary; see
[composed plans](SCENARIOS.md#composed-plans) for cleanup and recovery.
