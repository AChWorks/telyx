# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Selected native statistics and scoped, short-lived graph resolution."""
import json
import math
from contextlib import asynccontextmanager
from dataclasses import asdict

from telethon import errors, functions, types, utils

from .config import TelyxError
from .message_content import redact_projected_links
from .native_chats import chat_context, full_chat
from .peers import peer_id

BROADCAST_METRICS = ("followers", "views_per_post", "shares_per_post", "reactions_per_post")
GROUP_METRICS = ("members", "messages", "viewers", "posters")
BROADCAST_GRAPHS = ("growth_graph", "followers_graph", "mute_graph", "top_hours_graph",
                    "interactions_graph", "iv_interactions_graph", "views_by_source_graph",
                    "new_followers_by_source_graph", "languages_graph", "reactions_by_emotion_graph")
GROUP_GRAPHS = ("growth_graph", "members_graph", "new_members_by_source_graph", "languages_graph",
                "messages_graph", "actions_graph", "top_hours_graph", "weekdays_graph")
MESSAGE_GRAPHS = ("views_graph", "reactions_by_emotion_graph")
CHAT_GRAPHS = tuple(dict.fromkeys(BROADCAST_GRAPHS + GROUP_GRAPHS))
LEADER_FIELDS = {
    "top_posters": (types.StatsGroupTopPoster, ("messages", "avg_chars")),
    "top_admins": (types.StatsGroupTopAdmin, ("deleted", "kicked", "banned")),
    "top_inviters": (types.StatsGroupTopInviter, ("invitations",)),
}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _count(value):
    if type(value) is not int or value < 0:
        raise TelyxError("statistics_counter_unconfirmed")
    return value


def _pair(value, kind, fields):
    if not isinstance(value, kind) or not all(_number(getattr(value, k)) for k in fields):
        raise TelyxError("statistics_aggregate_unconfirmed")
    return {k: getattr(value, k) for k in fields}


def _period(value):
    if (not isinstance(value, types.StatsDateRangeDays) or value.min_date is None
            or value.max_date is None or value.min_date > value.max_date):
        raise TelyxError("statistics_period_unconfirmed")
    return {"min_date": value.min_date.isoformat(), "max_date": value.max_date.isoformat()}


def _leaders(values, kind, fields):
    rows = []
    seen = set()
    for value in values:
        if (not isinstance(value, kind) or type(value.user_id) is not int
                or value.user_id <= 0 or value.user_id in seen):
            raise TelyxError("statistics_leader_identity_unconfirmed")
        seen.add(value.user_id)
        rows.append({"participant_id": value.user_id, **{k: _count(getattr(value, k)) for k in fields}})
    return rows


def _posts(values):
    rows = []
    seen = set()
    for value in values:
        if isinstance(value, types.PostInteractionCountersStory):
            continue
        if (not isinstance(value, types.PostInteractionCountersMessage)
                or type(value.msg_id) is not int or value.msg_id <= 0 or value.msg_id in seen):
            raise TelyxError("statistics_message_identity_unconfirmed")
        seen.add(value.msg_id)
        rows.append({"message_id": value.msg_id, **{k: _count(getattr(value, k))
                      for k in ("views", "forwards", "reactions")}})
    return rows


