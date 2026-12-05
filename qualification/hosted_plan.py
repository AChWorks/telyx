# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Build deterministic, one-call native qualification plans; no I/O."""
import hashlib


def reference(step,*path):
    return {"$ref":step,"path":list(path)}


def native_plan(scope,run_id,seconds,*,inline=False):
    # A fresh operator-selected run ID makes both native message content
    # and provider result identities specific to this fixture.
    challenge="telyx-lanes:"+hashlib.sha256(run_id.encode()).hexdigest()[:32]
    ref=reference
    def step(name,action,args=None,*,lane=None,phase="main",when=None):
        item={"id":name,"action":action,"args":args or {}}
        if action not in ("assert","fixture"):
            item["scope"]=scope
        if lane:
            item.update(parallel_group="exchange",parallel_lane=lane)
        if phase!="main":
            item["phase"]=phase
        if when is not None:
            item["when"]=when
        return item
    def exact(path,value):
        return {"op":"equals","path":path,"value":value}
    def capture(name,kind,after,conditions,**extra):
        return step(name,"bot_actor_updates_capture",{"wait_seconds":1,"wait_match":{
            "after":after,"timeout_seconds":seconds,"match":{"kind":"bot_update","update_kind":kind},
            "predicate":{"op":"all","conditions":conditions}}},**extra)
    def asserted(name,actual,expected,**extra):
        return step(name,"assert",{"actual":actual,"equals":expected},**extra)
    before=ref("before","result","cursor")
    uid=ref("before","result","user_id")
    start=[step("initial","bot_actor_updates_capture",phase="setup"),
           step("before","checkpoint",phase="setup"),
           step("actor","bot_actor_identity",phase="setup"),
           asserted("actor_match",ref("actor","result","bot_id"),ref("before","result","bot_id"),phase="setup")]
    if inline:
        steps=start+[
            step("query","inline_query_read",{"source_target":scope["target"],"query":challenge},lane="user"),
            capture("native_query","inline_query",before,[
                exact(["update","sender_id"],uid),exact(["update","query"],challenge),
                exact(["update","offset"],"")],lane="bot"),
            step("answer","bot_actor_inline_answer",{"sender_id":uid,
                "query_id":ref("native_query","result","updates",0,"id"),
                "update_key":ref("native_query","result","update_keys",0),
                "articles":[{"id":challenge,"title":"Fixture","text":challenge+":answer"}],
                "cache_time":0,"is_personal":True},lane="bot"),
            asserted("result_id",ref("query","result","results",0,"native_result_id"),challenge),
            step("final_queue","bot_actor_updates_peek",phase="teardown")]
        return {"run_id":run_id,"steps":steps}
    bmid=ref("reply","result","message_id")
    umid=ref("seen","result","message_id")
    sent=ref("send","result","message_id")
    incoming=ref("incoming","result","updates",0,"message","message_id")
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
        capture("callback","callback_query",ref("incoming","result","matched_event","seq"),[
            exact(["update","sender_id"],uid),exact(["update","callback_data"],challenge),
            exact(["update","message","chat_id"],uid),exact(["update","message","message_id"],bmid)],lane="bot"),
        step("answer","bot_actor_answer_callback",{"chat_id":uid,"message_id":bmid,
            "callback_query_id":ref("callback","result","updates",0,"callback_query_id"),
            "update_key":ref("callback","result","update_keys",0),"text":"Confirmed"},lane="bot"),
        asserted("bot_ack",ref("answer","result","callback_answered"),True,lane="bot"),
        step("edit","bot_actor_edit",{"chat_id":uid,"message_id":bmid,
            "text":challenge+":done","inline_keyboard":[]},lane="bot"),
        step("observed_edit","wait_event",{"after":ref("seen","result","seq"),"timeout_seconds":seconds,
            "match":{"kind":"edit","message_id":umid,"text":challenge+":done","buttons":[]}},lane="user"),
        asserted("user_ack",ref("click","result","callback_acknowledged"),True,lane="user"),
        step("cleanup_reply","bot_actor_delete",{"chat_id":uid,"message_id":bmid},phase="teardown",
            when={"actual":ref("reply","ok"),"equals":True}),
        step("cleanup_send","delete_message",{"message_id":sent,"revoke":True},phase="teardown",
            when={"actual":ref("send","ok"),"equals":True}),
        step("final_queue","bot_actor_updates_peek",phase="teardown")]
    return {"run_id":run_id,"steps":steps}
