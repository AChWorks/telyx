# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Native content preferences and cloud/dialog appearance, not client rendering."""
from inspect import signature
from struct import error as StructError

from telethon import functions, types

from .bot_api import redact_json
from .config import TelyxError
from .diagnostic import exception_details, native_readback_error
from .native_chats import full_chat
from .native_dialogs import dialog_context
from .native_privacy import private_full_user, read_privacy_state

APPEARANCE_READS = {"account_themes_list", "account_wallpapers_list", "chat_themes_list"}
APPEARANCE_MUTATIONS = {"account_content_policy_set", "account_theme_set", "account_wallpaper_set"}
DIALOG_APPEARANCE_MUTATIONS = {"dialog_theme_set", "dialog_wallpaper_set"}
APPEARANCE_SUBMISSION_STAGE = "native_appearance_submission_started"
WALLPAPER_FIELDS = tuple(signature(types.WallPaperSettings).parameters)
UPDATE_ACKS = (types.Updates, types.UpdatesCombined, types.UpdateShort, types.UpdatesTooLong,
               types.UpdateShortMessage, types.UpdateShortChatMessage, types.UpdateShortSentMessage)


def settings_projection(native):
    if native is None:
        return {}
    if not isinstance(native, types.WallPaperSettings):
        raise TelyxError("wallpaper_settings_unavailable")
    return {name: getattr(native, name) for name in WALLPAPER_FIELDS
            if getattr(native, name) is not None and
            (name not in ("blur", "motion") or getattr(native, name))}


def wallpaper_projection(native):
    if native is None:
        return None
    if not isinstance(native, (types.WallPaper, types.WallPaperNoFile)):
        return {"kind": "unrecognized", "native_type": type(native).__name__}
    file = isinstance(native, types.WallPaper)
    return {"id": native.id, "kind": "pattern" if file and native.pattern else "image" if file else "fill",
            **({"slug": native.slug} if file else {}),
            "default": bool(native.default), "dark": bool(native.dark),
            "settings": settings_projection(native.settings)}


def theme_projection(native):
    if not isinstance(native, types.Theme):
        raise TelyxError("theme_snapshot_unavailable")
    variants = []
    for value in native.settings or []:
        if not isinstance(value, types.ThemeSettings):
            raise TelyxError("theme_settings_unavailable")
        variants.append({"base_theme": type(value.base_theme).__name__, "accent_color": value.accent_color,
                         "outbox_accent_color": value.outbox_accent_color,
                         "message_colors": value.message_colors,
                         "message_colors_animated": bool(value.message_colors_animated),
                         "wallpaper": wallpaper_projection(value.wallpaper)})
    return {"id": native.id, "slug": native.slug, "title": native.title,
            "creator": bool(native.creator), "default": bool(native.default),
            "for_chat": bool(native.for_chat), "emoticon": native.emoticon,
            "has_document": native.document is not None, "settings": variants}


async def inventory(client, request, expected, not_modified, field, check):
    native = await client(request(0))
    check()
    if isinstance(native, not_modified):
        native = await client(request(1))
        check()
    if not isinstance(native, expected):
        raise TelyxError("appearance_inventory_unavailable")
    return getattr(native, field)


async def themes(client, format, check):
    return await inventory(client, lambda h: functions.account.GetThemesRequest(format, h),
                           types.account.Themes, types.account.ThemesNotModified, "themes", check)


async def chat_themes(client, check):
    return await inventory(client, functions.account.GetChatThemesRequest,
                           types.account.Themes, types.account.ThemesNotModified, "themes", check)


async def wallpapers(client, check):
    return await inventory(client, functions.account.GetWallPapersRequest,
                           types.account.WallPapers, types.account.WallPapersNotModified, "wallpapers", check)


def select(rows, selector):
    matches = [r for r in rows if (getattr(r, "id", None) == selector.id if selector.id is not None
                                   else getattr(r, "slug", None) == selector.slug)]
    if len(matches) > 1:
        # Multiple native rows are not a unique selector.
        raise TelyxError("appearance_selector_ambiguous")
    return matches[0] if matches else None


