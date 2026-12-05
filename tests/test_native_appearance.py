# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact native appearance effects, authorization and replay through Core."""
import asyncio
import copy
import json
import logging
import unittest
from datetime import datetime, timezone

from telethon import TelegramClient, errors, functions, types, utils
from telethon.sessions import MemorySession
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from telyx.config import AccountAccess, RetentionConfig
from telyx.models import CORE_METHODS, WallpaperSettings
from telyx.peers import peer_id
from telyx.surface import PUBLIC_METHODS, method_schema
from telyx.scenario import SCENARIO_ACTIONS, ExpectedFailure
from telyx.retention import plan_journal
from telyx.native_appearance import APPEARANCE_SUBMISSION_STAGE, patched_settings, settings_projection
import fixture_peers as ctx

ACCOUNT = {"network": "main", "account": "alice"}
STAMP = datetime(2026, 12, 5, tzinfo=timezone.utc)


def wallpaper(id, slug, settings=None):
    return types.WallPaper(id, 55501234, slug,
        types.Document(id, 55505678, b"private-file-reference", STAMP, "image/jpeg", 12, 2, []),
        settings=settings)


def theme(id, slug, emoticon=None, settings=None):
    return types.Theme(id, 55509876, slug, "Fixture " + slug, emoticon=emoticon, settings=settings)


