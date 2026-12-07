# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Guided operator journeys; provider calls are synthetic at the native boundary."""
import asyncio
import base64
import errno
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from telyx.config import TelyxError
from telyx.operator import Operator
from telyx.operator_content import ContentMenu
from telyx.operator_evidence import EvidenceMenu
from telyx.operator_management import ManagementMenu
from telyx.operator_scenarios import ScenarioFiles, ScenarioMenu, quick_bot_plan
from telyx.operator_values import GuidedValues
from telyx.terminal import Back
from fixture_core import config, SCOPE, private_write
from fixture_terminal import scripted, interactive_script
from fixture_media import CONTENT, document, message
from telethon import types, errors
from telyx.core import Core
from telyx.local_api import PrivateSocket, api_app
from telyx.operator_credentials import CredentialFiles
from telyx.recovery import Recovery, sync_directory
from telyx.scenario import SCENARIO_ACTIONS, ARGUMENTS, step_model
from telyx.provider_catalog import span_entity_kinds
import uvicorn


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        config(self.state)

    def operator(self, inputs="", **kwargs):
        t, output = scripted(inputs)
        return Operator(self.state,t,**kwargs),output

    def test_commerce_actions_are_discoverable_in_the_existing_guided_groups(self):
        from telyx.operator_tasks import TaskMenu, PROFILE, INTERACTIONS, BOT_ACTOR
        cases = (
            (PROFILE, "list owned received star gifts", "account_star_gifts_inventory"),
            (INTERACTIONS, "read paid message stars revenue", "paid_message_revenue_read"),
            (BOT_ACTOR, "read bot stars balance", "bot_actor_stars_balance"),
            (BOT_ACTOR, "list bot stars transactions", "bot_actor_stars_transactions"),
            (BOT_ACTOR, "inspect captured paid media purchase", "bot_actor_paid_media_purchase_read"),
            (BOT_ACTOR, "send priced photo video", "bot_actor_paid_media_send"),
        )
        for group, query, method in cases:
            with self.subTest(method=method):
                matches = [label for label, action in group if action == method]
                self.assertEqual(len(matches), 1)
                scope = {k: SCOPE[k] for k in ("network", "account")} if group is PROFILE else SCOPE
                op, out = self.operator("s\n" + query + "\n1\n0\n")
                menu = TaskMenu(op)
                menu.execute = Mock()
                menu.group("Existing guided group", scope, group)
                menu.execute.assert_called_once_with(method, scope, label=matches[0], select_created=False)

    def test_commerce_guided_reads_use_exact_scope_and_no_mutation(self):
        from telyx.operator_tasks import TaskMenu
        from telyx.models import CORE_METHODS
        account = {k: SCOPE[k] for k in ("network", "account")}
        cases = (
            ("account_star_gifts_inventory", account, {}, []),
            ("paid_message_revenue_read", SCOPE, {"thread_peer_id":77}, []),
            ("bot_actor_stars_balance", SCOPE, {}, []),
            ("bot_actor_stars_transactions", SCOPE, {}, []),
            ("bot_actor_paid_media_purchase_read", SCOPE,
             {"update_key":"a"*64, "transaction_ref":"b"*64}, ["a"*64,"b"*64]),
        )
        for method,scope,expected,inputs in cases:
            with self.subTest(method=method):
                schema = CORE_METHODS[method].model.model_json_schema()
                optional = [k for k in schema["properties"] if k not in schema["required"]]
                if method=="paid_message_revenue_read":
                    optional.remove("thread_peer_id")  # active thread is preselected
                op,out = self.operator("\n".join([*inputs,str(len(optional)+1),""])+"\n")
                op.scope = dict(SCOPE)
                op.topic_context = (dict(SCOPE), {"thread_peer_id":77})
                op.call = Mock(return_value={"ok":True,"result":{"basis":"synthetic_read"}})
                op.perform = Mock()
                TaskMenu(op).execute(method,scope)
                op.call.assert_called_once_with(method,{**scope,**expected})
                op.perform.assert_not_called()
                self.assertIn("synthetic_read",out.getvalue())

    def test_paid_media_guided_nested_sources_cancel_validate_and_apply(self):
        from telyx.operator_tasks import TaskMenu
        from telyx.models import CORE_METHODS
        file = self.state / "fixture.mp4"
        file.write_bytes(CONTENT)
        ref = {"sha256":hashlib.sha256(CONTENT).hexdigest(),"size":len(CONTENT)}
        schema = CORE_METHODS["bot_actor_paid_media_send"].model.model_json_schema()
        optional = [k for k in schema["properties"] if k not in schema["required"]]
        # Photo by provider file ID; video by a scoped local upload.
        media = ["1","1","native-file-id","1","2","3",str(file),"","2"]
        expected = {"chat_id":101,"star_count":3,"media":[
            {"type":"photo","source":{"file_id":"native-file-id"}},
            {"type":"video","source":{"upload":{"filename":"fixture.mp4","artifact":ref}}}
        ]}
        for price,confirmation in ((3,"2"),(0,"2"),(3,"1")):
            with self.subTest(price=price,confirmation=confirmation):
                values = ["101",str(price),*(["3"] if price==0 else []),*media,str(len(optional)+1),confirmation]
                op,out = self.operator("\n".join(values)+"\n")
                op.scope = {**SCOPE,"target":"unrelated"}
                op.topic_context = (dict(SCOPE), {"topic_id":73})
                def stage(method,payload):
                    self.assertEqual(method,"artifact_put")
                    self.assertEqual(payload,{**SCOPE,"artifact":ref,"offset":0,
                                              "content_base64":base64.b64encode(CONTENT).decode()})
                    return {"ok":True,"result":{"status":"complete","artifact":ref}}
                op.call = Mock(side_effect=stage)
                op.perform = Mock(return_value={"ok":True})
                TaskMenu(op).execute("bot_actor_paid_media_send",SCOPE)
                if price==0:
                    self.assertIn("Enter a value at least 1",out.getvalue())
                self.assertIn("explicit Stars price",out.getvalue())
                self.assertIn("does not confirm purchase or settlement",out.getvalue())
                self.assertIn("Destination chat ID: 101 | Price: 3 Stars | Media items: 2",out.getvalue())
                op.call.assert_called_once()
                if confirmation=="1":
                    op.perform.assert_called_once_with("bot_actor_paid_media_send",expected,scope=SCOPE)
                else:
                    op.perform.assert_not_called()
                self.assertEqual(op.scope["target"],"unrelated")

    def test_story_artifact_staging_uses_selected_peer_not_active_topic(self):
        from telyx.operator_tasks import TaskMenu
        from telyx.models import CORE_METHODS
        file = self.state / "fixture.jpg"
        file.write_bytes(CONTENT)
        ref = {"sha256": hashlib.sha256(CONTENT).hexdigest(), "size": len(CONTENT)}
        scope = {**SCOPE, "target": "forum"}
        schema = CORE_METHODS["story_send"].model.model_json_schema()
        names = [k for k in schema["properties"] if k not in {"network","account","target","operation_id"}]
        optional = [k for k in names if k not in schema["required"]]
        # Local file, inferred name, photo, explicit channel audience [].
        optional = [k for k in optional if k not in {"artifact","content_base64"}]
        inputs = ["1",str(file),"","1","2",str(len(optional)+1),"1"]
        op, out = self.operator("\n".join(inputs)+"\n")
        op.scope = {**SCOPE, "target":"other-active-peer"}
        op.topic_context = (scope, {"topic_id":73})
        def stage(method, payload):
            self.assertEqual(method, "artifact_put")
            self.assertEqual(payload, {**scope,"artifact":ref,"offset":0,
                                       "content_base64":base64.b64encode(CONTENT).decode()})
            return {"ok":True,"result":{"status":"complete","artifact":ref}}
        op.call = Mock(side_effect=stage)
        op.perform = Mock(return_value={"ok":True})
        TaskMenu(op).execute("story_send",scope)
        op.call.assert_called_once()
        op.perform.assert_called_once_with("story_send",
            {"filename":"fixture.jpg","kind":"photo","privacy_rules":[],"artifact":ref},scope=scope)
        self.assertEqual(op.scope["target"],"other-active-peer")
        self.assertIn("entire selected peer",out.getvalue())

    def test_grouped_task_account_form_and_cancel(self):
        from telyx.operator_tasks import TaskMenu
        account={"network":"main","account":"alice"}
        op,out=self.operator("1\n1\nFixture\n3\n1\n")
        op.perform=Mock(return_value={"ok":True})
        TaskMenu(op).execute("account_profile_update",account,label="Edit name / bio")
        op.perform.assert_called_once_with("account_profile_update",{"first_name":"Fixture"},scope=account)
        self.assertIn("main / alice",out.getvalue())
        op,_=self.operator("1\n1\n2\n")
        op.topic_context=(SCOPE,{"topic_id":73})
        op.perform=Mock()
        TaskMenu(op).execute("topic_pin",SCOPE,label="Pin topic")
        op.perform.assert_not_called()

    def test_guided_invalid_draft_edit_remove_and_exact_apply(self):
        from telyx.operator_tasks import TaskMenu
        account = {"network":"main","account":"alice"}
        # Finish an empty profile change (invalid), enter a name, review
        # and edit it, add/remove an optional field, then apply once.
        inputs = ["4","1","1","Draft","4","1","1","1","Final",
                  "1","1","Temporary","3","2","2","3","1"]
        op,out = self.operator("\n".join(inputs)+"\n")
        op.perform = Mock(return_value={"ok":True})
        TaskMenu(op).execute("account_profile_update", account)
        op.perform.assert_called_once_with("account_profile_update",{"first_name":"Final"},scope=account)
        self.assertIn("nothing was submitted",out.getvalue())
        self.assertIn("Remove field",out.getvalue())

    def test_task_sections_preserve_catalog_and_scope(self):
        from telyx.operator_tasks import PROFILE, INTERACTIONS, BOT_ACTOR, task_sections
        from collections import Counter
        for group in (PROFILE,INTERACTIONS,BOT_ACTOR):
            self.assertEqual(Counter(group), Counter(action for _,items in task_sections(group) for action in items))
        from telyx.operator_tasks import TaskMenu
        op,out = self.operator("2\n1\n0\n0\n")
        menu = TaskMenu(op)
        menu.execute = Mock()
        menu.group("Bot Actor",SCOPE,BOT_ACTOR)
        menu.execute.assert_called_once_with("bot_actor_stars_balance",SCOPE,label="Read bot Stars balance",select_created=False)
        self.assertIn("Stars & commerce",out.getvalue())

    def test_media_source_failure_recovery_keeps_explicit_source(self):
        from telyx.models import FileContent, BotMediaSource
        ref={"sha256":"a"*64,"size":5}
        stage=Mock(side_effect=[Back(),ref])
        t,out=scripted("1\n/missing.jpg\n\n1\n2\n1\n/found.jpg\nrenamed.jpg\n1\n")
        editor=GuidedValues(t,FileContent.model_json_schema(),artifact=stage)
        props=editor.root["properties"]
        self.assertEqual(editor.fields(list(props),{"filename"}),{"filename":"renamed.jpg","artifact":ref})
        self.assertEqual([call.args[0] for call in stage.call_args_list],
                         [Path("/missing.jpg"),Path("/found.jpg")])
        self.assertIn("staging did not complete",out.getvalue())
        t,out=scripted("2\nftp://invalid\nhttps://example.invalid/photo.jpg\n")
        schema=BotMediaSource.model_json_schema()
        value=GuidedValues(t,schema).value(schema,"Media")
        self.assertEqual(value,{"url":"https://example.invalid/photo.jpg"})
        self.assertIn("Enter an HTTP(S) URL",out.getvalue())

    def test_invalid_home_path_correction_reselection_and_cancel(self):
        from telyx.models import FileContent
        ref={"sha256":"b"*64,"size":4}
        stage=Mock(return_value=ref)
        invalid="~telyx_fixture_no_such_user_8792/file.jpg"
        schema=FileContent.model_json_schema()
        # Invalid path, return to source picker, enter a corrected local file.
        t,out=scripted(f"1\n{invalid}\n\n1\n/found.jpg\n\n1\n")
        editor=GuidedValues(t,schema,artifact=stage)
        self.assertEqual(editor.fields(list(schema["properties"]),{"filename"}),
                         {"filename":"found.jpg","artifact":ref})
        self.assertIn("Could not resolve the local file path",out.getvalue())
        self.assertEqual(stage.call_count,1)
        self.assertEqual(stage.call_args.args[0],Path("/found.jpg"))
        stage.reset_mock()
        t,out=scripted(f"1\n{invalid}\n\n0\n")
        with self.assertRaises(Back):
            GuidedValues(t,schema,artifact=stage).fields(list(schema["properties"]),{"filename"})
        stage.assert_not_called()
        op,out=self.operator("\n")
        op.call=Mock()
        with self.assertRaises(Back):
            op.stage_local_file(Path(invalid),scope=SCOPE)
        self.assertIn("Could not stage the selected regular file",out.getvalue())
        op.call.assert_not_called()

    def test_guided_staging_reference_routes_and_draft_recovery(self):
        from telyx.models import CORE_METHODS
        ref={"sha256":"c"*64,"size":9}
        op,_=self.operator()
        op.target_kind=Mock(return_value="group")
        op.stage_local_file=Mock(return_value=ref)
        reference={"$ref":"first","path":["result","topic_id"]}
        path=Path("/fixture.bin")
        self.assertEqual(op.stage_guided_artifact(path,{"topic_id":reference},
                                                   method="send_media",scope=SCOPE),ref)
        op.stage_local_file.assert_called_once_with(path,scope=SCOPE,context={})
        op.stage_local_file.reset_mock()
        with self.assertRaisesRegex(TelyxError,"guided_artifact_route_unresolved"):
            op.stage_guided_artifact(path,{"thread_peer_id":reference},
                                      method="send_media",scope=SCOPE)
        op.stage_local_file.assert_not_called()

        schema=CORE_METHODS["send_media"].model.model_json_schema()
        names=[name for name in schema["properties"] if name not in {"network","account","target","operation_id"}]
        seed={"caption":"Retained draft","thread_peer_id":77}
        remaining=[name for name in names if name not in {*seed,"filename","artifact","content_base64"}]
        finish=str(len(remaining)+1)
        invalid="~telyx_fixture_no_such_user_8792/file.jpg"
        t,out=scripted("\n".join(["1","/missing.bin","",finish,"2","1",invalid,
                                   "/corrected.bin","",finish])+"\n")
        stage=Mock(side_effect=[Back(),ref])
        editor=GuidedValues(t,schema,artifact=stage)
        result=editor.fields(names,{"filename"},initial=seed)
        self.assertEqual(result,{**seed,"filename":"corrected.bin","artifact":ref})
        self.assertEqual([call.args[0] for call in stage.call_args_list],
                         [Path("/missing.bin"),Path("/corrected.bin")])
        for call in stage.call_args_list:
            self.assertEqual(call.args[1]["thread_peer_id"],77)
            self.assertEqual(call.args[1]["caption"],seed["caption"])
        self.assertIn("Could not resolve the local file path",out.getvalue())

    def test_compact_profile_validation_frames_and_scoped_topic_navigation(self):
        from telyx.operator_tasks import TaskMenu, INTERACTIONS
        account={"network":"main","account":"alice"}
        for cols,rows in ((42,12),(26,8)):
            for decision in ("1","2"):
                with self.subTest(cols=cols,rows=rows,decision=decision):
                    t,out,frames=interactive_script(["4","1","1","Corrected","3",decision],
                                                    columns=cols,rows=rows)
                    op=Operator(self.state,t)
                    op.perform=Mock(return_value={"ok":True})
                    TaskMenu(op).execute("account_profile_update",account)
                    diagnostic=[f for f in frames if "Correct the draft" in f]
                    self.assertTrue(diagnostic,frames)
                    self.assertIn("Code: invalid_request","\n".join(diagnostic))
                    self.assertIn("type: value_error","\n".join(diagnostic))
                    self.assertIn("nothing was submitted"," ".join(" ".join(f.split()) for f in diagnostic))
                    self.assertTrue(any("Optional fields" in f for f in frames[frames.index(diagnostic[-1])+1:]))
                    for frame in out.getvalue().split("\x1b[2J\x1b[H"):
                        self.assertLessEqual(len(frame.splitlines()),rows,repr(frame))
                    if decision=="1":
                        op.perform.assert_called_once_with("account_profile_update",{"first_name":"Corrected"},scope=account)
                    else:
                        op.perform.assert_not_called()
            scope={**SCOPE,"target":"fixture-forum"}
            t,out,frames=interactive_script(["n","p","0"],columns=cols,rows=rows)
            op=Operator(self.state,t)
            op.topic_context=(scope,{"topic_id":73})
            menu=TaskMenu(op)
            menu.execute=Mock()
            menu.group("Native interactions",scope,INTERACTIONS)
            menu.execute.assert_not_called()
            for frame in frames:
                self.assertLessEqual(len(frame.splitlines()),rows,repr(frame))
                self.assertEqual(" ".join(frame.split()).count("main / alice / fixture-forum | Topic #73"),1,repr(frame))

    def test_paid_media_confirmation_redraw_retains_reviewed_intent(self):
        from telyx.models import CORE_METHODS
        from telyx.operator_tasks import TaskMenu
        schema=CORE_METHODS["bot_actor_paid_media_send"].model.model_json_schema()
        optional=[k for k in schema["properties"] if k not in schema["required"]]
        for cols,rows in ((80,24),(42,12),(26,8)):
            for decision in ("1","2"):
                with self.subTest(cols=cols,rows=rows,decision=decision):
                    # Two provider file IDs, no local or remote effect. The
                    # Business route is an applicable optional destination field.
                    inputs=["101","3","1","1","fixture-photo","1","2","1","fixture-video","2",
                            str(optional.index("business_connection_id")+1),"1","fixture-business",
                            str(len(optional)),"wrong",decision]
                    t,out,frames=interactive_script(inputs,columns=cols,rows=rows)
                    op=Operator(self.state,t)
                    op.perform=Mock(return_value={"ok":True})
                    TaskMenu(op).execute("bot_actor_paid_media_send",SCOPE,label="Send priced media")
                    apply_frames=[i for i,f in enumerate(frames) if "1. Apply" in f]
                    self.assertEqual(len(apply_frames),2,frames)
                    first,second=apply_frames
                    review_sets=[frames[:first+1],frames[first+1:second+1]]
                    for review in review_sets:
                        # Ignore pagination furniture, retaining the actual
                        # wrapped warning and route text across page boundaries.
                        content=[]
                        for frame in review:
                            if frame.startswith("Telyx | Review action"):
                                lines=frame.splitlines()[1:]
                                content.extend(line for line in lines if not line.startswith(
                                    ("More (","Enter: continue","cancel","> ")))
                            elif "1. Apply" in frame:
                                content.extend(frame.splitlines())
                        text=" ".join(" ".join(content).split())
                        for fragment in ("Destination chat ID: 101","Price: 3 Stars","Media items: 2",
                                         "purchase or settlement","Business connection ID: fixture-business"):
                            self.assertIn(fragment,text)
                    self.assertIn("Invalid choice"," ".join(frames[first+1:second+1]))
                    for frame in frames[first:second+1]:
                        self.assertLessEqual(len(frame.splitlines()),rows,repr(frame))
                    if decision=="1":
                        op.perform.assert_called_once()
                        self.assertEqual(op.perform.call_args.args[1]["chat_id"],101)
                        self.assertEqual(op.perform.call_args.args[1]["star_count"],3)
                        self.assertEqual(op.perform.call_args.args[1]["business_connection_id"],"fixture-business")
                    else:
                        op.perform.assert_not_called()

    def test_current_session_logout_exact_preview_confirm_and_cancel(self):
        from telyx.operator_tasks import TaskMenu
        account={"network":"main","account":"alice"}
        current={"current":True,"authorization_ref":"a"*64,"device_model":"Lab Device","platform":"Linux"}
        snapshot={"ok":True,"result":{"kind":"session","complete":True,"basis":"native_authorizations",
            "authorizations":[{"current":False,"authorization_ref":"b"*64},current]}}
        for choice in ("1","2"):
            op,out=self.operator("\n"+choice+"\n")
            op.call=Mock(return_value=snapshot)
            op.perform=Mock(return_value={"ok":True})
            TaskMenu(op).logout_current_session(account)
            op.call.assert_called_once_with("account_authorizations_list",{**account,"kind":"session"})
            self.assertIn("Lab Device",out.getvalue())
            self.assertIn("main / alice",out.getvalue())
            self.assertIn("access grants",out.getvalue())
            if choice=="1":
                op.perform.assert_called_once_with("operator_session_logout",{"authorization_ref":"a"*64},scope=account)
            else:
                op.perform.assert_not_called()
        op,_=self.operator()
        op.call=Mock(return_value={"ok":True,"result":{**snapshot["result"],"authorizations":[]}})
        op.perform=Mock()
        with self.assertRaises(TelyxError):
            TaskMenu(op).logout_current_session(account)
        op.perform.assert_not_called()

    def test_private_logout_uses_public_replay_metadata_and_reports_partial_cleanup(self):
        account={"network":"main","account":"alice"}
        op,out=self.operator("\n")
        def invoke(method,payload):
            if method=="capabilities":
                self.assertEqual(payload,{"method":"capabilities"})
                return {"ok":True,"result":{"replay":{"new_id_prefix":"audit:"}}}
            self.assertEqual(method,"operator_session_logout")
            self.assertEqual(payload["authorization_ref"],"a"*64)
            self.assertTrue(payload["operation_id"].startswith("audit:"))
            return {"ok":True,"outcome":"confirmed","operation_id":payload["operation_id"],
                    "result":{"basis":"native_logout_acknowledgement","remote_logout_acknowledged":True,
                              "local_disconnect_confirmed":False,"identity_invalidated":True}}
        op.call=Mock(side_effect=invoke)
        result=op.perform("operator_session_logout",{"authorization_ref":"a"*64},scope=account)
        self.assertTrue(result["ok"])
        self.assertIn("Telegram acknowledged logout",out.getvalue())
        self.assertIn("Local disconnect: unconfirmed",out.getvalue())
        self.assertIn("Local identity invalidation: confirmed",out.getvalue())

    def test_grouped_topic_context_verification_and_scope(self):
        from telyx.operator_tasks import TaskMenu
        op,out=self.operator("2\n73\n\n")
        op.scope=dict(SCOPE)
        op.scoped=Mock(return_value=op.scope)
        op.call=Mock(return_value={"ok":True,"result":{"state":"active"}})
        op.select_topic()
        op.call.assert_called_once_with("topic_read",{**SCOPE,"topic_id":73})
        self.assertEqual(op.topic_arguments(SCOPE),{"topic_id":73})
        self.assertEqual(op.topic_arguments({**SCOPE,"target":"other"}),{})
        self.assertIn("Selected topic #73",out.getvalue())
        op.terminal,_=scripted("1\n1\n1\n")
        op.perform=Mock(return_value={"ok":True})
        TaskMenu(op).execute("topic_pin",SCOPE)
        op.perform.assert_called_once_with("topic_pin",{"topic_id":73,"pinned":True},scope=SCOPE)
        op.terminal,_=scripted("1\n")
        op.select_topic()
        self.assertEqual(op.topic_arguments(SCOPE),{})

    def test_grouped_create_associates_verified_peer(self):
        from telyx.operator_tasks import TaskMenu
        account={"network":"main","account":"alice"}
        op,_=self.operator("4\nPrivate fixture\n3\n1\n1\n\n")
        op.perform=Mock(return_value={"ok":True,"result":{"marked_id":-1000000000102}})
        op.call=Mock(return_value={"ok":True,"result":{"target":"forum"}})
        op.snapshot=Mock()
        TaskMenu(op).execute("chat_create",account,select_created=True)
        op.perform.assert_called_once_with("chat_create",{"kind":"forum","title":"Private fixture"},scope=account)
        op.call.assert_called_once_with("peer_associate",{**account,"marked_id":-1000000000102})
        self.assertEqual(op.scope,{**account,"target":"forum"})

    def test_account_grant_and_wrong_identity_replacement_preserves_registry(self):
        op,_ = self.operator("1\n3\n1\n1\n")
        ManagementMenu(op).account()
        data = json.loads((self.state/"config.json").read_text())
        self.assertEqual(data["accounts"]["alice"]["ai_access"], {"mode":"full_management"})
        old = (self.state/"config.json").read_bytes()
        replacement = self.state/"replacement.session"
        replacement.touch(mode=0o600)
        op,_ = self.operator("1\n2\nreplacement.session\n1\n")

        class Native:
            def __init__(self, account, bind, *args):
                self.bind = bind
            async def account_identity(self):
                raise TelyxError("network_mismatch")
            async def close(self):
                pass

        with patch("telyx.operator_management.TelegramAccount",Native):
            with self.assertRaisesRegex(TelyxError,"network_mismatch"):
                ManagementMenu(op).account()
        self.assertEqual((self.state/"config.json").read_bytes(),old)

    def test_offline_grant_picker_and_cancel(self):
        op,_ = self.operator("1\n3\n3\n1\n")
        ManagementMenu(op).account()
        data = json.loads((self.state/"config.json").read_text())
        self.assertEqual(data["accounts"]["alice"]["ai_access"], {"mode":"read_only"})
        op,_ = self.operator("1\n3\n1\n2\n")
        ManagementMenu(op).account()
        self.assertEqual(json.loads((self.state/"config.json").read_text()),data)

    def test_peer_menu_pagination_selection_and_membership_pending(self):
        from telyx.operator_peers import PeerMenu
        first = {"marked_id":77,"kind":"user","label":"First"}
        second = {"marked_id":-1000000000088,"kind":"broadcast","label":"Second"}
        op,out = self.operator("2\n1\n\n")
        account = {"network":"main","account":"alice"}
        def call(method,payload=None):
            if method == "peer_discover":
                if payload.get("after") is None:
                    return {"ok":True,"result":{"peers":[first],"complete":False,"next_after":77}}
                self.assertEqual(payload["after"],77)
                return {"ok":True,"result":{"peers":[second],"complete":True,"next_after":None}}
            if method == "peer_associate":
                self.assertEqual(payload["marked_id"],second["marked_id"])
                return {"ok":True,"result":{"target":"peer:88"}}
            raise AssertionError(method)
        op.call = call
        op.snapshot = Mock()
        PeerMenu(op).browse(account)
        self.assertEqual(op.scope,{**account,"target":"peer:88"})
        self.assertIn("Next provider page",out.getvalue())
        self.assertIn("membership was not changed",out.getvalue())
        op,out = self.operator("\n")
        op.report({"ok":True,"outcome":"confirmed","result":{"state":"pending_approval","is_member":None}})
        self.assertIn("awaiting approval",out.getvalue())
        self.assertNotIn("Completed successfully",out.getvalue())

    def test_application_selection_reassignment_in_use_removal_and_failure(self):
        files = CredentialFiles(self.state)
        old = Path(files.create_application("Original",1,"synthetic-original-hash"))
        data = json.loads((self.state/"config.json").read_text())
        for account in data["accounts"].values():
            account["api_file"] = str(old)
        private_write(self.state/"config.json",data)
        baseline = (self.state/"config.json").read_bytes()

        op,output = self.operator("2\n3\n\n0\n")
        with self.assertRaises(Back):
            ManagementMenu(op).applications()
        self.assertIn("Application is in use",output.getvalue())
        self.assertTrue(old.exists())
        self.assertEqual((self.state/"config.json").read_bytes(),baseline)

        op,output = self.operator("2\n1\nReplacement\n2\n1\n")
        with (patch.object(op.terminal,"secret",return_value="synthetic-replacement-hash"),
              patch("telyx.config.publish_registry",side_effect=OSError(errno.ENOSPC,"synthetic"))):
            with self.assertRaisesRegex(TelyxError,"credential_registration_unconfirmed") as error:
                ManagementMenu(op).applications()
        retained = Path(error.exception.details["retained_credential_path"])
        self.assertTrue(retained.exists())
        self.assertTrue(old.exists())
        self.assertEqual((self.state/"config.json").read_bytes(),baseline)
        self.assertNotIn("synthetic-replacement-hash",output.getvalue())

        # Recover the already saved application through the actual account
        # editor and reuse selector, without creating a second credential.
        saved = list(files.applications()[0])
        self.assertEqual(len(saved),2)
        choice = saved.index(str(retained))+1
        for account_index in (1,2):
            op,_ = self.operator(f"{account_index}\n1\n2\n{choice}\n1\n")
            ManagementMenu(op).account()
        registry = json.loads((self.state/"config.json").read_text())
        self.assertTrue(all(a["api_file"] == str(retained) for a in registry["accounts"].values()))
        self.assertEqual(len(files.applications()[0]),2)
        self.assertTrue(old.exists())
        self.assertTrue(retained.exists())

        # Exercise cancel and actual local removal, not only an in-use check.
        choice = saved.index(str(old))+2
        op,_ = self.operator(f"{choice}\n3\n2\n0\n")
        with self.assertRaises(Back):
            ManagementMenu(op).applications()
        self.assertTrue(old.exists())
        op,output = self.operator(f"{choice}\n3\n1\n\n0\n")
        with self.assertRaises(Back):
            ManagementMenu(op).applications()
        self.assertIn("Unused application removed locally",output.getvalue())
        self.assertFalse(old.exists())
        self.assertTrue(retained.exists())
        self.assertEqual(json.loads((self.state/"config.json").read_text()),registry)
        self.assertEqual(retained.stat().st_mode & 0o777,0o600)

    def test_register_group_checks_identity_before_publication(self):
        op,_ = self.operator("1\n1\nroom\n-42\n\n1\n")
        class Native:
            def __init__(self, account, bind, *args):
                self.bind = bind
            async def identity(self, target):
                self.bind("user",101)
                self.bind(("target",target),-42)
            async def close(self):
                pass
        with patch("telyx.operator_management.TelegramAccount",Native):
            ManagementMenu(op).add_context()
        account = json.loads((self.state/"config.json").read_text())["accounts"]["alice"]
        self.assertEqual(account["user_id"],101)
        self.assertEqual(account["targets"]["room"],{"kind":"group","peer_id":-42})

    def test_guided_topic_field_in_existing_send_form(self):
        index=1  # Common Send a message shortcut.
        optional=[n for n in step_model("send").model_json_schema()["properties"] if n in ARGUMENTS["send"][1]]
        op,out=self.operator(f"{index}\nforum-send\n1\nFixture\n{optional.index('topic_id')+1}\n1\n42\n{len(optional)}\n")
        op.scope=dict(SCOPE)
        step=ScenarioMenu(op).step([])
        self.assertEqual(step["args"],{"text":"Fixture","topic_id":42})
        self.assertEqual(step["scope"],SCOPE)
        self.assertIn("topic_id",out.getvalue())

    def test_group_search_preserves_scope_and_exact_action(self):
        from telyx.operator_tasks import TaskMenu
        op, out = self.operator("s\nshow recent messages\n1\n0\n")
        menu = TaskMenu(op)
        menu.execute = Mock()
        menu.group("Existing actions", SCOPE,
                   (("Send a message", "send"), ("Read history", "history"),
                    ("Other action", "click")))
        menu.execute.assert_called_once_with("history", SCOPE, label="Read history", select_created=False)
        self.assertIn("Find an action", out.getvalue())
        self.assertIn("Matching actions", out.getvalue())
        op, _ = self.operator("s\nno-such-task-xyz\n2\n0\n")
        menu = TaskMenu(op)
        menu.execute = Mock()
        menu.group("Existing actions", SCOPE, (("Send", "send"), ("History", "history")))
        menu.execute.assert_called_once_with("history", SCOPE, label="History", select_created=False)

    def test_group_search_preserves_canonical_action_with_display_label(self):
        from telyx.operator_tasks import TaskMenu
        op, _ = self.operator("s\nread and advance monoforum read pointer\n1\n0\n")
        menu = TaskMenu(op)
        menu.execute = Mock()
        menu.group("Existing actions", SCOPE,
                   (("Read history", "history"),
                    ("Mark user thread history read", "monoforum_read_history")))
        menu.execute.assert_called_once_with("monoforum_read_history", SCOPE,
            label="Mark user thread history read", select_created=False)

    def test_scenario_action_search_and_complete_catalog(self):
        op, out = self.operator("9\nsend a message to a bot\n1\n")
        self.assertEqual(ScenarioMenu(op).choose_action(), "send")
        self.assertIn("Matching scenario actions", out.getvalue())
        index = sorted(SCENARIO_ACTIONS).index("account_profile_update") + 1
        op, _ = self.operator(f"9\nnot-a-real-method-xyz\n10\n{index}\n")
        self.assertEqual(ScenarioMenu(op).choose_action(), "account_profile_update")
        op, _ = self.operator("9\n\n1\n")
        self.assertEqual(ScenarioMenu(op).choose_action(), "send")

    def test_quick_bot_test_uses_runner_and_explicit_correlation(self):
        op, out = self.operator("/start\nReady\nConfirm\n\n\n1\n\n1\n")
        op.scope = dict(SCOPE)
        op.scoped = Mock(return_value=op.scope)
        menu = ScenarioMenu(op)
        menu.new_run = Mock(return_value={"ok": True})
        self.assertEqual(menu.quick_test(), {"ok": True})
        plan = menu.new_run.call_args.args[0]
        self.assertEqual(menu.new_run.call_args.kwargs, {"confirm": False})
        self.assertEqual(plan, quick_bot_plan(SCOPE, "/start", "Ready", 30, reply=True,
                                               button=(0, 0, "Confirm")))
        self.assertEqual(plan["steps"][2]["args"]["match"]["reply_to"],
                         {"$ref": "send", "path": ["result", "message_id"]})
        self.assertIn("Quick bot test", out.getvalue())
        op, out = self.operator("/start\nReady\n\n2\n1.5\n3\n")
        op.scoped = Mock(return_value=dict(SCOPE))
        menu = ScenarioMenu(op)
        menu.new_run = Mock()
        menu.quick_test()
        menu.new_run.assert_not_called()
        self.assertIn("not proof", out.getvalue())

    def test_guided_scenario_values_references_and_exact_recovery(self):
        op,_ = self.operator("8\nfixture1\n2\n42\n1\n")
        step = ScenarioMenu(op).step([])
        self.assertEqual(step,{"id":"fixture1","action":"fixture","args":{"value":42}})
        # Guided JSON scalar and prior-step reference (no manual JSON).
        t,_ = scripted("2\n1\n1\nresult\n3\n")
        ref = GuidedValues(t,references=["fixture1"]).value({},"Actual")
        self.assertEqual(ref,{"$ref":"fixture1","path":["result"]})
        plan = {"steps":[step,{"id":"check","action":"assert","args":{"actual":ref,"equals":42}}]}
        files = ScenarioFiles(self.state)
        path = files.save("sample",plan)
        previous = json.loads(path.read_text())
        files.save("changed",plan,path,expected=previous)
        with self.assertRaisesRegex(TelyxError,"scenario_plan_changed"):
            files.save("stale",plan,path,expected=previous)
        payload = {"run_id":"run1",**plan}
        retained = files.retain_run(payload)
        self.assertEqual(files.retain_run(payload),retained)
        with self.assertRaisesRegex(TelyxError,"scenario_identity_conflict"):
            files.retain_run({"run_id":"run1","steps":[step]})
        self.assertEqual(files.original("run1"),payload)
        self.assertEqual(retained.stat().st_mode & 0o777,0o600)

    def test_reply_keyboard_and_contact_payload_are_scoped_native_calls(self):
        op,_ = self.operator("1\n")
        op.scope = SCOPE
        op.perform = Mock()
        ContentMenu(op).buttons([{"message_id":9,"buttons":[[
            {"kind":"ButtonTypeDefault","row":0,"column":0,"text":"Reply","button_key":"key"}]]}])
        op.perform.assert_called_once_with("click",{"message_id":9,"row":0,"column":0,"button_key":"key"})
        op,_ = self.operator("1\n+10000000000\nExample\n3\n1\n")
        op.scope = SCOPE
        op.perform = Mock()
        ContentMenu(op).payload()
        op.perform.assert_called_once_with("send_payload",{"payload":{"kind":"contact",
            "phone_number":"+10000000000","first_name":"Example","last_name":"","vcard":""}})

    def test_verified_artifact_export_and_corrupt_chunk_leave_no_file(self):
        content = b"synthetic bytes"
        ref = {"sha256":hashlib.sha256(content).hexdigest(),"size":len(content)}
        result = {"ok":True,"result":{"artifact":ref,"offset":0,"next_offset":len(content),
                  "eof":True,"content_base64":base64.b64encode(content).decode(),
                  "chunk_sha256":ref["sha256"]}}
        op,_ = self.operator("verified.bin\n\n",invoke=Mock(return_value=result))
        op.scope = SCOPE
        EvidenceMenu(op).export_artifact(ref)
        self.assertEqual((self.state/"exports"/"verified.bin").read_bytes(),content)
        result["result"]["chunk_sha256"] = "0"*64
        op,_ = self.operator("corrupt.bin\n",invoke=Mock(return_value=result))
        op.scope = SCOPE
        with self.assertRaisesRegex(TelyxError,"artifact_integrity_mismatch"):
            EvidenceMenu(op).export_artifact(ref)
        self.assertFalse((self.state/"exports"/"corrupt.bin").exists())
        self.assertFalse(list((self.state/"exports").glob(".export-*")))