def by_id(rows, identifier):
    matches = [r for r in rows if getattr(r, "id", None) == identifier]
    if len(matches) > 1:
        raise TelyxError("appearance_selector_ambiguous")
    return matches[0] if matches else None


async def resolve_theme(client, rows, req, check):
    native = select(rows, req.theme)
    if native is None and req.theme.slug is not None:
        native = await client(functions.account.GetThemeRequest(req.format, types.InputThemeSlug(req.theme.slug)))
        check()
    if native is not None and not isinstance(native, types.Theme):
        raise TelyxError("theme_snapshot_unavailable")
    return native


async def resolve_wallpaper(client, rows, selector, check):
    native = select(rows, selector)
    if native is None and selector.slug is not None:
        native = await client(functions.account.GetWallPaperRequest(types.InputWallPaperSlug(selector.slug)))
        check()
    if native is not None and not isinstance(native, (types.WallPaper, types.WallPaperNoFile)):
        raise TelyxError("wallpaper_snapshot_unavailable")
    return native


def wallpaper_reference(native):
    if isinstance(native, types.WallPaper):
        return types.InputWallPaper(native.id, native.access_hash)
    if isinstance(native, types.WallPaperNoFile):
        return types.InputWallPaperNoFile(native.id)
    raise TelyxError("wallpaper_reference_unavailable")


def patched_settings(native, patch):
    # Omitted fields preserve the selected provider representation. Explicit
    # null values clear optional TL flags; false clears flag-only booleans.
    settings = settings_projection(native)
    fields = patch.model_dump(exclude_unset=True) if patch is not None else {}
    settings.update(fields)
    # The second color and rotation share TL flags.4. Treat their removal
    # as one flag; preserve an observed rotation or default a new gradient
    # to zero. An explicit contradictory pair cannot be represented.
    second, rotation = "second_background_color", "rotation"
    if second in fields and rotation in fields:
        if (fields[second] is None) != (fields[rotation] is None):
            raise TelyxError("wallpaper_gradient_fields_incompatible")
    elif second in fields:
        if fields[second] is None:
            settings[rotation] = None
        elif settings.get(rotation) is None:
            settings[rotation] = 0
    elif rotation in fields and fields[rotation] is None:
        settings[second] = None
    if (settings.get(second) is None) != (settings.get(rotation) is None):
        raise TelyxError("wallpaper_gradient_fields_incompatible")
    return types.WallPaperSettings(**settings)


def same_settings(native, expected):
    return settings_projection(native) == settings_projection(expected)


def transition(result, changed):
    return redact_json({**result, "transition": "requested_state_verified" if changed else "already_in_requested_state"})


async def read_appearance(client, req, method, check):
    if method == "account_themes_list":
        return redact_json({"format": req.format, "themes": [theme_projection(r) for r in await themes(client, req.format, check)],
                            "complete": True, "basis": "native_cloud_themes"})
    if method == "chat_themes_list":
        return redact_json({"themes": [theme_projection(r) for r in await chat_themes(client, check)],
                            "complete": True, "basis": "native_chat_themes"})
    return redact_json({"wallpapers": [wallpaper_projection(r) for r in await wallpapers(client, check)],
                        "complete": True, "basis": "native_cloud_wallpapers"})


