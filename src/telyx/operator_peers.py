# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Guided discovery and exact peer membership on the trusted operator surface."""
from .terminal import Back
from .models import normalize_invite
from .operator_credentials import hidden_value


class PeerMenu:
    def __init__(self, op):
        self.op, self.t = op, op.terminal

    def header(self, account, title="Peers & membership"):
        if self.t.fullscreen and self.t.size().lines < 18:
            self.t.clear()
            self.t.line(f"Telyx | {title}", "title")
            self.t.line(f"{account['account']} / {account['network']}", "muted")
            if self.op.scope and all(self.op.scope.get(k) == v for k,v in account.items()):
                self.t.line(f"Target: {self.op.scope['target']}")
        else:
            self.op.header(title)
            self.t.line(f"Selected account: {account['account']} / {account['network']}", "title")

    @staticmethod
    def label(peer):
        name = peer.get("label") or peer.get("username") or "Peer"
        return f"{name} | {peer['kind']} | {peer['marked_id']}"

    def associate(self, account, peer):
        result = self.op.call("peer_associate", {**account, "marked_id": peer["marked_id"]})
        if not result.get("ok"):
            self.op.report(result, "Peer selection")
            return
        self.op.scope = {**account, "target": result["result"]["target"]}
        self.op.snapshot()
        self.t.line(f"Selected: {self.label(peer)}", "success")
        self.t.line("Local association only; Telegram membership was not changed.", "muted")
        self.t.pause()

    def browse(self, account, query=None):
        after = None
        previous = []
        while True:
            payload = {**account, "limit": 20}
            if query is not None:
                payload["query"] = query
            if after is not None:
                payload["after"] = after
            result = self.op.call("peer_discover", payload)
            if not result.get("ok"):
                self.op.report(result, "Discover peers")
                return
            page = result["result"]
            peers = page["peers"]
            def redraw():
                self.header(account, "Discover peers")
                if query is not None:
                    self.t.line(f"Search: {query}", "muted")
                self.t.line(f"{len(peers)} visible peers on this page", "muted")
                if not page["complete"] and not page.get("next_after"):
                    self.t.line(f"Incomplete results: {page.get('reason', 'provider continuation unavailable')}", "warning")
            redraw()
            actions = [("peer", peer) for peer in peers]
            if page.get("next_after") is not None:
                actions.append(("next", None))
            if previous:
                actions.append(("previous", None))
            if not page["complete"] and not page.get("next_after"):
                actions.append(("refresh", None))
            if not actions:
                self.t.line("No matching dialogs.", "muted")
                self.t.pause()
                return
            labels = [self.label(peer) if kind == "peer" else
                      {"next": "Next provider page", "previous": "Previous provider page",
                       "refresh": "Refresh from the first page"}[kind] for kind, peer in actions]
            action, peer = actions[self.t.choice(labels, prompt="Select a peer or page", redraw=redraw)]
            if action == "next":
                previous.append(after)
                after = page["next_after"]
            elif action == "previous":
                after = previous.pop()
            elif action == "refresh":
                after, previous = None, []
            else:
                self.associate(account, peer)
                return

    def resolve(self, account):
        def selector(raw):
            raw = raw.strip()
            try:
                marked = int(raw)
            except ValueError:
                import re
                if not re.fullmatch(r"@?[A-Za-z0-9_]+", raw):
                    raise ValueError("Enter a marked Telegram ID or public username.") from None
                return {"username": raw}
            if not marked:
                raise ValueError("Enter a nonzero marked Telegram ID.")
            return {"marked_id": marked}
        result = self.op.call("peer_resolve", {**account, **self.t.ask("Marked peer ID or public username", selector)})
        if not result.get("ok"):
            self.op.report(result, "Resolve peer")
            return
        peer = result["result"]
        self.t.line(self.label(peer), "title")
        if self.t.choice(["Select verified peer", "Cancel"]) == 0:
            self.associate(account, peer)

    def membership(self, account):
        op, t = self.op, self.t
        if not op.scope or any(op.scope.get(k) != v for k, v in account.items()):
            t.line("Select a peer on this account first.", "warning")
            t.pause()
            return
        identity = op.call("identity", op.scope)
        if not identity.get("ok"):
            op.report(identity, "Peer identity")
            return
        t.line(f"Target: {op.scope['target']} | ID: {identity['result'].get('peer_id', identity['result'].get('bot_id'))}")
        action = t.choice(["Read current membership and role", "Join selected channel / supergroup",
                           "Leave selected group / channel"])
        if action == 0:
            op.report(op.call("membership_read", op.scope), "Current membership")
        else:
            if action == 2:
                t.line("Leaving changes the selected account's remote membership. Other members' history is not revoked.", "warning")
                if t.choice(["Leave this peer", "Cancel"]) != 0:
                    return
            op.perform("membership_join" if action == 1 else "membership_leave", {})

    def invite(self, account):
        op, t = self.op, self.t
        def valid(value):
            try:
                normalize_invite(value)
                return True
            except ValueError:
                return False
        raw = hidden_value(t, "Private invitation link or hash (hidden)", valid,
                           "Enter a valid Telegram private invite link or hash.")
        payload = {"invite_hash":normalize_invite(raw)}
        result = op.call("invite_inspect", {**account, **payload})
        if not result.get("ok"):
            op.report(result,"Private invitation")
            return
        preview = result["result"]
        t.line(preview.get("title") or "Private invitation", "title")
        t.line("Membership: " + preview["state"].replace("_"," "))
        if preview.get("peer"):
            t.line(self.label({**preview["peer"],"label":preview.get("title")}))
        if preview.get("participants_count") is not None:
            t.line(f"Participants: {preview['participants_count']}")
        if preview.get("subscription_required"):
            t.line("Telegram requires a paid subscription. No purchase was attempted.", "warning")
            t.pause()
            return
        if preview.get("requires_approval"):
            t.line("Joining submits an approval request; it does not establish membership.", "warning")
        if preview["state"] == "already_joined" and preview.get("peer"):
            if t.choice(["Select existing membership", "Cancel"]) == 0:
                self.associate(account,preview["peer"])
            return
        if t.choice(["Join using this invitation", "Cancel"]) != 0:
            return
        joined = op.perform("invite_join", payload, scope=account)
        if joined and joined.get("ok"):
            actual = joined["result"]
            if actual.get("is_member") and actual.get("peer"):
                if t.choice(["Select joined peer", "Return"]) == 0:
                    self.associate(account,actual["peer"])

    def run(self):
        op, t = self.op, self.t
        op.ready()
        alias, info = op.select_account()
        account = {"network": info["network"], "account": alias}
        while True:
            self.header(account)
            try:
                choice = t.choice(["Browse dialogs", "Search dialogs", "Resolve by ID or username",
                                   "Selected peer membership", "Inspect private invitation",
                                   "Inspect account operation"], redraw=lambda: self.header(account))
            except Back:
                return
            try:
                if choice == 0:
                    self.browse(account)
                elif choice == 1:
                    self.browse(account, t.ask("Search by name, username, type or ID", lambda v: v.strip() or None))
                elif choice == 2:
                    self.resolve(account)
                elif choice == 3:
                    self.membership(account)
                elif choice == 4:
                    self.invite(account)
                else:
                    op.inspect_operation(scope=account)
            except Back:
                continue
