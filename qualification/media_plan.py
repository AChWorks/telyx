# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Deterministic native media qualification plans; no network or file I/O."""
from base64 import b64encode
from hashlib import sha256

from hosted_plan import reference as ref


def _result(step, *path):
    return ref(step, "result", *path)


def _hash(data):
    return sha256(data).hexdigest()


def _upload(filename, data):
    return {"filename": filename, "content_base64": b64encode(data).decode("ascii")}


class _MediaPlan:
    """Build steps for the existing scenario executor, not a second runner."""

    def __init__(self, scope, run_id, seconds):
        self.scope, self.run_id, self.seconds = scope, run_id, seconds
        self.challenge = "telyx-media:" + _hash(run_id.encode())[:32]
        self.steps = []
        self.uid = _result("before", "user_id")
        self.bot = _result("before", "bot_id")
        self.cursor = _result("before", "cursor")
        self.step("initial_queue", "bot_actor_updates_peek", phase="setup")
        self.step("before", "checkpoint", phase="setup")
        self.step("actor", "bot_actor_identity", phase="setup")
        self.equal("same_actor", _result("actor", "bot_id"), self.bot, phase="setup")
        self.step("history_before", "history", {"limit": 5}, phase="setup")

    def step(self, name, action, args=None, *, phase="main", when=None):
        row = {"id": name, "action": action, "args": args or {}}
        if action != "assert":
            row["scope"] = self.scope
        if phase != "main":
            row["phase"] = phase
        if when is not None:
            row["when"] = {"actual": ref(when, "ok"), "equals": True}
        self.steps.append(row)

    def equal(self, name, actual, expected, **options):
        self.step(name, "assert", {"actual": actual, "equals": expected}, **options)

    def predicate(self, name, actual, predicate, **options):
        self.step(name, "assert", {"actual": actual, "predicate": predicate}, **options)

    def distinct(self, name, actual, expected):
        self.predicate(name, actual, {"op": "not", "condition": {
            "op": "equals", "path": [], "value": expected}})

    def wait(self, name, match, *, after=None, media_kind=None):
        args = {"after": self.cursor if after is None else after,
                "timeout_seconds": self.seconds,
                "match": {"outgoing": False, **match}}
        # Private-bot events omit sender_id; wait_event verifies the exact
        # enrolled scope identity before matching the observed payload.
        if media_kind is not None:
            args["predicate"] = {"op": "equals", "path": ["media", "kind"], "value": media_kind}
        self.step(name, "wait_event", args)

    def download(self, name, message_id, *, content=None, component=None):
        args = {"message_id": message_id}
        if component is not None:
            args["live_photo_component"] = component
        self.step(name, "download_media", args)
        self.equal(name + "_identity", _result(name, "message_id"), message_id)
        if component is not None:
            self.equal(name + "_component", _result(name, "live_photo_component"), component)
        if content is not None:
            self.equal(name + "_hash", _result(name, "content_sha256"), _hash(content))
            self.equal(name + "_size", _result(name, "content_size"), len(content))
        else:
            self.predicate(name + "_nonempty", _result(name, "content_size"),
                           {"op": "gt", "path": [], "value": 0})

    def delete(self, name, bot_message_id, when):
        self.step(name, "bot_actor_delete", {"chat_id": self.uid, "message_id": bot_message_id},
                  phase="teardown", when=when)

    def finish(self):
        self.step("history_after", "history", {"limit": 5}, phase="teardown")
        self.equal("history_restored", _result("history_after"), _result("history_before"), phase="teardown")
        self.step("final_queue", "bot_actor_updates_peek", phase="teardown")
        self.equal("queue_preserved", _result("final_queue", "updates"),
                   _result("initial_queue", "updates"), phase="teardown")
        return {"run_id": self.run_id, "steps": self.steps}