class ConnectedWorkflowTests(unittest.IsolatedAsyncioTestCase):
    """Actual Terminal, Core, Unix HTTP and journal; only Telegram I/O is synthetic."""
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        config(self.state)
        self.client = AsyncMock(return_value=SimpleNamespace(test_mode=False))
        self.client.is_connected = Mock(return_value=True)
        self.client.add_event_handler = Mock()
        self.client.get_me.return_value = types.User(id=101,bot=False)
        self.client.get_entity.return_value = types.User(id=202,bot=True,username="synthetic_bot")
        self.client.get_messages.return_value = []
        self.native = patch("telyx.telegram.native_client",return_value=self.client)
        self.native.start()
        self.addCleanup(self.native.stop)
        self.sequence = 100
        self.uploads = []
        self.client.send_message.side_effect = self.send
        self.client.send_file.side_effect = self.upload
        self.core = self.server = self.task = self.listener = None
        await self.start()

    async def send(self, peer, text, **kwargs):
        self.assertEqual(peer.id,202)
        self.sequence += 1
        result = message(mid=self.sequence,text=text)
        result.entities = kwargs.get("formatting_entities")
        return result

    async def upload(self, peer, stream, **kwargs):
        self.assertEqual(peer.id,202)
        content = stream.read()
        self.uploads.append((stream.name,content,kwargs))
        self.sequence += 1
        result = message(document(types.DocumentAttributeFilename(file_name=stream.name),
                                  size=len(content)),mid=self.sequence,text=kwargs["caption"])
        result.entities = kwargs.get("formatting_entities")
        return result

    async def start(self):
        self.core = Core(self.state)
        self.listener = PrivateSocket(self.state/"api.sock")
        self.server = uvicorn.Server(uvicorn.Config(api_app(self.core),lifespan="off",
                                                   log_level="warning",access_log=False))
        self.task = asyncio.create_task(self.server.serve(sockets=[self.listener.sock]))
        async with asyncio.timeout(10):
            while not self.server.started:
                self.assertFalse(self.task.done())
                await asyncio.sleep(.02)

    async def stop(self):
        if self.server is not None:
            self.server.should_exit = True
            await asyncio.wait_for(self.task,10)
            self.listener.close()
            self.server = self.task = self.listener = None
        if self.core is not None:
            await self.core.close()
            self.core = None

    async def asyncTearDown(self):
        await self.stop()

    def operator(self, values, *, scope=SCOPE):
        terminal,output = scripted("\n".join(values)+"\n")
        op = Operator(self.state,terminal)
        if scope is not None:
            op.scope = dict(scope)
        return op,output

    async def run_menu(self, values, *, scope=SCOPE):
        op,output = self.operator(values,scope=scope)
        self.assertEqual(await asyncio.to_thread(op.run),0)
        return op,output.getvalue()

    async def test_guided_formatted_content_media_and_failure_recovery(self):
        bold = str(span_entity_kinds().index("MessageEntityBold")+1)
        # First span splits the surrogate pair; the editor rejects it and
        # then builds an exact valid native span through the existing schema.
        op,out = await self.run_menu(["3","2","6","1","A\U0001f600B",
            "1","1","2","1",bold,"1","1","1","2",bold,"2","","0","0","0"])
        self.assertIn("Invalid formatting span",out)
        self.assertIn("Completed successfully",out)
        self.assertEqual(self.client.send_message.await_count,1)
        entity = self.client.send_message.call_args.kwargs["formatting_entities"][0]
        self.assertIsInstance(entity,types.MessageEntityBold)
        self.assertEqual((entity.offset,entity.length),(1,2))
        sent = await self.core.dispatch("operation",op.last_operation)
        self.assertTrue(sent["ok"],sent)
        self.assertEqual(sent["result"]["entities"],[{"kind":"MessageEntityBold","offset":1,"length":2}])
        self.assertEqual(Recovery(self.state).records("operation"),([],0))

        path = self.state/"fixture.bin"
        path.write_bytes(CONTENT)
        media = ["3","2","7","1",str(path),"File","2","1","1","0","4",bold,"2","2","1"]
        # Cancelling at the final prompt may retain a staged artifact but must
        # not send it. The same file can then be used through the real API.
        await self.run_menu([*media,"2","0","0","0"])
        self.assertFalse(self.uploads)
        op,out = await self.run_menu([*media,"1","","0","0","0"])
        self.assertIn("Completed successfully",out)
        self.assertEqual(len(self.uploads),1)
        filename,content,options = self.uploads[0]
        self.assertEqual((filename,content),("fixture.bin",CONTENT))
        self.assertTrue(options["force_document"])
        self.assertEqual((options["formatting_entities"][0].offset,
                          options["formatting_entities"][0].length),(0,4))
        media_result = await self.core.dispatch("operation",op.last_operation)
        self.assertTrue(media_result["ok"],media_result)
        self.assertEqual(media_result["intent"]["content_sha256"],hashlib.sha256(CONTENT).hexdigest())
        self.assertEqual(media_result["result"]["media"]["size"],len(CONTENT))

        # Real terminal report on a provider rejection; no unknown retry.
        self.client.send_message.side_effect = errors.ChatWriteForbiddenError(request=None)
        op,out = await self.run_menu(["3","2","6","1","rejected","2","","0","0","0"])
        self.assertIn("provider_rejected",out)
        self.assertEqual((await self.core.dispatch("operation",op.last_operation))["outcome"],"provider_rejected")
        self.assertEqual(Recovery(self.state).records("operation"),([],0))
        async def mismatched(peer, stream, **kwargs):
            result = await self.upload(peer,stream,**kwargs)
            wrong = message(result.media, mid=result.id, peer=999, text=result.raw_text)
            wrong.entities = result.entities
            return wrong
        self.client.send_file.side_effect = mismatched
        op,out = await self.run_menu([*media,"1","","0","0","0"])
        self.assertIn("unconfirmed_media_send_result",out)
        self.assertEqual((await self.core.dispatch("operation",op.last_operation))["outcome"],"outcome_unknown")
        entries,_ = Recovery(self.state).records("operation")
        self.assertEqual(len(entries),1)
        self.assertEqual(entries[0][1]["operation_id"],op.last_operation["operation_id"])
        self.assertEqual(len(self.uploads),2)

    async def test_guided_author_execute_interrupt_and_exact_restart_recovery(self):
        send_index = "1"
        assert_index = "6"
        # Complete a guided plan, with an actual typed reference to the
        # response of a previous native send. Fail only the step-state write.
        optional=[n for n in step_model("send").model_json_schema()["properties"] if n in ARGUMENTS["send"][1]]
        inputs = ["4","3","Connected journey","1",send_index,"first","1","scenario text",str(len(optional)+1),
                  "1",assert_index,"check","2","1","1","result","1","text","3",
                  "1","1","1","scenario text","2","4","","1","","0"]
        with patch.object(self.core.scenarios.store,"finish_step",side_effect=OSError(errno.EIO,"synthetic")):
            _,out = await self.run_menu(inputs)
        self.assertIn("interrupted",out)
        self.assertEqual(self.client.send_message.await_count,1)
        files = ScenarioFiles(self.state)
        retained = files.records("scenario-run-plans")
        self.assertEqual(len(retained),1)
        path,payload = retained[0]
        run_id = payload["run_id"]
        self.assertEqual(payload["steps"][1]["args"]["actual"],{"$ref":"first","path":["result","text"]})
        before = path.read_bytes()
        self.assertEqual((await self.core.dispatch("scenario_status",{"run_id":run_id}))["status"],"interrupted")
        self.assertEqual(len(Recovery(self.state).records("scenario")[0]),1)
        await self.stop()
        await self.start()
        _,out = await self.run_menu(["4","6","1","","1","","0"])
        self.assertIn("Completed successfully",out)
        result = await self.core.dispatch("scenario_status",{"run_id":run_id})
        self.assertEqual(result["status"],"passed",result)
        self.assertEqual(self.client.send_message.await_count,1)
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(Recovery(self.state).records("scenario"),([],0))

    async def test_retained_run_requires_directory_durability_on_both_paths(self):
        payload = {"run_id":"retained", "steps":[{"id":"send","action":"send",
                    "scope":SCOPE,"args":{"text":"durable"}}]}
        root = self.state/"scenario-run-plans"
        op,_ = self.operator([""])
        menu = ScenarioMenu(op)
        real_sync = sync_directory
        sync_attempts = []
        def failed_sync(path):
            if path == root:
                sync_attempts.append(path)
                raise OSError(errno.EIO,"synthetic")
            return real_sync(path)
        with patch("telyx.operator_scenarios.sync_directory",side_effect=failed_sync):
            with self.assertRaises(OSError):
                await asyncio.to_thread(menu.execute,payload)
            paths = list(root.glob("*.json"))
            self.assertEqual(len(paths),1)
            before = paths[0].read_bytes()
            with self.assertRaisesRegex(TelyxError,"scenario_identity_conflict"):
                await asyncio.to_thread(menu.execute,{**payload,"steps":[{"id":"other","action":"fixture","args":{"value":1}}]})
            with self.assertRaises(OSError):
                await asyncio.to_thread(menu.execute,payload)
        self.assertEqual(len(sync_attempts),2)
        self.assertFalse(self.client.send_message.await_count)
        self.assertEqual(paths[0].read_bytes(),before)
        self.assertIsNone(self.core.scenarios.store.run("retained"))
        await self.stop()
        await self.start()
        op,_ = self.operator([""])
        result = await asyncio.to_thread(ScenarioMenu(op).execute,payload)
        self.assertTrue(result["ok"],result)
        self.assertEqual(paths[0].read_bytes(),before)
        self.assertEqual(self.client.send_message.await_count,1)

    async def test_evidence_browsing_export_retention_cancel_and_apply(self):
        old = await self.core.dispatch("send",{**SCOPE,"operation_id":"old","text":"old fixture"})
        self.assertTrue(old["ok"],old)
        fresh = await self.core.dispatch("send",{**SCOPE,"operation_id":"fresh","text":"fresh fixture"})
        self.assertTrue(fresh["ok"],fresh)
        self.client.send_message.side_effect = OSError(errno.ECONNRESET,"synthetic")
        unknown = await self.core.dispatch("send",{**SCOPE,"operation_id":"unknown","text":"unknown fixture"})
        self.assertEqual(unknown["outcome"],"outcome_unknown")
        stamp = (datetime.now(timezone.utc)-timedelta(days=120)).isoformat()
        with self.core.journal.db as db:
            db.execute("UPDATE operations SET updated_at=? WHERE id IN ('old','unknown')",(stamp,))
        # Browse the real retained operation list, inspect and export the
        # selected entry using the guided private export workflow.
        _,out = await self.run_menu(["5","2","","","1","","2","operation.json","","0","0"])
        exported = json.loads((self.state/"exports"/"operation.json").read_text())
        self.assertIn(exported["operation_id"],{"old","unknown"})
        self.assertIn("Private export saved",out)
        await self.stop()
        before = (self.state/"config.json").read_bytes()
        _,out = await self.run_menu(["5","6","2","1","","2","0","0"],scope=None)
        self.assertIn("Retention preview",out)
        with closing(sqlite3.connect(self.state/"journal.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations").fetchone()[0],3)
        _,out = await self.run_menu(["5","6","2","1","","1","","0","0"],scope=None)
        self.assertIn("Retention cleanup",out)
        with closing(sqlite3.connect(self.state/"journal.sqlite3")) as db:
            self.assertEqual(set(db.execute("SELECT id FROM operations").fetchall()),{("fresh",),("unknown",)})
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
        self.assertEqual((self.state/"config.json").read_bytes(),before)
        self.assertTrue((self.state/"alice.session").exists())
        self.assertTrue((self.state/"exports"/"operation.json").exists())
