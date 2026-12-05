# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import unittest

from telyx.scenario import ScenarioRun, plan_fingerprint, validate_literals
from hosted_plan import reference as ref
from media_plan import album_plan, live_photo_plan, round_video_plan

SCOPE = {"network": "test", "account": "fixture", "target": "bot"}


class MediaPlanTests(unittest.TestCase):
    def validate(self, builder, *args):
        plan = ScenarioRun.model_validate(builder(SCOPE, "native-media-fixture", 20, *args))
        same = ScenarioRun.model_validate(builder(SCOPE, "native-media-fixture", 20, *args))
        self.assertEqual(plan_fingerprint(plan), plan_fingerprint(same))
        for step in plan.steps:
            validate_literals(step, plan.run_id)
        steps = {step.id: step for step in plan.steps}
        self.assertNotIn("bot_actor_updates_ack", {step.action for step in plan.steps})
        for step in plan.steps:
            if step.action == "wait_event":
                self.assertEqual(step.scope.model_dump(), SCOPE)
                self.assertFalse(step.args["match"]["outgoing"])
                self.assertNotIn("sender_id", step.args["match"])
        self.assertEqual(steps["queue_preserved"].args["actual"], ref("final_queue", "result", "updates"))
        self.assertEqual(steps["queue_preserved"].args["equals"], ref("initial_queue", "result", "updates"))
        self.assertEqual(steps["history_restored"].phase, "teardown")
        return steps

    def test_document_album_independent_namespaces_and_bytes(self):
        steps = self.validate(album_plan)
        self.assertEqual(steps["replace"].args["message_id"], ref("album", "result", "message_ids", 0))
        self.assertEqual(steps["replacement_bytes"].args["message_id"], ref("received_0", "result", "message_id"))
        self.assertNotEqual(steps["first_bytes_hash"].args["equals"], steps["replacement_bytes_hash"].args["equals"])
        self.assertEqual(steps["second_bytes_hash"].args["equals"], steps["unchanged_bytes_hash"].args["equals"])
        self.assertEqual(steps["delete_first"].when, {"actual": ref("album", "ok"), "equals": True})
        self.assertEqual(steps["delete_second"].phase, "teardown")

    def test_live_photo_selects_each_native_component_and_replacement(self):
        steps = self.validate(live_photo_plan, b"photo", b"video", b"new photo", b"new video")
        for prefix in ("initial_", "replacement_"):
            for component in ("photo", "video"):
                row = steps[prefix + component]
                self.assertEqual(row.args["live_photo_component"], component)
                self.assertEqual(row.args["message_id"], ref("received", "result", "message_id"))
        self.assertEqual(steps["replace"].args["message_id"], ref("send", "result", "message_id"))
        self.assertEqual(steps["delete"].when, {"actual": ref("send", "ok"), "equals": True})

    def test_round_video_is_correlated_by_fresh_native_reply(self):
        steps = self.validate(round_video_plan, b"video")
        self.assertEqual(steps["send"].args["reply_to"], ref("anchor", "result", "message_id"))
        self.assertEqual(steps["received"].args["match"]["reply_to"], ref("anchor_seen", "result", "message_id"))
        self.assertEqual(steps["received"].args["predicate"]["value"], "video_note")
        self.assertNotIn("caption", steps["send"].args["media"])
        self.assertEqual(steps["delete_note"].phase, "teardown")