def album_plan(scope, run_id, seconds):
    """Two exact documents, native album, edit one item, independent byte readback."""
    p = _MediaPlan(scope, run_id, seconds)
    captions = [p.challenge + suffix for suffix in (":first", ":second", ":replacement")]
    contents = [(caption + "\nTelyx synthetic file.").encode() for caption in captions]
    files = [{**_upload(f"fixture-{i}.bin", content), "caption": caption,
              "expected_kind": "document"} for i, (caption, content) in enumerate(zip(captions, contents))]
    p.step("album", "bot_actor_send_album", {"chat_id": p.uid,
           "files": [{**item, "media_kind": "document"} for item in files[:2]]})
    p.equal("complete_album", _result("album", "complete"), True)
    for i, caption in enumerate(captions[:2]):
        p.wait(f"received_{i}", {"kind": "message", "text": caption}, media_kind="document")
    first, second = (_result(f"received_{i}", "message_id") for i in range(2))
    group = _result("received_0", "grouped_id")
    p.predicate("native_group", group, {"op": "type", "path": [], "value": "integer"})
    p.equal("same_native_group", _result("received_1", "grouped_id"), group)
    p.predicate("recipient_order", second, {"op": "gt", "path": [], "value": first})
    p.step("album_history", "history", {"limit": 2})
    p.equal("history_first", _result("album_history", 1, "message_id"), first)
    p.equal("history_second", _result("album_history", 0, "message_id"), second)
    p.equal("history_first_group", _result("album_history", 1, "grouped_id"), group)
    p.equal("history_second_group", _result("album_history", 0, "grouped_id"), group)
    p.download("first_bytes", first, content=contents[0])
    p.download("second_bytes", second, content=contents[1])
    # Use the bot-side ID for mutation, recipient-side ID for observation.
    bot_first = _result("album", "message_ids", 0)
    p.step("replace", "bot_actor_edit_media", {"chat_id": p.uid, "message_id": bot_first,
           "media_kind": "document", "media": files[2]})
    p.equal("same_bot_message", _result("replace", "message_id"), bot_first)
    p.wait("edited", {"kind": "edit", "message_id": first, "text": captions[2], "grouped_id": group},
           after=_result("received_0", "seq"), media_kind="document")
    p.download("replacement_bytes", first, content=contents[2])
    p.download("unchanged_bytes", second, content=contents[1])
    p.step("edited_history", "history", {"limit": 2})
    p.equal("edited_first", _result("edited_history", 1, "message_id"), first)
    p.equal("edited_caption", _result("edited_history", 1, "text"), captions[2])
    p.equal("unchanged_second", _result("edited_history", 0), _result("album_history", 0))
    p.delete("delete_first", bot_first, "album")
    p.delete("delete_second", _result("album", "message_ids", 1), "album")
    return p.finish()


def live_photo_plan(scope, run_id, seconds, photo, video, replacement_photo, replacement_video):
    """Native static/motion delivery and replacement; Telegram may transform bytes."""
    p = _MediaPlan(scope, run_id, seconds)
    def media(still, motion, suffix):
        return {"chat_id": p.uid, "caption": p.challenge + suffix,
                "photo": {"upload": _upload("still.jpg", still)},
                "video": {"upload": _upload("motion.mp4", motion)}}
    p.step("send", "bot_actor_live_photo_send", media(photo, video, ":initial"))
    p.wait("received", {"kind": "message", "text": p.challenge + ":initial"}, media_kind="live_photo")
    mid = _result("received", "message_id")
    p.step("initial_history", "history", {"limit": 1})
    p.equal("initial_message", _result("initial_history", 0, "message_id"), mid)
    p.equal("initial_media", _result("initial_history", 0, "media"), _result("received", "media"))
    for component in ("photo", "video"):
        p.download("initial_" + component, mid, component=component)
    p.distinct("initial_components", _result("initial_photo", "content_sha256"),
               _result("initial_video", "content_sha256"))
    bot_mid = _result("send", "message_id")
    p.step("replace", "bot_actor_live_photo_edit",
           {**media(replacement_photo, replacement_video, ":replacement"), "message_id": bot_mid})
    p.equal("same_bot_message", _result("replace", "message_id"), bot_mid)
    p.wait("edited", {"kind": "edit", "message_id": mid, "text": p.challenge + ":replacement"},
           after=_result("received", "seq"), media_kind="live_photo")
    p.distinct("changed_photo_id", _result("edited", "media", "photo_id"), _result("received", "media", "photo_id"))
    p.distinct("changed_video_id", _result("edited", "media", "video", "document_id"),
               _result("received", "media", "video", "document_id"))
    for component in ("photo", "video"):
        name = "replacement_" + component
        p.download(name, mid, component=component)
        p.distinct(name + "_changed", _result(name, "content_sha256"),
                   _result("initial_" + component, "content_sha256"))
    p.step("edited_history", "history", {"limit": 1})
    p.equal("edited_message", _result("edited_history", 0, "message_id"), mid)
    p.equal("edited_media", _result("edited_history", 0, "media"), _result("edited", "media"))
    p.delete("delete", bot_mid, "send")
    return p.finish()


def round_video_plan(scope, run_id, seconds, video):
    """Correlate a captionless round video via a fresh independently observed reply."""
    p = _MediaPlan(scope, run_id, seconds)
    p.step("anchor", "bot_actor_send", {"chat_id": p.uid, "text": p.challenge + ":anchor"})
    p.wait("anchor_seen", {"kind": "message", "text": p.challenge + ":anchor"})
    p.step("send", "bot_actor_send_media", {"chat_id": p.uid, "media_kind": "video_note",
           "reply_to": _result("anchor", "message_id"),
           "media": {**_upload("round.mp4", video), "expected_kind": "video_note"}})
    p.wait("received", {"kind": "message", "reply_to": _result("anchor_seen", "message_id")},
           after=_result("anchor_seen", "seq"), media_kind="video_note")
    mid = _result("received", "message_id")
    p.download("round_video", mid)
    p.step("history", "history", {"limit": 2})
    p.equal("recipient_message", _result("history", 0, "message_id"), mid)
    p.equal("recipient_media", _result("history", 0, "media"), _result("received", "media"))
    p.equal("recipient_reply", _result("history", 0, "reply_to"), _result("anchor_seen", "message_id"))
    p.delete("delete_note", _result("send", "message_id"), "send")
    p.delete("delete_anchor", _result("anchor", "message_id"), "anchor")
    return p.finish()
