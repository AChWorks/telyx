# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Build deterministic, one-call native qualification plans; no I/O."""
import hashlib


def reference(step,*path):
    return {"$ref":step,"path":list(path)}


def native_plan(scope,run_id,seconds,*,inline=False,inline_delivery=False,rich_inline_delivery=False,webhook=False):
    """Build a native fixture for an existing polling or webhook delivery route."""
    # A fresh operator-selected run ID makes both native message content
    # and provider result identities specific to this fixture.
    challenge="telyx-lanes:"+hashlib.sha256(run_id.encode()).hexdigest()[:32]
    ref=reference
    def step(name,action,args=None,*,lane=None,group="exchange",phase="main",when=None):
        item={"id":name,"action":action,"args":args or {}}
        if action not in ("assert","fixture"):
            item["scope"]=scope
        if lane:
            item.update(parallel_group=group,parallel_lane=lane)
        if phase!="main":
            item["phase"]=phase
        if when is not None:
            item["when"]=when
        return item
    def exact(path,value):
        return {"op":"equals","path":path,"value":value}
    def capture(name,kind,after,conditions,**extra):
        match={"after":after,"timeout_seconds":seconds,"match":{"kind":"bot_update","update_kind":kind},
               "predicate":{"op":"all","conditions":conditions}}
        if webhook:
            # An already configured webhook delivers asynchronously to the
            # same journal. Never poll or switch the bot's native transport.
            match["predicate"]["conditions"]=[
                exact(["update","capture_transport"],"authenticated_webhook"),*conditions]
            return step(name,"wait_event",match,**extra)
        return step(name,"bot_actor_updates_capture",{"wait_seconds":1,"wait_match":match},**extra)
    def update_ref(name,*path):
        return ref(name,"result","update",*path) if webhook else ref(name,"result","updates",0,*path)
    def key_ref(name):
        return ref(name,"result","update_key") if webhook else ref(name,"result","update_keys",0)
    def cursor_ref(name):
        return ref(name,"result","seq") if webhook else ref(name,"result","matched_event","seq")
    def asserted(name,actual,expected,**extra):
        return step(name,"assert",{"actual":actual,"equals":expected},**extra)
    before=ref("before","result","cursor")
    uid=ref("before","result","user_id")
    start=[] if webhook else [step("initial","bot_actor_updates_capture",phase="setup")]
    start+=[step("before","checkpoint",phase="setup"),
           step("actor","bot_actor_identity",phase="setup"),
           asserted("actor_match",ref("actor","result","bot_id"),ref("before","result","bot_id"),phase="setup")]
    inline_delivery=inline_delivery or rich_inline_delivery
    if inline or inline_delivery:
        article={"id":challenge,"title":"Fixture","text":challenge+":answer"}
        if inline_delivery:
            article["inline_keyboard"]=[[{"text":"Confirm","callback_data":challenge}]]
        answer_content={"articles":[article]}
        field="text"
        expected_initial=challenge+":answer"
        expected_edited=challenge+":done"
        edit_content={"text":expected_edited}
        if rich_inline_delivery:
            # A second distinct unsent result gives native expected edit
            # metadata, without assuming Telegram's TL normalization.
            def rich(text):
                return {"blocks":[{"type":"paragraph","text":text}]}
            first={"kind":"rich_article","id":challenge,"title":"Fixture",
                   "rich_message":rich(expected_initial),"inline_keyboard":article["inline_keyboard"]}
            second={"kind":"rich_article","id":challenge+":done","title":"Edited fixture",
                    "rich_message":rich(expected_edited)}
            answer_content={"results":[first,second]}
            field="native_rich_content"
            expected_initial=ref("query","result","results",0,field)
            expected_edited=ref("query","result","results",1,field)
            edit_content={"rich_message":second["rich_message"]}
        steps=start+[
            step("query","inline_query_read",{"source_target":scope["target"],"query":challenge},lane="user"),
            capture("native_query","inline_query",before,[
                exact(["update","sender_id"],uid),exact(["update","query"],challenge),
                exact(["update","offset"],"")],lane="bot"),
            step("answer","bot_actor_inline_answer",{"sender_id":uid,
                "query_id":update_ref("native_query","id"),
                "update_key":key_ref("native_query"),
                **answer_content,"cache_time":0,"is_personal":True},lane="bot"),
            asserted("result_id",ref("query","result","results",0,"native_result_id"),challenge)]
        if rich_inline_delivery:
            steps.extend([
                asserted("edited_result_id",ref("query","result","results",1,"native_result_id"),challenge+":done"),
                asserted("initial_rich_kind",ref("query","result","results",0,"send_kind"),"BotInlineMessageRichMessage"),
                asserted("edited_rich_kind",ref("query","result","results",1,"send_kind"),"BotInlineMessageRichMessage"),
                asserted("initial_rich_complete",ref("query","result","results",0,field,"partial"),False),
                asserted("edited_rich_complete",ref("query","result","results",1,field,"partial"),False),
                asserted("initial_rich_no_media",ref("query","result","results",0,field,"has_embedded_media"),False),
                asserted("edited_rich_no_media",ref("query","result","results",1,field,"has_embedded_media"),False),
                step("rich_distinct","assert",{"actual":expected_edited,"predicate":{"op":"not",
                    "condition":{"op":"equals","path":[],"value":expected_initial}}})])
        if inline_delivery:
            bot_id=ref("before","result","bot_id")
            sent=ref("choose","result","message_id")
            callback=update_ref("inline_callback","inline_message_id")
            update=key_ref("inline_callback")
            steps += [
                step("choose","inline_result_send",{"source_target":scope["target"],
                    "query_ref":ref("query","result","query_ref"),
                    "result_ref":ref("query","result","results",0,"result_ref")}),
                asserted("via_bot",ref("choose","result","via_bot_id"),bot_id),
                asserted("content",ref("choose","result","content_verified"),True),
                step("delivered","history",{"limit":1}),
                asserted("delivered_id",ref("delivered","result",0,"message_id"),sent),
                asserted("delivered_via_bot",ref("delivered","result",0,"via_bot_id"),bot_id),
                asserted("delivered_rich" if rich_inline_delivery else "delivered_text",
                         ref("delivered","result",0,field),expected_initial),
                step("click","click",{"message_id":sent,"row":0,"column":0,
                    "callback_key":ref("delivered","result",0,"buttons",0,0,"callback_key")},
                    lane="user",group="interaction"),
                capture("inline_callback","callback_query",cursor_ref("native_query"),[
                    exact(["update","sender_id"],uid),exact(["update","callback_data"],challenge),
                    {"op":"type","path":["update","inline_message_id"],"value":"string"}],
                    lane="bot",group="interaction"),
                step("callback_answer","bot_actor_inline_callback",{"sender_id":uid,
                    "callback_query_id":update_ref("inline_callback","callback_query_id"),
                    "inline_message_id":callback,"update_key":update,"text":"Confirmed"},
                    lane="bot",group="interaction"),
                asserted("bot_ack",ref("callback_answer","result","callback_answered"),True,
                    lane="bot",group="interaction"),
                step("edit","bot_actor_inline_edit",{"sender_id":uid,"inline_message_id":callback,
                    "update_key":update,**edit_content,"inline_keyboard":[]},
                    lane="bot",group="interaction"),
                step("observed_edit","wait_event",{"after":before,"timeout_seconds":seconds,
                    "match":{"kind":"edit","message_id":sent,"outgoing":True,
                             "via_bot_id":bot_id,field:expected_edited,"buttons":[]}},
                    lane="user",group="interaction"),
                asserted("user_ack",ref("click","result","callback_acknowledged"),True,
                    lane="user",group="interaction"),
                step("edited","history",{"limit":1}),
                asserted("edited_id",ref("edited","result",0,"message_id"),sent),
                asserted("edited_via_bot",ref("edited","result",0,"via_bot_id"),bot_id),
                asserted("edited_rich" if rich_inline_delivery else "edited_text",
                         ref("edited","result",0,field),expected_edited),
                step("cleanup_inline","delete_message",{"message_id":sent,"revoke":True},phase="teardown",
                    when={"actual":ref("choose","ok"),"equals":True})]
        if not webhook:
            steps.append(step("final_queue","bot_actor_updates_peek",phase="teardown"))
        return {"run_id":run_id,"steps":steps}
    bmid=ref("reply","result","message_id")
    umid=ref("seen","result","message_id")
    sent=ref("send","result","message_id")
    incoming=update_ref("incoming","message","message_id")
    steps=start+[
        step("send","send",{"text":challenge+":request"},phase="setup"),
        capture("incoming","message",before,[
            exact(["update","message","chat_id"],uid),exact(["update","message","sender_id"],uid),
            exact(["update","message","text"],challenge+":request")],phase="setup"),
        step("reply","bot_actor_send",{"chat_id":uid,"reply_to":incoming,
            "text":challenge+":ready","inline_keyboard":[[{"text":"Confirm","callback_data":challenge}]]},
            phase="setup"),
        step("seen","wait_event",{"after":before,"timeout_seconds":seconds,"match":{
            "kind":"message","outgoing":False,"reply_to":sent,"text":challenge+":ready"}},phase="setup"),
        step("click","click",{"message_id":umid,"row":0,"column":0,
            "callback_key":ref("seen","result","buttons",0,0,"callback_key")},lane="user"),
        capture("callback","callback_query",cursor_ref("incoming"),[
            exact(["update","sender_id"],uid),exact(["update","callback_data"],challenge),
            exact(["update","message","chat_id"],uid),exact(["update","message","message_id"],bmid)],lane="bot"),
        step("answer","bot_actor_answer_callback",{"chat_id":uid,"message_id":bmid,
            "callback_query_id":update_ref("callback","callback_query_id"),
            "update_key":key_ref("callback"),"text":"Confirmed"},lane="bot"),
        asserted("bot_ack",ref("answer","result","callback_answered"),True,lane="bot"),
        step("edit","bot_actor_edit",{"chat_id":uid,"message_id":bmid,
            "text":challenge+":done","inline_keyboard":[]},lane="bot"),
        step("observed_edit","wait_event",{"after":ref("seen","result","seq"),"timeout_seconds":seconds,
            "match":{"kind":"edit","message_id":umid,"text":challenge+":done","buttons":[]}},lane="user"),
        asserted("user_ack",ref("click","result","callback_acknowledged"),True,lane="user"),
        step("cleanup_reply","bot_actor_delete",{"chat_id":uid,"message_id":bmid},phase="teardown",
            when={"actual":ref("reply","ok"),"equals":True}),
        step("cleanup_send","delete_message",{"message_id":sent,"revoke":True},phase="teardown",
            when={"actual":ref("send","ok"),"equals":True})]
    if not webhook:
        steps.append(step("final_queue","bot_actor_updates_peek",phase="teardown"))
    return {"run_id":run_id,"steps":steps}
