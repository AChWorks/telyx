# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Deterministic native ephemeral and draft qualification; no effects here."""
from hashlib import sha256

from hosted_plan import reference as ref


def _step(name, action, args=None, *, scope=None, phase="main", lane=None, when=None):
    row = {"id": name, "action": action, "args": args or {}}
    if scope is not None:
        row["scope"] = scope
    if phase != "main":
        row["phase"] = phase
    if lane is not None:
        row.update(parallel_group="callback", parallel_lane=lane)
    if when is not None:
        row["when"] = {"actual": ref(when, "ok"), "equals": True}
    return row


def _assert(name, actual, expected, **kwargs):
    return _step(name, "assert", {"actual": actual, "equals": expected}, **kwargs)


def _result(step, *path):
    return ref(step, "result", *path)


def _hash(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _challenge(run_id):
    return "telyx-transient:" + _hash(run_id)[:32]


def _wait(name, scope, after, seconds, match, *, predicate=None, **kwargs):
    args = {"after": after, "timeout_seconds": seconds, "match": match}
    if predicate is not None:
        args["predicate"] = predicate
    return _step(name, "wait_event", args, scope=scope, **kwargs)


def ephemeral_plan(bot_scope, chat_scope, run_id, seconds):
    """Reply to a fresh ordinary callback; no elevated bot role is needed."""
    challenge = _challenge(run_id)
    uid = _result("chat_before", "user_id")
    chat = _result("chat_before", "peer_id")
    bot = _result("bot_before", "bot_id")
    cursor = _result("chat_before", "cursor")
    trigger = _result("trigger", "message_id")
    eid = _result("ephemeral", "ephemeral_message_id")
    route = {"chat_id": chat, "receiver_user_id": uid, "ephemeral_message_id": eid}
    correlation = {"marked_id": chat, "receiver_user_id": uid, "receiver_is_observer": True,
                   "sender_marked_id": bot, "persistent_message": False, "ephemeral_message_id": eid}
    callback = _result("callback", "updates", 0, "callback_query_id")
    key = _result("callback", "update_keys", 0)
    steps = [
        _step("initial_queue", "bot_actor_updates_capture", scope=bot_scope, phase="setup"),
        _step("bot_before", "checkpoint", scope=bot_scope, phase="setup"),
        _step("chat_before", "checkpoint", scope=chat_scope, phase="setup"),
        _assert("same_user", _result("bot_before", "user_id"), uid, phase="setup"),
        _step("actor", "bot_actor_identity", scope=bot_scope, phase="setup"),
        _assert("same_bot", _result("actor", "bot_id"), bot, phase="setup"),
        _step("history_before", "history", {"limit": 5}, scope=chat_scope, phase="setup"),
        _step("trigger", "bot_actor_send", {"chat_id": chat, "text": challenge + ":trigger",
              "inline_keyboard": [[{"text": "Confirm", "callback_data": challenge}]]},
              scope=bot_scope, phase="setup"),
        _wait("seen_trigger", chat_scope, cursor, seconds, {"kind": "message", "message_id": trigger,
              "text": challenge + ":trigger", "outgoing": False, "sender_id": bot}, phase="setup"),
        _step("click", "click", {"message_id": trigger, "row": 0, "column": 0,
              "callback_key": _result("seen_trigger", "buttons", 0, 0, "callback_key")},
              scope=chat_scope, lane="user"),
        _step("callback", "bot_actor_updates_capture", {"wait_seconds": 1, "wait_match": {
              "after": _result("bot_before", "cursor"), "timeout_seconds": seconds,
              "match": {"kind": "bot_update", "update_kind": "callback_query"},
              "predicate": {"op": "all", "conditions": [
                  {"op": "equals", "path": ["update", "sender_id"], "value": uid},
                  {"op": "equals", "path": ["update", "callback_data"], "value": challenge},
                  {"op": "equals", "path": ["update", "message", "chat_id"], "value": chat},
                  {"op": "equals", "path": ["update", "message", "message_id"], "value": trigger}
              ]}}}, scope=bot_scope, lane="bot"),
        _step("ephemeral", "bot_actor_ephemeral_send", {"callback_query_id": callback,
              "update_key": key, "text": challenge + ":new"}, scope=bot_scope, lane="bot"),
        _step("answer", "bot_actor_answer_callback", {"chat_id": chat, "message_id": trigger,
              "callback_query_id": callback, "update_key": key, "text": "Confirmed"},
              scope=bot_scope, lane="bot"),
        _assert("click_ack", _result("click", "callback_acknowledged"), True),
        _assert("bot_ack", _result("answer", "callback_answered"), True),
        _assert("ephemeral_chat", _result("ephemeral", "chat_id"), chat),
        _assert("ephemeral_receiver", _result("ephemeral", "receiver_user_id"), uid),
        _assert("not_ordinary", _result("ephemeral", "ordinary_message_available"), False),
        _wait("new_event", chat_scope, cursor, seconds, {"kind": "ephemeral_message_new",
              **correlation, "text_sha256": _hash(challenge + ":new")}),
        _step("edit", "bot_actor_ephemeral_edit", {**route, "text": challenge + ":edited"}, scope=bot_scope),
        _wait("edit_event", chat_scope, _result("new_event", "seq"), seconds,
              {"kind": "ephemeral_message_edit", **correlation, "text_sha256": _hash(challenge + ":edited")}),
        _step("delete", "bot_actor_ephemeral_delete", route, scope=bot_scope, phase="teardown", when="ephemeral"),
        _wait("delete_event", chat_scope, cursor, seconds, {"kind": "ephemeral_messages_deleted",
              "marked_id": chat, "persistent_message": False},
              predicate={"op": "contains", "path": ["ephemeral_message_ids"], "value": eid},
              phase="teardown", when="delete"),
        _step("cleanup_trigger", "bot_actor_delete", {"chat_id": chat, "message_id": trigger},
              scope=bot_scope, phase="teardown", when="trigger"),
        _step("history_after", "history", {"limit": 5}, scope=chat_scope, phase="teardown"),
        _assert("history_restored", _result("history_after"), _result("history_before"), phase="teardown"),
        _step("final_queue", "bot_actor_updates_peek", scope=bot_scope, phase="teardown"),
    ]
    return {"run_id": run_id, "steps": steps}


def draft_plan(scope, run_id, seconds, *, rich=False):
    """Observe exact native live drafts, then verify the final persisted message."""
    challenge = _challenge(run_id)
    # Fresh positive fixture ID; the provider's observed native long is
    # correlated separately and is never guessed from a Bot API receipt.
    draft_id = int(_hash(run_id)[:8], 16) % (2**31 - 1) + 1
    uid = _result("before", "user_id")
    bot = _result("before", "bot_id")
    cursor = _result("before", "cursor")
    field = "rich_message" if rich else "text"
    evidence_field = "native_rich_content" if rich else "text_sha256"
    final_field = "native_rich_content" if rich else "text"
    action = "SendMessageRichMessageDraftAction" if rich else "SendMessageTextDraftAction"

    def content(text):
        return {field: {"blocks": [{"type": "paragraph", "text": text}]} if rich else text}

    def evidence(text):
        if not rich:
            return _hash(text)
        # The exact simple authored paragraph is independently encoded
        # with the installed TL SDK, not copied from the observed event.
        from telethon import types
        block = types.PageBlockParagraph(types.TextPlain(text))
        return {"block_types": ["PageBlockParagraph"],
                "blocks_sha256": [sha256(bytes(block)).hexdigest()],
                "rtl": False, "partial": False, "has_embedded_media": False}

    first_text = challenge + ":first"
    second_text = challenge + ":second"
    final_text = challenge + ":final"
    final_expected = evidence(final_text) if rich else final_text
    match = {"kind": "typing", "participant_id": bot, "action": action,
             "persistent_message": False, "can_stop": True}
    steps = [
        _step("before", "checkpoint", scope=scope, phase="setup"),
        _step("actor", "bot_actor_identity", scope=scope, phase="setup"),
        _assert("same_bot", _result("actor", "bot_id"), bot, phase="setup"),
        _step("history_before", "history", {"limit": 5}, scope=scope, phase="setup"),
        _step("draft_first", "bot_actor_draft_send", {"chat_id": uid, "draft_id": draft_id,
              "can_stop": True, "keep_on_stop": False, **content(first_text)}, scope=scope),
        _assert("first_not_persisted", _result("draft_first", "persisted_message"), False),
        _wait("first_action", scope, cursor, seconds,
              {**match, evidence_field: evidence(first_text), "keep_on_stop": False},
              predicate={"op": "type", "path": ["native_draft_id"], "value": "string"}),
        _step("draft_second", "bot_actor_draft_send", {"chat_id": uid, "draft_id": draft_id,
              "can_stop": True, "keep_on_stop": True, **content(second_text)}, scope=scope),
        _assert("second_not_persisted", _result("draft_second", "persisted_message"), False),
        _wait("second_action", scope, _result("first_action", "seq"), seconds,
              {**match, evidence_field: evidence(second_text), "keep_on_stop": True,
               "native_draft_id": _result("first_action", "native_draft_id")}),
        _step("history_drafts", "history", {"limit": 5}, scope=scope),
        _assert("draft_history_unchanged", _result("history_drafts"), _result("history_before")),
        _step("final_message", "bot_actor_rich_send" if rich else "bot_actor_send",
              {"chat_id": uid, **content(final_text)}, scope=scope),
        _wait("final_event", scope, cursor, seconds,
              {"kind": "message", "outgoing": False, final_field: final_expected}),
        _step("final_history", "history", {"limit": 1}, scope=scope),
        _assert("persisted_id", _result("final_history", 0, "message_id"), _result("final_event", "message_id")),
        _assert("persisted_content", _result("final_history", 0, final_field), final_expected),
        _step("cleanup_final", "bot_actor_delete", {"chat_id": uid,
              "message_id": _result("final_message", "message_id")}, scope=scope,
              phase="teardown", when="final_message"),
        _step("history_after", "history", {"limit": 5}, scope=scope, phase="teardown"),
        _assert("history_restored", _result("history_after"), _result("history_before"), phase="teardown"),
    ]
    return {"run_id": run_id, "steps": steps}
