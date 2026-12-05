# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Provider-boundary tests for conversion, reaction policy and linked chats."""
import copy
import unittest

from telethon import functions,types,errors
from telyx.config import AccountAccess
from telyx.core import Core
from telyx.peers import peer_id,matches_context
from test_chat_management import channel_full,basic_full,ACCOUNT,PHOTO
from test_peer_contexts import ContextTests,NativeContextSession,GROUP,CHANNEL,SUPERGROUP,OTHER_CHANNEL


class NativeChatExtensionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ContextTests.asyncSetUp
    asyncTearDown=ContextTests.asyncTearDown
    call=ContextTests.call

    def grant(self,mode="full_management",**kwargs):
        self.core.accounts["alice"].ai_access=AccountAccess(mode=mode,**kwargs)

    def fixture(self,mode="normal"):
        self.grant()
        entities={peer_id(x):copy.deepcopy(x) for x in (GROUP,CHANNEL,SUPERGROUP,OTHER_CHANNEL)}
        old=entities[peer_id(GROUP)]
        broadcast=entities[peer_id(CHANNEL)]
        group=entities[peer_id(SUPERGROUP)]
        other=entities[peer_id(OTHER_CHANNEL)]
        replacement=types.Channel(777,"Migrated fixture",PHOTO,None,megagroup=True,creator=True,access_hash=70)
        replacement_mid=peer_id(replacement)
        entities[replacement_mid]=replacement
        before={mid:channel_full(e,"Fixture") if isinstance(e,types.Channel)
                else basic_full(e,"Fixture",[types.ChatParticipantCreator(101)])
                for mid,e in entities.items()}
        for snapshot in before.values():
            snapshot.full_chat.available_reactions=types.ChatReactionsAll(allow_custom=True)
            snapshot.full_chat.reactions_limit=3
        before[peer_id(broadcast)].full_chat.paid_reactions_available=True
        writes=[]
        calls=[]
        original=self.client.get_entity.side_effect
        async def entity(selector):
            if selector in entities:
                return copy.deepcopy(entities[selector])
            return original(selector)
        self.client.get_entity.side_effect=entity
        def full(mid):
            value=copy.deepcopy(before[mid])
            value.chats=[copy.deepcopy(entities[mid])]
            return value
        def raw(marked):
            return entities[marked].id if marked is not None else None
        def set_links(channel,discussion):
            before[channel].full_chat.linked_chat_id=raw(discussion)
            if discussion is not None:
                before[discussion].full_chat.linked_chat_id=raw(channel)
        async def native(req):
            calls.append(req)
            if isinstance(req,functions.messages.GetChatsRequest):
                self.assertEqual(req.id,[old.id])
                return types.messages.Chats([copy.deepcopy(old)])
            if isinstance(req,functions.messages.GetFullChatRequest):
                return full(peer_id(types.PeerChat(req.chat_id)))
            if isinstance(req,functions.channels.GetFullChannelRequest):
                if writes and mode=="readback_lost":
                    raise ConnectionError()
                return full(peer_id(req.channel))
            writes.append(req)
            bytes(req)
            if mode=="rejected":
                raise errors.ChatAdminRequiredError(None)
            if mode=="lost":
                raise ConnectionError()
            if mode=="unchanged":
                return True
            if isinstance(req,functions.messages.MigrateChatRequest):
                self.assertEqual(req.chat_id,old.id)
                old.migrated_to=types.InputChannel(replacement.id,replacement.access_hash)
                old.deactivated=True
                dest=before[replacement_mid].full_chat
                dest.migrated_from_chat_id=old.id if mode!="bad_migration" else old.id+1
                dest.migrated_from_max_id=91
                return types.Updates([],[],[old,replacement],None,1)
            if isinstance(req,functions.channels.ConvertToGigagroupRequest):
                self.assertEqual(peer_id(req.channel),peer_id(group))
                group.gigagroup=True
                group.megagroup=False
                return True
            if isinstance(req,functions.messages.SetChatAvailableReactionsRequest):
                mid=peer_id(req.peer)
                target=before[mid].full_chat
                target.available_reactions=req.available_reactions
                if req.reactions_limit is not None:
                    target.reactions_limit=req.reactions_limit
                if req.paid_enabled is not None:
                    target.paid_reactions_available=req.paid_enabled
                return True
            if isinstance(req,functions.channels.SetDiscussionGroupRequest):
                src=peer_id(req.broadcast)
                self.assertEqual(src,peer_id(broadcast))
                current=before[src].full_chat.linked_chat_id
                if current is not None:
                    before[peer_id(types.PeerChannel(current))].full_chat.linked_chat_id=None
                dst=None if isinstance(req.group,types.InputChannelEmpty) else peer_id(req.group)
                if dst is not None:
                    previous=before[dst].full_chat.linked_chat_id
                    if previous is not None:
                        before[peer_id(types.PeerChannel(previous))].full_chat.linked_chat_id=None
                set_links(src,dst)
                if mode=="wrong_discussion" and dst is not None:
                    before[dst].full_chat.linked_chat_id=other.id
                return True
            if isinstance(req,functions.channels.ToggleAntiSpamRequest):
                before[peer_id(req.channel)].full_chat.antispam=req.enabled
            elif isinstance(req,functions.channels.ToggleAutotranslationRequest):
                entities[peer_id(req.channel)].autotranslation=req.enabled
            elif isinstance(req,functions.channels.ToggleViewForumAsMessagesRequest):
                before[peer_id(req.channel)].full_chat.view_forum_as_messages=req.enabled
            elif isinstance(req,functions.channels.SetBoostsToUnblockRestrictionsRequest):
                before[peer_id(req.channel)].full_chat.boosts_unrestrict=req.boosts
            elif isinstance(req,functions.messages.TogglePeerTranslationsRequest):
                before[peer_id(req.peer)].full_chat.translations_disabled=req.disabled
            else:
                raise AssertionError(type(req))
            return True
        self.client.side_effect=native
        return entities,before,writes,calls,replacement_mid,set_links

    async def test_native_settings_and_reaction_policy_patch(self):
        entities,before,writes,calls,_,_=self.fixture()
        for target,field,value in (("supergroup","antispam",True),
                ("channel","autotranslation",True),
                ("supergroup","view_forum_as_messages",True),
                ("supergroup","boosts_unrestrict",12),
                ("group","translations_disabled",True)):
            args={"operation_id":field,"field":field,"value":value}
            result=await self.call(target,"chat_configure",**args)
            self.assertTrue(result["ok"],result)
            self.assertEqual(result["result"][field],value)
            self.assertEqual(await self.call(target,"chat_configure",**args),result)
        args={"operation_id":"policy","policy":{"mode":"some","reactions":[
            {"kind":"emoji","emoji":"\u2764\ufe0f"},{"kind":"custom_emoji","document_id":1234}]}}
        result=await self.call("channel","chat_reactions_set",**args)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["reactions"],{"policy":args["policy"],
                         "reactions_limit":3,"paid_enabled":True})
        self.assertIsNone(writes[-1].paid_enabled)
        self.assertIsNone(writes[-1].reactions_limit)
        result=await self.call("channel","chat_reactions_set",operation_id="limit",reactions_limit=22,paid_enabled=False)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["result"]["reactions"],{"policy":args["policy"],"reactions_limit":22,"paid_enabled":False})
        self.assertIsInstance(writes[-1].available_reactions,types.ChatReactionsSome)
        r=await self.call("channel","chat_reactions_set",operation_id="disable",policy={"mode":"none"})
        self.assertEqual(r["result"]["reactions"]["policy"],{"mode":"none"})
        self.assertEqual(len(writes),8)
        invalid=await self.call("channel","chat_reactions_set",operation_id="invalid",
                               policy={"mode":"all","reactions":[{"kind":"emoji","emoji":"a"}]})
        self.assertEqual(invalid["error"]["kind"],"invalid_request")

    async def test_reaction_unknown_snapshot_explicit_replace_and_denial(self):
        _,before,writes,_,_,_=self.fixture()
        target=before[peer_id(CHANNEL)].full_chat
        target.available_reactions=None
        r=await self.call("channel","chat_reactions_set",operation_id="missing",reactions_limit=4)
        self.assertFalse(r["ok"],r)
        self.assertEqual(writes,[])
        r=await self.call("channel","chat_reactions_set",operation_id="explicit",policy={"mode":"all","allow_custom":False})
        self.assertTrue(r["ok"],r)
        self.grant("read_only")
        r=await self.call("channel","chat_reactions_set",operation_id="denied",policy={"mode":"none"})
        self.assertEqual(r["error"]["kind"],"authority_method_denied")
        self.assertEqual(len(writes),1)

    async def test_migration_reciprocal_identity_and_scenario_association(self):
        entities,before,writes,calls,mid,_=self.fixture()
        source=peer_id(GROUP)
        scope={**ACCOUNT,"target":"group"}
        plan={"run_id":"migration-plan","steps":[
            {"id":"convert","action":"chat_convert","scope":scope,"args":{"kind":"supergroup"}},
            {"id":"associate","action":"peer_associate","scope":ACCOUNT,
             "args":{"marked_id":{"$ref":"convert","path":["result","destination_marked_id"]}}},
            {"id":"inspect","action":"chat_inspect","scope":{**ACCOUNT,"target_from":"associate"},"args":{}},
            {"id":"assert","action":"assert","args":{"actual":{"$ref":"inspect","path":["result","marked_id"]},"equals":mid}}
        ]}
        result=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(result["ok"],result)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),result)
        self.assertEqual(self.core.accounts["alice"].targets["group"].peer_id,source)
        self.assertEqual(len(writes),1)
        r=await self.call("group","chat_convert",operation_id="already",kind="supergroup")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(r["result"]["destination_marked_id"],mid)
        self.assertFalse(r["result"]["local_association_changed"])
        self.assertEqual(r["result"]["migrated_from_max_id"],91)
        self.assertEqual(len(writes),1)
        r=await self.call("group","chat_links")
        self.assertEqual(r["result"]["peers"],[{"relation":"migrated_to","marked_id":mid}])

    async def test_gigagroup_conversion_preserves_marked_identity(self):
        entities,_,writes,_,_,_=self.fixture()
        args={"operation_id":"gigagroup","kind":"gigagroup"}
        r=await self.call("supergroup","chat_convert",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["destination_marked_id"],peer_id(SUPERGROUP))
        self.assertEqual(r["result"]["destination_kind"],"gigagroup")
        self.assertEqual(await self.call("supergroup","chat_convert",**args),r)
        self.assertEqual(len(writes),1)
        r=await self.call("supergroup","chat_convert",operation_id="already",kind="gigagroup")
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.session.targets.clear()
        r=await self.call("supergroup","chat_inspect")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["peer"]["kind"],"gigagroup")
        self.assertTrue(matches_context(self.core.accounts["alice"].targets["supergroup"],
                                       entities[peer_id(SUPERGROUP)],101))

    async def test_conversion_unknown_effect_and_restart_recovery(self):
        for mode in ("bad_migration","readback_lost","lost","unchanged","rejected"):
            self.session.targets.clear()
            _,_,writes,_,mid,_=self.fixture(mode)
            args={"operation_id":mode,"kind":"supergroup"}
            r=await self.call("group","chat_convert",**args)
            self.assertEqual(r["outcome"],"provider_rejected" if mode=="rejected" else "outcome_unknown",r)
            if mode in ("bad_migration","readback_lost"):
                self.assertEqual(r["progress"]["destination_marked_id"],mid)
            self.assertEqual(await self.call("group","chat_convert",**args),r)
            self.assertEqual(len(writes),1)
        await self.core.close()
        self.core=Core(self.state,adapter=NativeContextSession)
        self.session=self.core.sessions["alice"]
        self.client=self.session.fake
        self.grant()
        recovered=await self.call("group","chat_convert",operation_id="bad_migration",kind="supergroup")
        self.assertEqual(recovered["progress"]["destination_marked_id"],mid)
        self.client.assert_not_awaited()

    async def test_link_switch_unlink_and_native_relationship_projection(self):
        entities,before,writes,_,_,set_links=self.fixture()
        channel,group,other=map(peer_id,(CHANNEL,SUPERGROUP,OTHER_CHANNEL))
        set_links(other,group)
        args={"operation_id":"link","group_id":group}
        r=await self.call("channel","chat_discussion_set",**args)
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["affected_peer_ids"],sorted([group,other]))
        self.assertEqual(await self.call("channel","chat_discussion_set",**args),r)
        self.assertIsNone(before[other].full_chat.linked_chat_id)
        self.assertEqual((await self.call("channel","chat_links"))["result"]["peers"],
                         [{"relation":"discussion","marked_id":group}])
        self.assertEqual((await self.call("supergroup","chat_links"))["result"]["peers"],
                         [{"relation":"discussion","marked_id":channel}])
        r=await self.call("channel","chat_discussion_set",operation_id="unlink",group_id=None)
        self.assertTrue(r["ok"],r)
        self.assertIsInstance(writes[-1].group,types.InputChannelEmpty)
        self.assertIsNone(before[group].full_chat.linked_chat_id)
        r=await self.call("channel","chat_discussion_set",operation_id="no-op",group_id=None)
        self.assertEqual(r["result"]["transition"],"already_in_requested_state")
        self.assertEqual(len(writes),2)

    async def test_link_authority_scope_unknown_outcome_and_replay(self):
        channel,group,other=map(peer_id,(CHANNEL,SUPERGROUP,OTHER_CHANNEL))
        _,_,writes,_,_,set_links=self.fixture()
        set_links(other,group)
        self.grant("custom_access",methods=["chat_discussion_set","chat_links"],peer_ids=[channel,group])
        r=await self.call("channel","chat_discussion_set",operation_id="denied-old",group_id=group)
        self.assertFalse(r["ok"],r)
        self.assertEqual(r["error"]["kind"],"authority_peer_denied")
        self.assertEqual(writes,[])
        r=await self.call("supergroup","chat_links")
        self.assertEqual(r["result"]["peers"],[])
        self.assertTrue(r["result"]["peer_selection_partial"])
        self.session.targets.clear()
        _,_,writes,_,_,set_links=self.fixture("wrong_discussion")
        set_links(other,group)
        args={"operation_id":"uncertain","group_id":group}
        r=await self.call("channel","chat_discussion_set",**args)
        self.assertEqual(r["outcome"],"outcome_unknown",r)
        self.assertEqual(r["progress"]["affected_peer_ids"],sorted([group,other]))
        self.assertEqual(await self.call("channel","chat_discussion_set",**args),r)
        self.assertEqual(len(writes),1)
        self.grant("custom_access",methods=["chat_discussion_set","operation"],peer_ids=[channel,group])
        replay=await self.call("channel","chat_discussion_set",**args)
        self.assertEqual(replay["error"]["kind"],"authority_peer_denied")
        recovered=await self.call("channel","operation",operation_id="uncertain")
        self.assertEqual(recovered["error"]["kind"],"authority_peer_denied")

    async def test_monoforum_parent_and_community_reference_no_secret(self):
        entities,before,_,_,_,_=self.fixture()
        channel=peer_id(CHANNEL)
        entities[channel].linked_monoforum_id=901
        entities[channel].linked_community_id=902
        r=await self.call("channel","chat_links")
        self.assertTrue(r["ok"],r)
        self.assertEqual(r["result"]["peers"],[
            {"relation":"monoforum","marked_id":peer_id(types.PeerChannel(901))},
            {"relation":"community","marked_id":peer_id(types.PeerChannel(902))}])
        self.assertNotIn("access_hash",str(r))


del ContextTests
