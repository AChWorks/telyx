# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Additional attribution terms: see NOTICE.
import copy
import hashlib
import datetime as dt
import unittest

from telethon import errors, functions, types
from telyx.config import AccountAccess
from telyx.peers import peer_id
from fixture_peers import ContextFixture, SELF, HUMAN, CHANNEL, OTHER_CHANNEL
from fixture_core import SCOPE
from fixture_scenarios import step, ref
from telyx.native_updates import normalize
from telyx.telegram import provider_error
from fixture_media import CONTENT, CONTENT64, photo, document

NOW = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
S = functions.stories
AUDIENCE = [{"kind": "allow_contacts"}]

class StoryTests(ContextFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.core.accounts["alice"].ai_access = AccountAccess(mode="full_management")
        self.client._no_updates = False
        self.items = {}
        self.pointers = {}
        self.effects = []
        self.uploads = []
        self.remaining = 5
        self.fail = None
        self.client.side_effect = self.native
        self.client.upload_file.side_effect = self.upload

    async def upload(self, stream, *, file_name, file_size):
        content = stream.read()
        self.assertEqual(len(content), file_size)
        self.uploads.append(content)
        if self.fail == "upload":
            raise ConnectionError("fixture")
        return types.InputFile(9, 1, file_name, "hash")

    def owner(self, peer):
        return SELF.id if isinstance(peer, types.InputPeerSelf) else peer_id(peer)

    def native_peer(self, owner):
        return types.PeerUser(owner) if owner > 0 else types.PeerChannel(-owner-10**12)

    def item(self, mid=1, *, media=None, privacy=None, **kw):
        defaults = dict(caption="story", entities=[], privacy=[types.PrivacyValueAllowContacts()]
                        if privacy is None else privacy, pinned=False, noforwards=False, out=True)
        defaults.update(kw)
        return types.StoryItem(mid,NOW,NOW+dt.timedelta(days=1),media or photo(),**defaults)

    def rows(self, owner):
        return self.items.setdefault(owner, {})

    def privacy(self, rules):
        result = []
        for rule in rules:
            if isinstance(rule, types.InputPrivacyValueAllowContacts):
                result.append(types.PrivacyValueAllowContacts())
            elif isinstance(rule, types.InputPrivacyValueAllowAll):
                result.append(types.PrivacyValueAllowAll())
            elif isinstance(rule, types.InputPrivacyValueAllowUsers):
                result.append(types.PrivacyValueAllowUsers([u.user_id for u in rule.users]))
            else:
                raise AssertionError(type(rule))
        return result

    def response(self, owner, item, *extra):
        return types.Updates([*extra,types.UpdateStory(self.native_peer(owner),copy.deepcopy(item))],[],[],NOW,0)

    async def native(self, req):
        bytes(req)
        owner=self.owner(req.peer)
        rows=self.rows(owner)
        if isinstance(req,S.CanSendStoryRequest):
            if self.fail=="eligibility":
                raise errors.PremiumAccountRequiredError(req)
            return types.stories.CanSendStoryCount(self.remaining)
        if isinstance(req,S.GetStoriesByIDRequest):
            if self.fail=="readback" and self.effects:
                raise ConnectionError("fixture")
            return types.stories.Stories(len(rows),[copy.deepcopy(rows.get(i,types.StoryItemDeleted(i))) for i in req.id],[],[])
        if isinstance(req,S.GetPeerStoriesRequest):
            return types.stories.PeerStories(types.PeerStories(self.native_peer(owner),
                [copy.deepcopy(i) for i in rows.values()],max_read_id=self.pointers.get(owner,0)),[],[])
        if isinstance(req,(S.GetStoriesArchiveRequest,S.GetPinnedStoriesRequest)):
            items=sorted(rows.values(),key=lambda i:i.id,reverse=True)
            if isinstance(req,S.GetPinnedStoriesRequest):
                items=[i for i in items if i.pinned]
            page=[copy.deepcopy(i) for i in items if not req.offset_id or i.id<req.offset_id][:req.limit]
            return types.stories.Stories(len(items),page,[],[])
        if isinstance(req,S.GetStoriesViewsRequest):
            return types.stories.StoryViews([types.StoryViews(9,has_viewers=True,reactions_count=2)],[])
        if isinstance(req,S.GetStoryViewsListRequest):
            return types.stories.StoryViewsList(1,9,0,2,[types.StoryView(HUMAN.id,NOW)],[],[])
        if isinstance(req,S.GetStoryReactionsListRequest):
            return types.stories.StoryReactionsList(1,[types.StoryReaction(types.PeerUser(HUMAN.id),NOW,types.ReactionEmoji("👍"))],[],[])
        self.effects.append(req)
        if self.fail=="submit":
            raise ConnectionError("fixture")
        if isinstance(req,S.SendStoryRequest):
            mid=max(rows,default=0)+1
            item=self.item(mid,caption=req.caption,entities=req.entities or [],privacy=self.privacy(req.privacy_rules),
                           pinned=req.pinned,noforwards=req.noforwards)
            rows[mid]=item
            random_id=req.random_id if self.fail!="wrong_ack" else req.random_id+1
            if self.fail=="mapping_only":
                return types.Updates([types.UpdateStoryID(mid,random_id)],[],[],NOW,0)
            return self.response(owner,item,types.UpdateStoryID(mid,random_id))
        if isinstance(req,S.EditStoryRequest):
            item=rows[req.id]
            if req.caption is not None:
                item.caption=req.caption
                item.entities=req.entities or []
            if req.privacy_rules is not None:
                item.privacy=self.privacy(req.privacy_rules)
            if isinstance(req.media,types.InputMediaUploadedDocument):
                item.media=document(types.DocumentAttributeVideo(2,100,150),mime_type="video/mp4")
            item.edited=True
            return self.response(owner,item)
        if isinstance(req,S.TogglePinnedRequest):
            for i in req.id:
                rows[i].pinned=req.pinned
            return req.id
        if isinstance(req,S.DeleteStoriesRequest):
            for i in req.id:
                rows.pop(i)
            return req.id
        if isinstance(req,S.ReadStoriesRequest):
            self.pointers[owner]=req.max_id
            return [req.max_id]
        if isinstance(req,S.IncrementStoryViewsRequest):
            return True
        raise AssertionError(type(req))

    def send_args(self, op="send", **kw):
        return dict(operation_id=op,filename="story.jpg",content_base64=CONTENT64,
                    kind="photo",privacy_rules=AUDIENCE,caption="story",**kw)

    def result(self, response):
        self.assertTrue(response["ok"], response)
        return response["result"]

    async def test_personal_lifecycle_and_replay(self):
        args=self.send_args(entities=[{"kind":"MessageEntityBold","offset":0,"length":5}],
                            period_seconds=86400)
        sent=self.result(await self.call("saved","story_send",**args))
        self.assertEqual(sent["story"]["story_id"],1)
        self.assertEqual(sent["story"]["privacy"]["rules"],AUDIENCE)
        self.assertEqual(self.result(await self.call("saved","story_send",**args)),sent)
        self.assertEqual(len(self.effects),1)
        self.assertEqual(self.uploads,[CONTENT])
        edited=self.result(await self.call("saved","story_edit",story_id=1,operation_id="edit",
                            caption="new",privacy_rules=[{"kind":"allow_all"}]))
        self.assertEqual(edited["story"]["caption"],"new")
        replaced=self.result(await self.call("saved","story_edit_media",story_id=1,operation_id="media",
                filename="story.mp4",content_base64=CONTENT64,kind="video",
                video_metadata={"duration_seconds":2,"width":100,"height":150}))
        self.assertEqual(replaced["story"]["caption"],"new")
        self.assertEqual(replaced["story"]["media"]["kind"],"video")
        self.result(await self.call("saved","story_pin_set",story_id=1,operation_id="pin",pinned=True))
        pinned=self.result(await self.call("saved","story_pinned_list"))
        self.assertEqual([i["story_id"] for i in pinned["stories"]],[1])
        deleted=self.result(await self.call("saved","story_delete",story_id=1,operation_id="delete"))
        self.assertTrue(deleted["absent_from_exact_native_read"])
        self.assertEqual(len(self.effects),5)

    async def test_observations_and_explicit_read_view_effects(self):
        self.rows(HUMAN.id)[1]=self.item(1,out=False)
        self.rows(HUMAN.id)[2]=self.item(2,out=False)
        for method,args in [("story_active_list",{}),("story_read",{"story_id":1}),
                            ("story_views_read",{"story_id":1})]:
            self.result(await self.call("human",method,**args))
        self.assertEqual(self.effects,[])
        viewed=self.result(await self.call("human","story_record_view",story_id=1,operation_id="view"))
        self.assertTrue(viewed["view_acknowledged"])
        self.assertFalse(viewed["counter_delta_verified"])
        read=self.result(await self.call("human","story_mark_read",max_story_id=2,operation_id="read"))
        self.assertEqual(read["max_read_id"],2)
        self.assertEqual(len(self.effects),2)
        self.result(await self.call("human","story_mark_read",max_story_id=2,operation_id="read-again"))
        self.assertEqual(len(self.effects),2)

    async def test_channel_and_viewer_scoping(self):
        args=self.send_args()
        args["privacy_rules"]=[]
        sent=self.result(await self.call("channel","story_send",**args))
        self.assertEqual(sent["marked_id"],peer_id(CHANNEL))
        interactions=self.result(await self.call("channel","story_interactions_list",story_id=1))
        self.assertEqual(interactions["coverage"],"native_channel_reactions_not_viewers")
        self.assertEqual(interactions["affected_peer_ids"],[HUMAN.id])
        personal=self.result(await self.call("saved","story_interactions_list",story_id=1))
        self.assertEqual(personal["coverage"],"native_owner_viewers")
        self.assertEqual(len(self.effects),1)

    async def test_failure_boundaries_and_replay(self):
        for failure,expected in [("eligibility","not_submitted"),("upload","not_submitted"),
                                 ("submit","outcome_unknown"),("wrong_ack","outcome_unknown"),
                                 ("readback","outcome_unknown")]:
            self.fail=failure
            args=self.send_args(failure)
            response=await self.call("saved","story_send",**args)
            self.assertFalse(response["ok"],response)
            self.assertEqual(response["outcome"],expected,response)
            num=len(self.effects)
            replay=await self.call("saved","story_send",**args)
            self.assertEqual(replay["outcome"],expected,replay)
            self.assertEqual(len(self.effects),num)

    async def test_no_slots(self):
        self.remaining=0
        eligibility=self.result(await self.call("saved","story_can_send"))
        self.assertFalse(eligibility["eligible"])
        result=await self.call("saved","story_send",**self.send_args())
        self.assertFalse(result["ok"],result)
        self.assertEqual(result["outcome"],"not_submitted")
        self.assertEqual(self.effects,[])
        self.assertEqual(self.uploads,[])

    async def test_archive_continuation(self):
        for i in range(1,4):
            self.rows(SELF.id)[i]=self.item(i)
        first=self.result(await self.call("saved","story_archive_list",limit=2))
        self.assertEqual(first["next_offset_id"],2)
        self.assertFalse(first["complete"])
        last=self.result(await self.call("saved","story_archive_list",limit=2,offset_id=2))
        self.assertEqual([i["story_id"] for i in last["stories"]],[1])
        self.assertEqual(last["next_offset_id"],1)

    async def test_invalid_audience_no_effect(self):
        args=self.send_args()
        args["privacy_rules"]=[]
        result=await self.call("saved","story_send",**args)
        self.assertFalse(result["ok"],result)
        args["operation_id"]="channel-rules"
        args["privacy_rules"]=AUDIENCE
        result=await self.call("channel","story_send",**args)
        self.assertFalse(result["ok"],result)
        self.assertEqual(self.effects,[])
        self.assertEqual(self.uploads,[])

    async def test_mapping_only_and_provider_rejections(self):
        self.fail="mapping_only"
        self.result(await self.call("saved","story_send",**self.send_args()))
        req=S.CanSendStoryRequest(types.InputPeerSelf())
        for ident in ("BOOSTS_REQUIRED","STORIES_TOO_MUCH","STORY_SEND_FLOOD_WEEKLY_123"):
            error=provider_error(errors.RPCError(req,ident,400),story_effect=True)
            self.assertEqual(error["kind"],"provider_rejected")
            self.assertEqual(error["provider_identifier"],ident)
        self.assertEqual(provider_error(errors.RPCError(req,"UNKNOWN",400),story_effect=True)["kind"],"outcome_unknown")

    async def test_artifact_download_and_send_uses_same_scope(self):
        self.rows(SELF.id)[1]=self.item(1,media=document(types.DocumentAttributeVideo(2,100,150),mime_type="video/mp4"))
        async def download(media, *, file, **options):
            self.assertIsInstance(media,types.MessageMediaDocument)
            file.write(CONTENT)
            return file
        self.client.download_media.side_effect=download
        data=self.result(await self.call("saved","story_download_artifact",story_id=1))
        self.assertEqual(data["story_id"],1)
        self.assertNotIn("message_id",data)
        self.assertEqual(data["artifact"],{"sha256":hashlib.sha256(CONTENT).hexdigest(),"size":len(CONTENT)})
        self.assertEqual(self.effects,[])
        denied=await self.call("human","story_send",operation_id="foreign",filename="story.jpg",
                               kind="photo",privacy_rules=AUDIENCE,artifact=data["artifact"])
        self.assertFalse(denied["ok"],denied)
        replacement=self.result(await self.call("saved","story_edit_media",story_id=1,operation_id="artifact-replace",
            filename="story.mp4",kind="video",artifact=data["artifact"],
            video_metadata={"duration_seconds":2,"width":100,"height":150}))
        self.assertEqual(replacement["story"]["media"]["kind"],"video")
        self.assertEqual(self.uploads,[CONTENT])
        self.rows(SELF.id)[1].noforwards=True
        denied=await self.call("saved","story_download_artifact",story_id=1)
        self.assertEqual(denied["error"]["kind"],"provider_content_protected")
        self.assertEqual(self.client.download_media.call_count,1)

    async def test_scenario_and_related_evidence(self):
        scope={**SCOPE,"target":"saved"}
        plan={"run_id":"story-scenario","steps":[
            step("send","story_send",{"filename":"story.jpg","kind":"photo","content_base64":CONTENT64,
                "privacy_rules":[{"kind":"allow_users","peer_ids":[HUMAN.id]}]},scope),
            step("read","story_read",{"story_id":ref("send","result","story","story_id")},scope)]}
        run=await self.core.dispatch("scenario_run",plan)
        self.assertTrue(run["ok"],run)
        self.assertEqual(run["steps"][0]["response"]["result"]["story"]["story_id"],1)
        self.assertEqual(await self.core.dispatch("scenario_run",plan),run)
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
             methods=["scenario_run","scenario_status","story_send","story_read","story_interactions_list"],
             peer_ids=[SELF.id])
        result=await self.core.dispatch("scenario_run",plan)
        self.assertFalse(result["ok"],result)
        result=await self.call("saved","story_read",story_id=1)
        self.assertEqual(result["error"]["kind"],"authority_peer_denied")
        result=self.result(await self.call("saved","story_interactions_list",story_id=1))
        self.assertEqual(result["interactions"],[])
        self.assertTrue(result["peer_selection_partial"])
        self.assertEqual(len(self.effects),1)

    async def test_read_only_and_explicit_recipient_authority(self):
        self.core.accounts["alice"].ai_access=AccountAccess(mode="read_only")
        self.result(await self.call("saved","story_active_list"))
        denied=await self.call("saved","story_send",**self.send_args())
        self.assertEqual(denied["error"]["kind"],"authority_method_denied")
        self.core.accounts["alice"].ai_access=AccountAccess(mode="custom_access",
             methods=["story_send"],peer_ids=[SELF.id])
        args=self.send_args("audience-denied")
        args["privacy_rules"]=[{"kind":"allow_users","peer_ids":[HUMAN.id]}]
        denied=await self.call("saved","story_send",**args)
        self.assertEqual(denied["error"]["kind"],"authority_peer_denied")
        self.assertEqual(self.effects,[])
        self.assertEqual(self.uploads,[])

    async def test_native_events_not_message_ids(self):
        for update,expected in [(types.UpdateStory(types.PeerUser(SELF.id),self.item()),"story_changed"),
                                (types.UpdateStory(types.PeerUser(SELF.id),types.StoryItemDeleted(1)),"story_deleted"),
                                (types.UpdateReadStories(types.PeerUser(SELF.id),1),"story_read_pointer_changed")]:
            [(owner,event)]=list(normalize(update,SELF.id))
            self.assertEqual(owner,SELF.id)
            self.assertEqual(event["kind"],expected)
            self.assertNotIn("message_id",event)

    async def test_caption_edit_with_omitted_privacy_and_incomplete_change(self):
        item=self.item(1)
        item.privacy=None
        self.rows(SELF.id)[1]=item
        updated=self.result(await self.call("saved","story_edit",story_id=1,operation_id="caption-only",caption="new"))
        self.assertFalse(updated["privacy_preserved_verified"])
        self.assertIsNone(self.effects[-1].privacy_rules)
        denied=await self.call("saved","story_edit",story_id=1,operation_id="unconfirmed-privacy",
                               privacy_rules=[{"kind":"allow_all"}])
        self.assertEqual(denied["outcome"],"not_submitted")
        self.assertEqual(len(self.effects),1)