def _graph_json(value):
    """Project the documented chart format rather than forwarding raw JSON."""
    if not isinstance(value, types.DataJSON):
        raise ValueError("graph payload is not DataJSON")
    def unique(items):
        result = {}
        for key, child in items:
            if key in result:
                raise ValueError("duplicate chart property")
            result[key] = child
        return result
    data = json.loads(value.data, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("chart must be an object")
    columns = data.get("columns")
    kinds = data.get("types")
    names = data.get("names", {})
    colors = data.get("colors", {})
    if (not isinstance(columns, list) or not columns or not isinstance(kinds, dict)
            or not isinstance(names, dict) or not isinstance(colors, dict)):
        raise ValueError("invalid chart columns")
    series = []
    seen = set()
    length = None
    x_count = 0
    for column in columns:
        if not isinstance(column, list) or not column:
            raise ValueError("invalid chart column")
        key, *values = column
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("invalid chart identity")
        kind = kinds.get(key)
        if not isinstance(kind, str) or not kind:
            raise ValueError("invalid chart type")
        if not all(_number(v) for v in values):
            raise ValueError("invalid chart number")
        if length is None:
            length = len(values)
        if len(values) != length:
            raise ValueError("inconsistent chart lengths")
        seen.add(key)
        x_count += kind == "x"
        row = {"id": key, "type": kind, "values": values}
        for field, mapping in (("name", names), ("color", colors)):
            if key in mapping:
                if not isinstance(mapping[key], str):
                    raise ValueError("invalid chart label")
                row[field] = mapping[key]
        series.append(row)
    if x_count != 1 or len(series) < 2:
        raise ValueError("missing chart axis or data series")
    result = {"series": series}
    for key in ("y_scaled", "percentage", "stacked"):
        if key in data:
            if type(data[key]) is not bool:
                raise ValueError("invalid chart modifier")
            result[key] = data[key]
    if "subchart" in data:
        native = data["subchart"]
        if not isinstance(native, dict):
            raise ValueError("invalid subchart")
        subchart = {}
        if "show" in native:
            if type(native["show"]) is not bool:
                raise ValueError("invalid subchart modifier")
            subchart["show"] = native["show"]
        if "defaultZoom" in native:
            bounds = native["defaultZoom"]
            if (not isinstance(bounds, list) or len(bounds) != 2
                    or not all(_number(v) for v in bounds) or bounds[0] > bounds[1]):
                raise ValueError("invalid chart zoom range")
            subchart["default_zoom"] = bounds
        result["subchart"] = subchart
    return result


@asynccontextmanager
async def _stats_transport(client, dc, verify):
    """Pin statistics and graph requests to one existing SDK sender/DC."""
    verify()
    session = client.session
    direct = session.dc_id == dc
    sender = client._sender if direct else await client._borrow_exported_sender(dc)

    def verify_route():
        verify()
        if (client.session is not session
                or (direct and (session.dc_id != dc or client._sender is not sender))
                or (not direct and sender.dc_id != dc)
                or getattr(getattr(sender, "_connection", None), "_dc_id", None) != dc):
            raise TelyxError("statistics_dc_context_changed", request_dc=dc)

    try:
        verify_route()

        async def call(req):
            verify_route()
            selected_channel = peer_id(req.channel) if hasattr(req, "channel") else None
            await req.resolve(client, utils)
            verify_route()
            if selected_channel is not None and peer_id(req.channel) != selected_channel:
                raise TelyxError("statistics_request_identity_mismatch")
            # SDK client(req)/_call can switch the primary session and retry
            # after a generic migration error. Use the verified sender for
            # BOTH routes; only read_statistics handles initial STATS_MIGRATE.
            # In particular, an already-issued graph token never uses _call.
            try:
                result = await sender.send(req)
            except Exception:
                verify_route()
                raise
            verify_route()
            return result

        yield call
    finally:
        if not direct:
            await client._return_exported_sender(sender)


def _graph_error(exc):
    # No provider-localized arbitrary error string, request or graph token.
    result = {"status": "unavailable", "reason": "provider_graph_rejected",
              "provider_error": type(exc).__name__}
    if type(exc.code) is int:
        result["provider_code"] = exc.code
    identifier = getattr(exc, "message", None)
    if identifier in ("GRAPH_EXPIRED_RELOAD", "GRAPH_INVALID_RELOAD", "GRAPH_OUTDATED_RELOAD"):
        result["provider_identifier"] = identifier
    if type(getattr(exc, "seconds", None)) is int:
        result["retry_after"] = exc.seconds
    return result


def _remember_graph_token(value, tokens):
    token = (value.token if isinstance(value, types.StatsGraphAsync) else
             value.zoom_token if isinstance(value, types.StatsGraph) else None)
    if isinstance(token, str) and token:
        tokens.add(token)
    return token


def _redact_chart_metadata(graph, tokens):
    """Keep credential-bearing labels out of evidence without editing series data."""
    if "chart" in graph:
        rows = graph["chart"]["series"]
        # Redact text only. Avoid scanning/copying large numerical series
        # and never feed provider credentials into schema-key redaction.
        fields = [{k: v for k, v in row.items() if k != "values"} for row in rows]
        # Graph tokens are explicitly identified opaque values, not URL
        # syntax. Mask their copies even inside otherwise ordinary links.
        safe = redact_projected_links(fields, known_secrets=tokens,
                                      additional_text_fields=("id", "type", "color"))
        if any(before["id"] != after["id"] or before["type"] != after["type"]
               for before, after in zip(fields, safe)):
            # A changed native column identity/type is not exact chart evidence.
            graph.pop("chart")
            graph.pop("zoom_available", None)
            graph.update(status="unavailable", reason="graph_metadata_unconfirmed")
        else:
            for row, metadata in zip(rows, safe):
                row.update(metadata)
    for zoom in graph.get("zoom", []):
        _redact_chart_metadata(zoom, tokens)


async def _graph(value, call, tokens, *, load):
    _remember_graph_token(value, tokens)
    if isinstance(value, types.StatsGraphAsync):
        if not load:
            return {"status": "deferred"}, None
        if not isinstance(value.token, str) or not value.token:
            return {"status": "unavailable", "reason": "graph_token_unavailable"}, None
        try:
            value = await call(functions.stats.LoadAsyncGraphRequest(value.token))
        except errors.RPCError as exc:
            return _graph_error(exc), None
        _remember_graph_token(value, tokens)
        # LoadAsyncGraph is a graph result, not an unbounded token chain.
        if isinstance(value, types.StatsGraphAsync):
            return {"status": "unavailable", "reason": "graph_still_deferred"}, None
    if isinstance(value, types.StatsGraphError):
        return {"status": "unavailable", "reason": "provider_graph_error"}, None
    if not isinstance(value, types.StatsGraph):
        return {"status": "unavailable", "reason": "graph_response_unconfirmed"}, None
    try:
        chart = _graph_json(value.json)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return {"status": "unavailable", "reason": "graph_data_unconfirmed"}, None
    token = value.zoom_token
    if not isinstance(token, str) or not token:
        token = None
    return {"status": "available", "chart": chart, "zoom_available": token is not None}, token


async def _graphs(native, names, zoom_points, load_async, call):
    result = {}
    points = {}
    tokens = set()
    # The initial provider response contains unselected graphs too.
    # Remember only its credential fields, not unselected chart content.
    for value in vars(native).values():
        _remember_graph_token(value, tokens)
    for point in zoom_points:
        points.setdefault(point.graph, []).append(point.x)
    for name in names:
        graph, token = await _graph(getattr(native, name, None), call, tokens,
                                   load=load_async or name in points)
        if name in points:
            zooms = []
            for x in points[name]:
                if token is None:
                    zoom = {"status": "unavailable", "reason": "graph_zoom_unavailable"}
                else:
                    try:
                        value = await call(functions.stats.LoadAsyncGraphRequest(token, x=x))
                    except errors.RPCError as exc:
                        zoom = _graph_error(exc)
                    else:
                        zoom, _ = await _graph(value, call, tokens, load=False)
                zooms.append({"x": x, **zoom})
            graph["zoom"] = zooms
        result[name] = graph
    # A later graph can reveal a credential that appeared earlier in labels.
    # Resolve and redact within one response, without retaining a token index.
    for graph in result.values():
        _redact_chart_metadata(graph, tokens)
    return result


def _graphs_complete(graphs):
    return all(row["status"] == "available" and
               all(zoom["status"] == "available" for zoom in row.get("zoom", []))
               for row in graphs.values())


async def read_statistics(client, entity, actor, req, check, authorize):
    def verify():
        check()
        authorize()

    verify()
    peer, _, channel = chat_context(entity, actor)
    if channel is None:
        raise TelyxError("statistics_channel_required")
    current, actual, native = await full_chat(client, entity, actor, verify)
    verify()
    _, _, channel = chat_context(actual, actor)
    message_id = getattr(req, "message_id", None)
    message = message_id is not None
    group = current.kind in ("supergroup", "gigagroup")
    names = MESSAGE_GRAPHS if message else GROUP_GRAPHS if group else BROADCAST_GRAPHS
    selection = tuple(req.graph_names) if req.graph_names is not None else names
    if (any(name not in names for name in selection)
            or any(point.graph not in selection for point in req.zoom_points)):
        raise TelyxError("statistics_graph_not_for_peer")
    result = {"peer": asdict(current), "marked_id": current.marked_id,
              "kind": "message" if message else "supergroup" if group else "broadcast",
              "can_view_stats": bool(native.can_view_stats), "stats_dc": native.stats_dc,
              "selected_graphs": list(selection), "basis": "native_statistics"}
    if message:
        # Exact message identity, even when statistics are unavailable.
        item = await client.get_messages(actual, ids=message_id)
        verify()
        if not isinstance(item, types.Message) or item.id != message_id or peer_id(item.peer_id) != current.marked_id:
            raise TelyxError("statistics_message_identity_mismatch")
        result["message_id"] = message_id
    if not native.can_view_stats:
        return {**result, "status": "unavailable", "reason": "provider_statistics_not_available", "complete": False}
    if type(native.stats_dc) is not int or native.stats_dc <= 0:
        return {**result, "status": "unavailable", "reason": "provider_statistics_dc_unavailable", "complete": False}
    request, expected = (
        (functions.stats.GetMessageStatsRequest(channel, message_id, dark=req.dark), types.stats.MessageStats)
        if message else
        (functions.stats.GetMegagroupStatsRequest(channel, dark=req.dark), types.stats.MegagroupStats)
        if group else
        (functions.stats.GetBroadcastStatsRequest(channel, dark=req.dark), types.stats.BroadcastStats))
    # ChannelFull provides the initial route. The native STATS_MIGRATE
    # response is also an explicit provider route, as in Telethon's
    # get_stats implementation. Never move the account's primary session,
    # or send an already-issued graph token to a different DC.
    dc = native.stats_dc
    visited = set()
    while True:
        visited.add(dc)
        async with _stats_transport(client, dc, verify) as call:
            try:
                response = await call(request)
            except errors.StatsMigrateError as exc:
                verify()
                next_dc = exc.dc
                if type(next_dc) is not int or next_dc <= 0 or next_dc in visited:
                    raise TelyxError("statistics_dc_migration_unconfirmed",
                                     provider_error=type(exc).__name__, provider_code=exc.code,
                                     request_dc=dc) from None
                dc = next_dc
                continue
            result["request_dc"] = dc
            if not isinstance(response, expected):
                raise TelyxError("statistics_response_unconfirmed")
            if not message:
                result["period"] = _period(response.period)
                result["aggregates"] = {k: _pair(getattr(response, k), types.StatsAbsValueAndPrev,
                                               ("current", "previous"))
                                        for k in (GROUP_METRICS if group else BROADCAST_METRICS)}
                if group:
                    result["leaders"] = {key: _leaders(getattr(response, key), kind, fields)
                                         for key, (kind, fields) in LEADER_FIELDS.items()}
                else:
                    result["enabled_notifications"] = _pair(response.enabled_notifications,
                        types.StatsPercentValue, ("part", "total"))
                    result["recent_posts"] = _posts(response.recent_posts_interactions)
            result["graphs"] = await _graphs(response, selection, req.zoom_points, req.load_async, call)
        break
    verify()
    complete = _graphs_complete(result["graphs"])
    return {**result, "status": "available" if complete else "partial", "complete": complete}
