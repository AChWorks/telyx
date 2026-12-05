# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Exact native appearance effects, authorization and replay through Core."""
import copy
import unittest
from datetime import datetime, timezone

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.models import CORE_METHODS
from telyx.peers import peer_id
from telyx.surface import PUBLIC_METHODS, method_schema
from telyx.scenario import SCENARIO_ACTIONS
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
                raise ConnectionError()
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
        self.assertFalse(r["ok"], r)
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
        self.assertFalse(r["ok"], r)
        self.assertFalse(writes)
        state["fault"] = "rejected"
        r = await self.call("dialog_theme_set", target="human", emoticon="🌈", operation_id="bad-emoji")
        self.assertEqual(r["outcome"], "provider_rejected", r)
        r = await self.call("dialog_wallpaper_set", target="human", action="set", wallpaper={"id": 0},
                            settings={"background_color": 1}, operation_id="bad-wallpaper")
        self.assertEqual(r["outcome"], "provider_rejected", r)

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
