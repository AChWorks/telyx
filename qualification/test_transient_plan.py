# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest

from telyx.scenario import ScenarioRun, plan_fingerprint, validate_literals
from transient_plan import draft_plan, ephemeral_plan
from hosted_plan import reference

BOT = {"network": "test", "account": "fixture", "target": "bot"}
CHAT = {**BOT, "target": "group"}


class TransientPlanTests(unittest.TestCase):
    def validate(self, builder, *args, **kwargs):
        plan = ScenarioRun.model_validate(builder(*args, **kwargs))
        same = ScenarioRun.model_validate(builder(*args, **kwargs))
        self.assertEqual(plan_fingerprint(plan), plan_fingerprint(same))
        for step in plan.steps:
            validate_literals(step, plan.run_id)
        self.assertNotIn("bot_actor_updates_ack", {step.action for step in plan.steps})
        return {step.id: step for step in plan.steps}

    def test_ephemeral_callback_exact_scopes_and_cleanup(self):
        plan = self.validate(ephemeral_plan, BOT, CHAT, "ephemeral-fixture", 20)
        self.assertEqual(plan["click"].scope.model_dump(), CHAT)
        self.assertEqual(plan["ephemeral"].scope.model_dump(), BOT)
        self.assertEqual(plan["ephemeral"].args["update_key"], reference("callback", "result", "update_keys", 0))
        self.assertNotIn("receiver_user_id", plan["ephemeral"].args)
        self.assertNotIn("chat_id", plan["ephemeral"].args)
        self.assertEqual(plan["new_event"].args["match"]["ephemeral_message_id"],
                         reference("ephemeral", "result", "ephemeral_message_id"))
        self.assertNotEqual(plan["new_event"].args["match"]["text_sha256"], plan["edit_event"].args["match"]["text_sha256"])
        self.assertEqual(plan["edit"].args["ephemeral_message_id"], plan["delete"].args["ephemeral_message_id"])
        self.assertEqual(plan["delete"].when, {"actual": reference("ephemeral", "ok"), "equals": True})
        self.assertEqual(plan["delete_event"].args["predicate"]["value"], plan["delete"].args["ephemeral_message_id"])
        self.assertEqual(plan["cleanup_trigger"].when, {"actual": reference("trigger", "ok"), "equals": True})
        self.assertEqual(plan["cleanup_trigger"].args["message_id"], reference("trigger", "result", "message_id"))
        self.assertTrue(all(plan[name].phase == "teardown" for name in
                            ("delete", "delete_event", "cleanup_trigger", "history_after", "final_queue")))

    def test_drafts_match_distinct_content_and_same_native_id(self):
        for rich in (False, True):
            with self.subTest(rich=rich):
                plan = self.validate(draft_plan, BOT, "draft-fixture", 20, rich=rich)
                first, second = plan["draft_first"], plan["draft_second"]
                self.assertEqual(first.args["draft_id"], second.args["draft_id"])
                self.assertNotEqual(first.args["draft_id"], draft_plan(BOT, "different-run", 20, rich=rich)["steps"][4]["args"]["draft_id"])
                initial, edited = plan["first_action"].args["match"], plan["second_action"].args["match"]
                evidence_field = "native_rich_content" if rich else "text_sha256"
                self.assertNotEqual(initial[evidence_field], edited[evidence_field])
                self.assertEqual(edited["native_draft_id"], reference("first_action", "result", "native_draft_id"))
                self.assertEqual(plan["first_action"].args["predicate"]["path"], ["native_draft_id"])
                self.assertFalse(initial["keep_on_stop"])
                self.assertTrue(edited["keep_on_stop"])
                self.assertFalse(initial["persistent_message"])
                self.assertEqual(plan["final_message"].action, "bot_actor_rich_send" if rich else "bot_actor_send")
                self.assertEqual(plan["persisted_content"].args["equals"], plan["final_event"].args["match"]["native_rich_content" if rich else "text"])
                self.assertEqual(plan["cleanup_final"].when, {"actual": reference("final_message", "ok"), "equals": True})