class NativeAppearanceTests(ctx.ContextFixture, unittest.IsolatedAsyncioTestCase):
    async def call(self, method, **args):
        return await self.core.dispatch(method, {**ACCOUNT, **args})

    def grant(self, mode="full_management", **kwargs):
        self.core.accounts["alice"].ai_access = AccountAccess(mode=mode, **kwargs)

    def fixture(self):
        self.grant()
        self.client._no_updates = False
        first = theme(1, "first")
        second = theme(2, "second")
        first_wp = wallpaper(11, "first-wallpaper", types.WallPaperSettings(blur=True))
        second_wp = wallpaper(12, "second-wallpaper")
        variant = types.ThemeSettings(types.BaseThemeDay(), 0x123456,
            wallpaper=types.WallPaperNoFile(51, settings=types.WallPaperSettings(
                background_color=0x123456, emoticon="🌈")))
        state = {"sensitive": False, "can_change": False,
                 "themes": {1: first}, "wallpapers": {11: first_wp},
                 "available_themes": {"second": second, "first": first},
                 "available_wallpapers": {"first-wallpaper": first_wp, "second-wallpaper": second_wp},
                 "chat_themes": [theme(3, "chat", "🌈", [variant])],
                 "peer_themes": {}, "peer_wallpapers": {}, "override": False,
                 "fault": None, "formats": []}
        calls, writes = [], []

        def ack():
            return types.Updates([], [], [], STAMP, 0)

        async def native(req):
            calls.append(req)
            bytes(req)
            fault = state["fault"]
            if isinstance(req, functions.account.GetContentSettingsRequest):
                if not writes:
                    if fault == "pre_read_rejected":
                        raise errors.FloodWaitError(req, capture=3)
                    if fault == "pre_read_unavailable":
                        raise ConnectionError("private-fixture-diagnostic")
                    if fault == "pre_read_cancelled":
                        raise asyncio.CancelledError()
                    if fault == "invalid_snapshot":
                        return types.account.WallPapersNotModified()
                if writes and fault == "readback":
                    raise ConnectionError()
                return types.account.ContentSettings(sensitive_enabled=state["sensitive"], sensitive_can_change=state["can_change"])
            if isinstance(req, functions.account.GetThemesRequest):
                state["formats"].append(req.format)
                return types.account.Themes(42, copy.deepcopy(list(state["themes"].values())))
            if isinstance(req, functions.account.GetChatThemesRequest):
                return types.account.Themes(42, copy.deepcopy(state["chat_themes"]))
            if isinstance(req, functions.account.GetWallPapersRequest):
                if fault == "unavailable_inventory":
                    return types.account.WallPapersNotModified()
                return types.account.WallPapers(42, copy.deepcopy(list(state["wallpapers"].values())))
            if isinstance(req, functions.account.GetThemeRequest):
                state["formats"].append(req.format)
                return copy.deepcopy(state["available_themes"][req.theme.slug])
            if isinstance(req, functions.account.GetWallPaperRequest):
                return copy.deepcopy(state["available_wallpapers"][req.wallpaper.slug])
            if isinstance(req, functions.users.GetFullUserRequest):
                if fault == "pre_read_rejected":
                    raise errors.FloodWaitError(req, capture=3)
                mid = peer_id(req.id)
                if writes and fault == "readback":
                    raise ConnectionError()
                full = types.UserFull(mid, types.PeerSettings(), types.PeerNotifySettings(), 0,
                    theme=state["peer_themes"].get(mid), wallpaper=state["peer_wallpapers"].get(mid),
                    wallpaper_overridden=state["override"])
                if fault == "wrong_identity":
                    full.id = 1234
                return types.users.UserFull(full, [], [copy.deepcopy(ctx.HUMAN)])
            if isinstance(req, functions.channels.GetFullChannelRequest):
                mid = peer_id(req.channel)
                entity = ctx.SUPERGROUP if mid == peer_id(ctx.SUPERGROUP) else ctx.CHANNEL
                full = types.ChannelFull(entity.id, "", 0, 0, 0, types.PhotoEmpty(0),
                    types.PeerNotifySettings(), [], 0,
                    theme_emoticon=getattr(state["peer_themes"].get(mid), "emoticon", None),
                    wallpaper=state["peer_wallpapers"].get(mid))
                return types.messages.ChatFull(full, [copy.deepcopy(entity)], [])
            if isinstance(req, functions.messages.GetFullChatRequest):
                full = types.ChatFull(ctx.GROUP.id, "", types.ChatParticipantsForbidden(ctx.GROUP.id),
                                      types.PeerNotifySettings(),
                                      theme_emoticon=getattr(state["peer_themes"].get(peer_id(ctx.GROUP)), "emoticon", None))
                return types.messages.ChatFull(full, [copy.deepcopy(ctx.GROUP)], [])

            writes.append(req)
            if fault == "rejected":
                if isinstance(req, functions.account.SetContentSettingsRequest):
                    raise errors.SensitiveChangeForbiddenError(req)
                if isinstance(req, functions.messages.SetChatThemeRequest):
                    raise errors.EmojiInvalidError(req)
                raise errors.WallpaperInvalidError(req)
            if fault == "unknown":
                raise ConnectionError("private-fixture-diagnostic")
            if fault == "write_cancelled":
                raise asyncio.CancelledError()
            apply = fault != "unchanged"
            if isinstance(req, functions.account.SetContentSettingsRequest):
                if apply:
                    state["sensitive"] = bool(req.sensitive_enabled)
                return fault != "ack"
            if isinstance(req, functions.account.SaveThemeRequest):
                if apply:
                    if req.unsave:
                        state["themes"].pop(req.theme.id, None)
                    else:
                        native_theme = next(t for t in state["available_themes"].values() if t.id == req.theme.id)
                        state["themes"][native_theme.id] = native_theme
                return fault != "ack"
            if isinstance(req, functions.account.SaveWallPaperRequest):
                if apply:
                    if req.unsave:
                        state["wallpapers"].pop(req.wallpaper.id, None)
                    else:
                        item = copy.deepcopy(next(t for t in state["available_wallpapers"].values() if t.id == req.wallpaper.id))
                        item.settings = req.settings
                        state["wallpapers"][item.id] = item
                return fault != "ack"
            if isinstance(req, functions.messages.SetChatThemeRequest):
                if apply:
                    state["peer_themes"][peer_id(req.peer)] = (types.ChatTheme(req.theme.emoticon)
                        if isinstance(req.theme, types.InputChatTheme) else None)
                return True if fault == "ack" else ack()
            if isinstance(req, functions.messages.SetChatWallPaperRequest):
                if apply:
                    mid = peer_id(req.peer)
                    if req.revert:
                        state["override"] = False
                        state["peer_wallpapers"][mid] = first_wp
                    elif req.wallpaper is None:
                        state["peer_wallpapers"][mid] = None
                    elif isinstance(req.wallpaper, types.InputWallPaperNoFile):
                        state["peer_wallpapers"][mid] = types.WallPaperNoFile(
                            req.wallpaper.id or 222, settings=req.settings)
                    else:
                        item = copy.deepcopy(next(t for t in state["available_wallpapers"].values() if t.id == req.wallpaper.id))
                        item.settings = req.settings
                        state["peer_wallpapers"][mid] = item
                return True if fault == "ack" else ack()
            raise AssertionError(type(req))

        self.client.side_effect = native
        return state, calls, writes

    async def test_content_policy_provider_owns_eligibility_and_replay(self):
        state, calls, writes = self.fixture()
        before = await self.call("account_content_policy_read")
        self.assertFalse(before["result"]["sensitive_can_change"])
        args = {"operation_id": "content", "sensitive_enabled": True}
        result = await self.call("account_content_policy_set", **args)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["result"]["sensitive_enabled"])
        self.assertEqual(await self.call("account_content_policy_set", **args), result)
        same = await self.call("account_content_policy_set", **{**args, "operation_id": "same"})
        self.assertEqual(same["result"]["transition"], "already_in_requested_state")
        self.assertEqual(len(writes), 1)
        result = await self.call("account_content_policy_set", operation_id="restore", sensitive_enabled=False)
        self.assertTrue(result["ok"], result)
        self.assertFalse(state["sensitive"])

    async def test_content_faults_and_no_false_success(self):
        for fault in ("rejected", "unknown", "unchanged", "ack", "readback"):
            state, _, writes = self.fixture()
            state["fault"] = fault
            args = {"operation_id": "fault-" + fault, "sensitive_enabled": True}
            result = await self.call("account_content_policy_set", **args)
            self.assertEqual(result["outcome"], "provider_rejected" if fault == "rejected" else "outcome_unknown", result)
            self.assertEqual(await self.call("account_content_policy_set", **args), result)
            self.assertEqual(len(writes), 1)
            self.assertEqual(result["progress"]["stage"],
                             "native_appearance_ack" if fault in ("unchanged", "readback") else APPEARANCE_SUBMISSION_STAGE)
            self.assertNotIn("private-fixture-diagnostic", str(result))
            if fault in ("unchanged", "readback"):
                self.assertEqual(result["progress"]["requested"], {"sensitive_enabled": True})
                self.assertFalse(result["progress"]["prior"]["sensitive_enabled"])

    async def test_cloud_theme_save_remove_and_native_format(self):
        state, _, writes = self.fixture()
        fmt = "arbitrary-provider-format"
        initial = await self.call("account_themes_list", format=fmt)
        self.assertEqual([r["id"] for r in initial["result"]["themes"]], [1])
        r = await self.call("account_theme_set", format=fmt, theme={"slug": "second"}, saved=True, operation_id="theme-save")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["id"], 2)
        self.assertEqual(set(state["themes"]), {1, 2})
        r = await self.call("account_theme_set", format=fmt, theme={"id": 2}, saved=False, operation_id="theme-remove")
        self.assertTrue(r["ok"], r)
        self.assertEqual(set(state["themes"]), {1})
        self.assertEqual(len(writes), 2)
        self.assertEqual(set(state["formats"]), {fmt})
        self.assertNotIn("55509876", str(initial))

    async def test_wallpaper_cloud_patch_exact_and_no_private_references(self):
        state, _, writes = self.fixture()
        initial = await self.call("account_wallpapers_list")
        self.assertTrue(initial["ok"], initial)
        self.assertNotIn("private-file-reference", str(initial))
        self.assertNotIn("55501234", str(initial))
        r = await self.call("account_wallpaper_set", wallpaper={"id": 11}, saved=True,
                            settings={"motion": True}, operation_id="wall-patch")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["wallpaper"]["settings"], {"blur": True, "motion": True})
        r = await self.call("account_wallpaper_set", wallpaper={"slug": "second-wallpaper"}, saved=True,
                            operation_id="wall-save")
        self.assertTrue(r["ok"], r)
        r = await self.call("account_wallpaper_set", wallpaper={"id": 12}, saved=False, operation_id="wall-remove")
        self.assertTrue(r["ok"], r)
        self.assertEqual(set(state["wallpapers"]), {11})
        self.assertEqual(len(writes), 3)
        self.assertTrue(state["wallpapers"][11].settings.blur)

    async def test_dialog_theme_catalog_and_exact_peer(self):
        state, _, writes = self.fixture()
        catalog = await self.call("chat_themes_list")
        self.assertEqual(catalog["result"]["themes"][0]["settings"][0]["wallpaper"]["id"], 51)
        for target, mid in (("human", ctx.HUMAN.id), ("group", peer_id(ctx.GROUP)),
                            ("supergroup", peer_id(ctx.SUPERGROUP)), ("channel", peer_id(ctx.CHANNEL))):
            before = await self.call("dialog_appearance_read", target=target)
            self.assertEqual(before["result"]["marked_id"], mid)
            self.assertEqual(before["result"]["theme"], {"kind": "default"})
            args = {"target": target, "emoticon": "🌈", "operation_id": target + "-set"}
            r = await self.call("dialog_theme_set", **args)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["result"]["theme"], {"kind": "emoji", "emoticon": "🌈"})
            self.assertEqual(await self.call("dialog_theme_set", **args), r)
            r = await self.call("dialog_theme_set", target=target, emoticon=None, operation_id=target+"-clear")
            self.assertTrue(r["ok"], r)
            self.assertIsNone(state["peer_themes"][mid])
        self.assertEqual(len(writes), 8)

    async def test_dialog_wallpaper_fill_inventory_catalog_and_override(self):
        state, _, writes = self.fixture()
        r = await self.call("dialog_wallpaper_set", target="human", action="set", wallpaper={"id": 0},
            settings={"background_color": 0x112233}, operation_id="fill")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["wallpaper"]["settings"], {"background_color": 0x112233})
        r = await self.call("dialog_wallpaper_set", target="human", action="set", wallpaper={"id": 11},
                            operation_id="saved")
        self.assertTrue(r["ok"], r)
        r = await self.call("dialog_wallpaper_set", target="channel", action="set", wallpaper={"id": 51},
                            operation_id="theme-wallpaper")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["wallpaper"]["id"], 51)
        r = await self.call("dialog_wallpaper_set", target="human", action="clear", operation_id="clear")
        self.assertTrue(r["ok"], r)
        state["override"] = True
        r = await self.call("dialog_wallpaper_set", target="human", action="revert", operation_id="revert")
        self.assertTrue(r["ok"], r)
        self.assertFalse(r["result"]["wallpaper_overridden"])
        self.assertEqual(r["result"]["wallpaper"]["id"], 11)
        self.assertEqual(len(writes), 5)

    async def test_exact_authority_shape_and_unconfirmed_peer(self):
        state, calls, writes = self.fixture()
        self.grant("read_only")
        r = await self.call("account_content_policy_set", sensitive_enabled=True, operation_id="read-only")
        self.assertFalse(r["ok"], r)
        self.assertFalse(writes)
        self.grant("custom_access", methods=["dialog_theme_set"], peer_ids=[ctx.HUMAN.id])
        r = await self.call("dialog_theme_set", target="channel", emoticon="🌈", operation_id="wrong-peer")
        self.assertFalse(r["ok"], r)
        self.assertFalse(writes)
        self.grant()
        for extra in ({"theme": {"id": 1, "slug": "first"}}, {"theme": {}}, {"theme": {"id": 2**63}}):
            r = await self.call("account_theme_set", format="fixture", saved=True, operation_id="bad", **extra)
            self.assertEqual(r["error"]["kind"], "invalid_request", r)
        r = await self.call("account_content_policy_set", sensitive_enabled=1, operation_id="bad-bool")
        self.assertEqual(r["error"]["kind"], "invalid_request", r)
        state["fault"] = "wrong_identity"
        r = await self.call("dialog_theme_set", target="human", emoticon="🌈", operation_id="bad-identity")
        self.assertEqual(r["outcome"], "not_submitted", r)
        self.assertEqual(r["error"]["stage"], "operation_prepare")
        self.assertIs(r["error"]["effect_dispatched"], False)
        self.assertFalse(writes)
        self.assertNotIn("private-file-reference", str(r))

    async def test_noop_unknown_inventory_and_native_rejections(self):
        state, calls, writes = self.fixture()
        r = await self.call("account_theme_set", format="fixture", theme={"id": 999}, saved=False,
                            operation_id="absent")
        self.assertTrue(r["ok"], r)
        self.assertFalse(writes)
        state["fault"] = "unavailable_inventory"
        r = await self.call("account_wallpaper_set", wallpaper={"id": 11}, saved=False, operation_id="unavailable")
        self.assertEqual(r["outcome"], "not_submitted", r)
        self.assertEqual(r["error"]["kind"], "appearance_inventory_unavailable")
        self.assertFalse(writes)
        state["fault"] = "rejected"
        r = await self.call("dialog_theme_set", target="human", emoticon="🌈", operation_id="bad-emoji")
        self.assertEqual(r["outcome"], "provider_rejected", r)
        r = await self.call("dialog_wallpaper_set", target="human", action="set", wallpaper={"id": 0},
                            settings={"background_color": 1}, operation_id="bad-wallpaper")
        self.assertEqual(r["outcome"], "provider_rejected", r)

    def test_native_gradient_encoding_and_explicit_presence(self):
        # Exercise the real SDK serializer, including integer zero rather than
        # false, and preserve unrelated native flag/value settings.
        base = types.WallPaperSettings(blur=True, intensity=0, background_color=0)
        def apply(native, patch, expected):
            value = patched_settings(native, WallpaperSettings.model_validate(patch))
            bytes(value)
            self.assertEqual(settings_projection(value), expected)
            return value
        common = {"blur": True, "intensity": 0, "background_color": 0}
        apply(base, {}, common)
        gradient = apply(base, {"second_background_color": 0}, {
            **common, "second_background_color": 0, "rotation": 0})
        rotated = apply(gradient, {"rotation": 90}, {
            **common, "second_background_color": 0, "rotation": 90})
        apply(rotated, {"second_background_color": 12}, {
            **common, "second_background_color": 12, "rotation": 90})
        apply(rotated, {"second_background_color": None}, common)
        apply(rotated, {"rotation": None}, common)
        apply(rotated, {"second_background_color": None, "rotation": None}, common)
        apply(rotated, {"rotation": 0, "third_background_color": 23,
                        "fourth_background_color": 0}, {
            **common, "second_background_color": 0, "rotation": 0,
            "third_background_color": 23, "fourth_background_color": 0})
        self.assertEqual(WallpaperSettings().model_dump(), {})
        self.assertEqual(WallpaperSettings(rotation=None).model_dump(), {"rotation": None})

    async def test_gradient_cloud_dialog_and_corrected_input_replay(self):
        state, calls, writes = self.fixture()
        cloud = {"wallpaper": {"id": 11}, "saved": True}
        r = await self.call("account_wallpaper_set", **cloud,
            operation_id="gradient-cloud", settings={"background_color": 0, "second_background_color": 8})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["wallpaper"]["settings"],
            {"blur": True, "background_color": 0, "second_background_color": 8, "rotation": 0})
        r = await self.call("account_wallpaper_set", **cloud,
            operation_id="gradient-rotate", settings={"rotation": 135})
        self.assertTrue(r["ok"], r)
        r = await self.call("account_wallpaper_set", **cloud,
            operation_id="gradient-preserve", settings={"second_background_color": 10})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["wallpaper"]["settings"]["rotation"], 135)
        # A patch omitting rotation differs from one explicitly clearing it.
        conflict = await self.call("account_wallpaper_set", **cloud,
            operation_id="gradient-preserve", settings={"second_background_color": 10, "rotation": None})
        self.assertEqual(conflict["error"]["kind"], "operation_identity_conflict")
        self.assertEqual(len(writes), 3)
        r = await self.call("account_wallpaper_set", **cloud,
            operation_id="gradient-clear", settings={"second_background_color": None})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["wallpaper"]["settings"], {"blur": True, "background_color": 0})
        self.assertEqual(await self.call("account_wallpaper_set", **cloud,
            operation_id="gradient-clear", settings={"second_background_color": None}), r)
        self.assertEqual(len(writes), 4)

        dialog = {"target": "human", "action": "set", "wallpaper": {"id": 0}}
        for i, invalid in enumerate((
                {"second_background_color": 7, "rotation": None},
                {"second_background_color": None, "rotation": 0},
                {"rotation": 90})):
            args = {**dialog, "operation_id": f"gradient-invalid-{i}", "settings": invalid}
            r = await self.call("dialog_wallpaper_set", **args)
            self.assertEqual(r["outcome"], "not_submitted", r)
            self.assertEqual(r["error"]["kind"], "wallpaper_gradient_fields_incompatible")
            self.assertIs(r["error"]["effect_dispatched"], False)
            self.assertEqual(await self.call("dialog_wallpaper_set", **args), r)
        r = await self.call("account_wallpaper_set", **cloud,
            operation_id="gradient-cloud-invalid", settings={"second_background_color": None, "rotation": 90})
        self.assertEqual(r["outcome"], "not_submitted", r)
        self.assertEqual(len(writes), 4)
        conflict = await self.call("dialog_wallpaper_set", **dialog, operation_id="gradient-invalid-0",
                                    settings={"background_color": 0, "second_background_color": 7})
        self.assertEqual(conflict["error"]["kind"], "operation_identity_conflict")
        r = await self.call("dialog_wallpaper_set", **dialog, operation_id="gradient-corrected",
            settings={"background_color": 0, "second_background_color": 7,
                      "third_background_color": 8, "fourth_background_color": 9})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"]["wallpaper"]["settings"], {
            "background_color": 0, "second_background_color": 7,
            "third_background_color": 8, "fourth_background_color": 9, "rotation": 0})
        self.assertEqual(len(writes), 5)
        # Only actual valid requests reached the native sender, not merely
        # the fixture's later write counter.
        senders = [x for x in calls if isinstance(x, (
            functions.account.SaveWallPaperRequest, functions.messages.SetChatWallPaperRequest))]
        self.assertEqual(senders, writes)

    async def test_reference_and_serialization_failures_are_durable_non_submission(self):
        state, calls, writes = self.fixture()
        account = {"format": "fixture", "saved": True}
        cases = [
            ("account_theme_set", {**account, "theme": {"id": 999}}, "appearance_reference_unavailable"),
            ("dialog_wallpaper_set", {"target": "human", "action": "set", "wallpaper": {"id": 999}}, "wallpaper_reference_unavailable"),
        ]
        # Two distinct rows for the same native identity cannot resolve a
        # unique reference. No native mutation is sent in either case.
        state["themes"][3] = copy.deepcopy(state["themes"][1])
        cases.append(("account_theme_set", {**account, "theme": {"id": 1}}, "appearance_selector_ambiguous"))
        # A corrupted snapshot can construct a native request in Python but
        # cannot pack the signed native ID/access hash. No raw field appears
        # in diagnostics and the SDK write sender is never entered.
        state["available_themes"]["second"].access_hash = 2**63
        cases.append(("account_theme_set", {**account, "theme": {"slug": "second"}},
                      "appearance_request_unrepresentable"))
        for i, (method, fields, kind) in enumerate(cases):
            args = {**fields, "operation_id": f"preparation-{i}"}
            with self.assertLogs("telyx.diagnostics", level="WARNING") as logs:
                result = await self.call(method, **args)
            self.assertEqual(result["outcome"], "not_submitted", result)
            self.assertEqual(result["error"]["kind"], kind)
            self.assertNotIn(str(2**63), " ".join(logs.output))
            self.assertNotIn("private-file-reference", " ".join(logs.output))
            self.assertEqual(result["error"]["stage"], "operation_prepare")
            self.assertIs(result["error"]["effect_dispatched"], False)
            self.assertNotIn(str(2**63), json.dumps(result))
            self.assertNotIn("private-file-reference", str(result))
            self.assertNotIn("progress", result)
            lookup = "operation" if "target" in fields else "account_operation"
            lookup_args = {"target": fields["target"]} if "target" in fields else {}
            self.assertEqual(await self.call(lookup, **lookup_args, operation_id=args["operation_id"]), result)
            count = len(calls)
            self.assertEqual(await self.call(method, **args), result)
            self.assertEqual(len(calls), count)
            self.assertTrue(ExpectedFailure(kind=kind).matches(result))
        self.assertFalse(writes)
        self.assertFalse(any(isinstance(x, (functions.account.SaveThemeRequest,
                       functions.messages.SetChatWallPaperRequest)) for x in calls))

    async def test_preliminary_provider_read_failures_and_cancelled_write(self):
        cases = (
            ("pre_read_rejected", "provider_read_rejected"),
            ("pre_read_unavailable", "appearance_preparation_unavailable"),
            ("invalid_snapshot", "content_policy_snapshot_unavailable"),
            ("pre_read_cancelled", "appearance_preparation_interrupted"),
            ("write_cancelled", "interrupted_operation"),
        )
        for fault, kind in cases:
            state, calls, writes = self.fixture()
            state["fault"] = fault
            args = {"operation_id": fault, "sensitive_enabled": True}
            if fault.endswith("cancelled"):
                with self.assertRaises(asyncio.CancelledError):
                    await self.call("account_content_policy_set", **args)
                result = await self.call("account_operation", operation_id=fault)
            else:
                result = await self.call("account_content_policy_set", **args)
            started = fault == "write_cancelled"
            self.assertEqual(result["outcome"], "outcome_unknown" if started else "not_submitted", result)
            self.assertEqual(result["error"]["kind"], kind)
            self.assertEqual(len(writes), int(started))
            self.assertEqual(sum(isinstance(x, functions.account.SetContentSettingsRequest) for x in calls), int(started))
            if started:
                self.assertEqual(result["progress"]["stage"], APPEARANCE_SUBMISSION_STAGE)
                self.assertFalse(ExpectedFailure(kind=kind).matches(result))
            else:
                self.assertEqual(result["error"]["stage"], "operation_prepare")
                self.assertIs(result["error"]["effect_dispatched"], False)
                self.assertNotIn("progress", result)
            if fault == "pre_read_rejected":
                self.assertEqual(result["error"]["provider_request"], "GetContentSettingsRequest")
                self.assertEqual(result["error"]["provider_error"], "FloodWaitError")
                self.assertEqual(result["error"]["retry_after"], 3)
            self.assertNotIn("private-fixture-diagnostic", str(result))
            count = len(calls)
            self.assertEqual(await self.call("account_content_policy_set", **args), result)
            self.assertEqual(len(calls), count)

    async def test_dialog_preliminary_rejection_and_later_correction(self):
        from telyx.operator import Operator
        from telyx.local_api import verify_response
        state, calls, writes = self.fixture()
        state["fault"] = "pre_read_rejected"
        args = {"target": "human", "emoticon": "rainbow", "operation_id": "dialog-flood"}
        r = await self.call("dialog_theme_set", **args)
        self.assertEqual(r["outcome"], "not_submitted", r)
        self.assertEqual(r["error"]["kind"], "provider_read_rejected")
        self.assertEqual(r["error"]["provider_request"], "GetFullUserRequest")
        self.assertEqual(r["error"]["retry_after"], 3)
        self.assertFalse(writes)
        self.assertTrue(Operator.resolved({"kind": "operation", "operation_id": "dialog-flood"}, r))
        verify_response("dialog_theme_set", {**ACCOUNT, **args}, 200, r)
        state["fault"] = None
        self.assertEqual(await self.call("dialog_theme_set", **args), r)
        self.assertFalse(writes)
        r = await self.call("dialog_theme_set", **{**args, "operation_id": "dialog-flood-corrected"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(writes), 1)

    async def test_native_wire_capacity_matches_sdk_packer_and_replay(self):
        from telethon.extensions.messagepacker import MessagePacker
        from telethon.network.requeststate import RequestState
        from telethon.tl.core.messagecontainer import MessageContainer
        from telethon.tl.core.tlmessage import TLMessage

        maximum = MessageContainer.MAXIMUM_SIZE - TLMessage.SIZE_OVERHEAD
        prefix = "synthetic-private-boundary-"
        write_types = (functions.messages.SetChatThemeRequest,
                       functions.messages.SetChatWallPaperRequest,
                       functions.account.SaveWallPaperRequest)

        async def pack(request):
            state = RequestState(request)
            writer = Mock()
            writer.write_data_as_message.return_value = 1
            packer = MessagePacker(writer, {
                "telethon.extensions.messagepacker": logging.getLogger("telethon.extensions.messagepacker")})
            packer.append(state)
            batch, _ = await packer.get()
            return state, writer, batch

        cases = (("dialog_theme_set", "human", ctx.HUMAN),
                 ("dialog_theme_set", "group", ctx.GROUP),
                 ("dialog_wallpaper_set", "channel", ctx.CHANNEL),
                 ("account_wallpaper_set", None, None))
        for method, target, entity in cases:
            for wrapped in (False, True):
                with self.subTest(method=method, target=target, wrapped=wrapped):
                    self.session.fake = self.client
                    _, calls, writes = self.fixture()
                    native = self.client.side_effect
                    client = TelegramClient(MemorySession(), 1, "synthetic",
                                            receive_updates=not wrapped, request_retries=0,
                                            raise_last_call_error=True)
                    # Only the fixture entity lookup and sender are mocked.
                    # Native _call/resolve/get_input_entity remain real.
                    client.get_entity = self.client.get_entity
                    client.catch_up = AsyncMock()
                    self.session.fake = client
                    op = f"capacity-{method}-{target}-{wrapped}"
                    input_peer = utils.get_input_peer(entity) if entity is not None else None

                    def payload(text):
                        if method == "dialog_theme_set":
                            return {"target": target, "emoticon": text}
                        if method == "dialog_wallpaper_set":
                            return {"target": target, "action": "set", "wallpaper": {"id": 0},
                                    "settings": {"background_color": 0, "emoticon": text}}
                        return {"wallpaper": {"id": 11}, "saved": True,
                                "settings": {"emoticon": text}}

                    def native_request(text):
                        if method == "dialog_theme_set":
                            request = functions.messages.SetChatThemeRequest(
                                input_peer, types.InputChatTheme(text))
                        elif method == "dialog_wallpaper_set":
                            request = functions.messages.SetChatWallPaperRequest(
                                input_peer, wallpaper=types.InputWallPaperNoFile(0),
                                settings=types.WallPaperSettings(background_color=0, emoticon=text))
                        else:
                            request = functions.account.SaveWallPaperRequest(
                                types.InputWallPaper(11, 55501234), False,
                                types.WallPaperSettings(blur=True, emoticon=text))
                        return functions.InvokeWithoutUpdatesRequest(request) if wrapped else request

                    # Use the actual encoded request, including peer and wrapper.
                    # Beyond the short TL string threshold, each four bytes of
                    # ASCII padding contributes exactly one native word.
                    base = prefix + "x"*256
                    fits = base + "x"*(maximum-len(bytes(native_request(base))))
                    exceeds = fits + "xxxx"
                    expected = native_request(fits)
                    self.assertEqual(len(bytes(expected)), maximum)
                    self.assertEqual(len(bytes(native_request(exceeds))), maximum+4)

                    sender_writes = []
                    async def receive(request, **kwargs):
                        self.assertEqual(isinstance(request, functions.InvokeWithoutUpdatesRequest), wrapped)
                        inner = request.query if wrapped else request
                        if not isinstance(inner, write_types):
                            return await native(inner)
                        sender_writes.append(inner)
                        if len(sender_writes) == 1:
                            # Real native resolution must preserve the exact
                            # prepared encoding before the actual packer.
                            self.assertTrue(bytes(request) == bytes(expected))
                            state, writer, batch = await pack(request)
                            self.assertEqual(len(state.data), maximum)
                            self.assertEqual(len(batch), 1)
                            self.assertIs(batch[0], state)
                            writer.write_data_as_message.assert_called_once()
                            # Synthetic provider rejection: eligibility is
                            # not inferred from the wire-boundary test.
                            error = (errors.EmojiInvalidError(inner) if method == "dialog_theme_set"
                                     else errors.WallpaperInvalidError(inner))
                            state.future.set_exception(error)
                            return await state.future
                        return await native(inner)

                    client._sender = SimpleNamespace(send=AsyncMock(side_effect=receive))
                    args = {"operation_id": op, **payload(exceeds)}
                    with self.assertLogs("telyx.diagnostics", level="WARNING") as logs:
                        result = await self.call(method, **args)
                    self.assertEqual(result["outcome"], "not_submitted", result)
                    self.assertEqual(result["error"]["kind"], "appearance_request_too_large")
                    self.assertEqual(result["error"]["stage"], "operation_prepare")
                    self.assertIs(result["error"]["effect_dispatched"], False)
                    self.assertEqual(result["error"]["serialized_bytes"], maximum+4)
                    self.assertEqual(result["error"]["max_serialized_bytes"], maximum)
                    self.assertNotIn("progress", result)
                    self.assertFalse(sender_writes)
                    row = self.core.journal.db.execute(
                        "SELECT outcome,intent,response FROM operations WHERE id=?", (op,)).fetchone()
                    self.assertEqual(row[0], "not_submitted")
                    for data in (str(result), str(row), " ".join(logs.output)):
                        self.assertNotIn(prefix, data)
                        self.assertNotIn("55501234", data)
                        self.assertNotIn("private-file-reference", data)
                    self.assertIn(str(maximum+4), logs.output[0])
                    self.assertIn(str(maximum), logs.output[0])
                    count = client._sender.send.await_count
                    self.assertEqual(await self.call(method, **args), result)
                    conflict = await self.call(method, operation_id=op, **payload(fits))
                    self.assertEqual(conflict["error"]["kind"], "operation_identity_conflict")
                    self.assertEqual(client._sender.send.await_count, count)
                    self.assertFalse(sender_writes)

                    # The actual SDK independently rejects this same state
                    # before invoking the message writer, even with gzip
                    # available. No connection or provider is involved.
                    with self.assertLogs("telethon.extensions.messagepacker", level="WARNING") as sdk_logs:
                        state, writer, batch = await pack(native_request(exceeds))
                    self.assertIsNone(batch)
                    writer.write_data_as_message.assert_not_called()
                    with self.assertRaisesRegex(ValueError, "Request payload is too big"):
                        await state.future
                    self.assertNotIn(prefix, " ".join(sdk_logs.output))

                    boundary = await self.call(method, operation_id=op+"-fits", **payload(fits))
                    self.assertEqual(boundary["outcome"], "provider_rejected", boundary.get("error"))
                    self.assertEqual(boundary["progress"]["stage"], APPEARANCE_SUBMISSION_STAGE)
                    self.assertEqual(len(sender_writes), 1)
                    count = client._sender.send.await_count
                    replay = await self.call(method, operation_id=op+"-fits", **payload(fits))
                    self.assertTrue(replay == boundary)
                    self.assertEqual(client._sender.send.await_count, count)
                    corrected = await self.call(method, operation_id=op+"-corrected", **payload("synthetic"))
                    self.assertTrue(corrected["ok"], corrected.get("error"))
                    self.assertEqual(corrected["outcome"], "confirmed")
                    self.assertEqual(len(sender_writes), 2)
                    self.assertEqual(len(writes), 1)
        self.session.fake = self.client

    async def test_non_submission_scenario_and_retention(self):
        state, calls, writes = self.fixture()
        plan = {"run_id": "appearance-known-failure", "steps": [
            {"id": "missing", "action": "account_theme_set", "scope": ACCOUNT,
             "args": {"format": "fixture", "theme": {"id": 999}, "saved": True},
             "expect_error": {"kind": "appearance_reference_unavailable"}}]}
        result = await self.core.dispatch("scenario_run", plan)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][0]["response"]["outcome"], "not_submitted")
        self.assertFalse(writes)
        old = "2025-01-01T00:00:00+00:00"
        db = self.core.journal.db
        with db:
            db.execute("UPDATE operations SET updated_at=?", (old,))
            db.execute("UPDATE scenario_steps SET record=json_set(record,'$.completed_at',?)", (old,))
        expired_ops, expired_runs, _, _, _, hold, unresolved = plan_journal(db, RetentionConfig(), STAMP)
        # Known non-submission is a settled failure, not a permanently
        # protected unresolved effect or resumable scenario.
        self.assertEqual(len(expired_ops), 1)
        self.assertEqual(expired_runs, ["appearance-known-failure"])
        self.assertFalse(hold)
        self.assertEqual(unresolved, 0)

    async def test_state_dependent_gradient_patch_stays_under_resource_lock(self):
        state, calls, writes = self.fixture()
        native = self.client.side_effect
        entered, release = asyncio.Event(), asyncio.Event()
        async def delayed(req):
            if isinstance(req, functions.account.SaveWallPaperRequest) and not entered.is_set():
                entered.set()
                await release.wait()
            return await native(req)
        self.client.side_effect = delayed
        common = {"wallpaper": {"id": 11}, "saved": True}
        first = asyncio.create_task(self.call("account_wallpaper_set", **common,
            operation_id="gradient-concurrent-1", settings={"second_background_color": 9, "rotation": 135}))
        await entered.wait()
        other = asyncio.create_task(self.call("account_wallpaper_set", **common,
            operation_id="gradient-concurrent-2", settings={"motion": True}))
        try:
            for _ in range(20):
                await asyncio.sleep(0)
            self.assertEqual(sum(isinstance(x, functions.account.GetWallPapersRequest) for x in calls), 1)
        finally:
            release.set()
            a, b = await asyncio.gather(first, other)
        self.assertTrue(a["ok"], a)
        self.assertTrue(b["ok"], b)
        self.assertEqual(b["result"]["wallpaper"]["settings"],
            {"blur": True, "motion": True, "second_background_color": 9, "rotation": 135})
        self.assertEqual(len(writes), 2)

    def test_registered_contracts_and_schema(self):
        methods = {"account_content_policy_set", "account_themes_list", "account_theme_set",
                   "account_wallpapers_list", "account_wallpaper_set", "chat_themes_list",
                   "dialog_appearance_read", "dialog_theme_set", "dialog_wallpaper_set"}
        self.assertTrue(methods <= CORE_METHODS.keys())
        self.assertTrue(methods <= PUBLIC_METHODS.keys())
        self.assertTrue(methods <= SCENARIO_ACTIONS)
        for method in methods:
            self.assertIsInstance(method_schema(PUBLIC_METHODS[method]), dict)


if __name__ == "__main__":
    unittest.main()