async def verify_effect(client, request, read, matches, before, requested, check, authorize, progress, *, updates=False):
    """One selected native effect; do not retry a write on ambiguous delivery."""
    # Exercise the actual pinned SDK encoding before calling its sender.
    # A deterministic packing failure is a local preparation failure.
    try:
        bytes(request)
    except (AssertionError, TypeError, ValueError, OverflowError, StructError) as exc:
        raise TelyxError("appearance_request_unrepresentable", **exception_details(exc)) from None
    evidence = redact_json({"prior": before, "requested": requested})
    authorize()
    check()
    # Record the conservative submission boundary under the existing
    # resource lock. This milestone is not an acknowledgement of delivery.
    progress({"stage": APPEARANCE_SUBMISSION_STAGE, **evidence})
    ack = await client(request)
    try:
        check()
        if not (isinstance(ack, UPDATE_ACKS) if updates else ack is True):
            raise TelyxError("appearance_ack_unconfirmed")
        progress({"stage": "native_appearance_ack", **evidence})
        after = await read()
        if not matches(after):
            raise TelyxError("appearance_effect_unconfirmed")
        authorize()
        return after
    except Exception as exc:
        raise native_readback_error("appearance_readback_unconfirmed", exc) from None


async def change_appearance(client, actor, req, method, check, authorize, progress):
    if method == "account_content_policy_set":
        async def read():
            return await read_privacy_state(client, actor, req, "account_content_policy_read", check)
        before = await read()
        desired = req.sensitive_enabled
        if before["sensitive_enabled"] == desired:
            authorize(None)
            return transition(before, False)
        # Eligibility is a provider observation, not an invented local guard.
        after = await verify_effect(client, functions.account.SetContentSettingsRequest(desired), read,
                                    lambda r: r["sensitive_enabled"] == desired, before, {"sensitive_enabled": desired}, check,
                                    lambda: authorize(None), progress)
        return transition(after, True)

    theme = method == "account_theme_set"
    selector = req.theme if theme else req.wallpaper
    async def read():
        return await (themes(client, req.format, check) if theme else wallpapers(client, check))
    rows = await read()
    selected = await (resolve_theme(client, rows, req, check) if theme else
                      resolve_wallpaper(client, rows, selector, check))
    project = theme_projection if theme else wallpaper_projection
    basis = "native_cloud_themes" if theme else "native_cloud_wallpapers"
    if selected is None:
        if req.saved:
            raise TelyxError("appearance_reference_unavailable", reason="select_inventory_id_or_slug")
        authorize(None)
        return transition({"id": selector.id, "present": False, "basis": basis}, False)
    prior = by_id(rows, selected.id)
    settings = None if theme else patched_settings((prior or selected).settings, req.settings)
    def result(current):
        return {"id": selected.id, "present": current is not None,
                "theme" if theme else "wallpaper": project(current) if current is not None else None, "basis": basis}
    def matches(current):
        return ((current is not None) == req.saved and
                (not req.saved or theme or same_settings(current.settings, settings)))
    if matches(prior):
        authorize(None)
        return transition(result(prior), False)
    request = (functions.account.SaveThemeRequest(types.InputTheme(selected.id, selected.access_hash), not req.saved)
               if theme else functions.account.SaveWallPaperRequest(wallpaper_reference(selected), not req.saved, settings))
    # Verify selected inventory membership, not an imagined global install.
    # Other concurrently changed entries aren't overwritten by this exact RPC.
    async def selected_read():
        return by_id(await read(), selected.id)
    requested = {"id": selected.id, "saved": req.saved}
    if not theme and req.saved:
        requested["settings"] = settings_projection(settings)
    after = await verify_effect(client, request, selected_read, matches, result(prior), requested, check,
                                lambda: authorize(None), progress)
    return transition(result(after), True)


def chat_theme_projection(native):
    if native is None or native == "":
        return {"kind": "default"}
    if isinstance(native, str):
        return {"kind": "emoji", "emoticon": native}
    if isinstance(native, types.ChatTheme):
        return {"kind": "emoji", "emoticon": native.emoticon}
    # Collectible theme data can contain other identities. Do not export
    # it or silently conflate an opaque state with the default.
    return {"kind": "collectible" if isinstance(native, types.ChatThemeUniqueGift) else "unrecognized",
            "native_type": type(native).__name__}


async def dialog_snapshot(client, entity, actor, check):
    peer, _ = dialog_context(entity, actor)
    if peer.namespace == "user":
        current, _, full = await private_full_user(client, entity, actor, check)
        theme = full.theme
        supported = True
    else:
        current, _, full = await full_chat(client, entity, actor, check)
        theme = full.theme_emoticon
        supported = hasattr(full, "wallpaper")
    wallpaper = getattr(full, "wallpaper", None)
    return ({"marked_id": current.marked_id, "peer_kind": current.kind,
             "theme": chat_theme_projection(theme), "wallpaper": wallpaper_projection(wallpaper),
             "wallpaper_observable": supported,
             "wallpaper_overridden": bool(full.wallpaper_overridden) if hasattr(full, "wallpaper_overridden") else None,
             "basis": "native_dialog_appearance"}, wallpaper)


async def read_dialog_appearance(client, entity, actor, check):
    return redact_json((await dialog_snapshot(client, entity, actor, check))[0])


async def change_dialog_appearance(client, entity, actor, req, method, check, authorize, progress):
    _, input_peer = dialog_context(entity, actor)
    async def read():
        return (await dialog_snapshot(client, entity, actor, check))[0]
    before, prior_wallpaper = await dialog_snapshot(client, entity, actor, check)
    if method == "dialog_theme_set":
        wanted = {"kind": "emoji", "emoticon": req.emoticon} if req.emoticon is not None else {"kind": "default"}
        requested = {"theme": wanted}
        request = functions.messages.SetChatThemeRequest(input_peer,
                    types.InputChatTheme(req.emoticon) if req.emoticon is not None else types.InputChatThemeEmpty())
        def matches(result):
            return result["theme"] == wanted
    else:
        if req.action == "set":
            selector = req.wallpaper
            # Native fill ID 0 is generated locally, not an inventory ID.
            if selector.id == 0:
                selected = types.WallPaperNoFile(0)
            else:
                selected = await resolve_wallpaper(client, [prior_wallpaper] if prior_wallpaper else [], selector, check)
                if selected is None:
                    # Channel/supergroup theme wallpapers may live in the
                    # native chat theme catalog rather than cloud inventory.
                    rows = await wallpapers(client, check)
                    selected = select(rows, selector)
                    if selected is None:
                        theme_rows = await chat_themes(client, check)
                        rows = [v.wallpaper for t in theme_rows if isinstance(t, types.Theme)
                                for v in (t.settings or []) if isinstance(v, types.ThemeSettings) and v.wallpaper is not None]
                        selected = select(rows, selector)
            if selected is None:
                raise TelyxError("wallpaper_reference_unavailable", reason="select_inventory_id_or_slug")
            native_settings = patched_settings(selected.settings, req.settings)
            wanted = wallpaper_projection(selected)
            wanted["settings"] = settings_projection(native_settings)
            requested = {"action": "set", "wallpaper": wanted}
            request = functions.messages.SetChatWallPaperRequest(input_peer,
                          wallpaper=wallpaper_reference(selected), settings=native_settings)
            def matches(result):
                actual = result["wallpaper"]
                return (result["wallpaper_observable"] and isinstance(actual, dict) and
                        actual["kind"] == wanted["kind"] and
                        (selected.id == 0 or actual["id"] == wanted["id"]) and
                        actual["settings"] == wanted["settings"])
        else:
            requested = {"action": req.action}
            request = functions.messages.SetChatWallPaperRequest(input_peer,
                          revert=True if req.action == "revert" else None)
            if req.action == "clear":
                def matches(result):
                    return result["wallpaper_observable"] and result["wallpaper"] is None
            else:
                # Telegram reverts an override to its own stored prior
                # wallpaper; the prior wallpaper is not observable beforehand.
                def matches(result):
                    return result["wallpaper_overridden"] is False
    if matches(before):
        authorize()
        return transition(before, False)
    after = await verify_effect(client, request, read, matches, before, requested, check, authorize, progress, updates=True)
    return transition(after, True)
