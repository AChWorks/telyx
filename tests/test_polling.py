# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

import asyncio
import copy
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from telyx.bot_api import BotAPI
from telyx.polling import consume_updates
from telyx.models import BotActorUpdates
from telyx.config import TelyxError

SCOPE={"network":"main","account":"lab","target":"fixture"}
OPTIONS={**SCOPE,"wait_seconds":7}
KEYS=["1"*64,"2"*64]


def page(keys=(),partial=False):
    return {"ok":True,"result":{"basis":"durable_native_update_projection","bot_id":101,
        "peer_selection_partial":partial,"updates":[{"update_key":k,"event_seq":i+1} for i,k in enumerate(keys)],
        "update_keys":list(keys),"ack_operation_id":"fixture-"+("-".join(keys))}}


class PollingTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_only_never_acknowledges_and_partial_stops(self):
        calls=[];output=[]
        async def call(state,method,payload):
            calls.append((method,payload))
            return page(KEYS)
        result=await consume_updates(Path("/fixture"),OPTIONS,follow=True,emit=output.append,call=call)
        self.assertTrue(result["ok"])
        self.assertEqual(result["acknowledged"],0)
        self.assertEqual([m for m,p in calls],["bot_actor_updates_capture"])
        self.assertEqual(calls[0][1]["wait_seconds"],7)
        self.assertEqual(len(output),1)
        async def partial(state,method,payload):
            self.assertEqual(method,"bot_actor_updates_capture")
            return page(KEYS,True)
        result=await consume_updates(Path("/fixture"),OPTIONS,follow=True,acknowledge=True,emit=output.append,call=partial)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["kind"],"bot_actor_queue_peer_selection_partial")

    async def test_continuous_order_and_stable_ack_id_on_restart(self):
        calls=[];output=[]
        pending=[KEYS[:1],KEYS[1:]]
        stopped=False
        async def call(state,method,payload):
            calls.append((method,copy.deepcopy(payload)))
            if method=="bot_actor_updates_capture":
                if pending:return page(pending[0])
                return {"ok":False,"error":{"kind":"fixture_stop"}}
            keys=pending.pop(0)
            self.assertEqual(output[-1]["phase"],"ack_intent")
            self.assertEqual(payload["update_keys"],keys)
            self.assertEqual(payload["operation_id"],page(keys)["result"]["ack_operation_id"])
            return {"ok":True,"operation_id":payload["operation_id"],"result":{"bot_id":101,
                "update_keys":keys,"acknowledged_count":len(keys),"acknowledged":True}}
        result=await consume_updates(Path("/fixture"),OPTIONS,follow=True,acknowledge=True,emit=output.append,call=call)
        self.assertEqual(result["acknowledged"],2)
        self.assertEqual([m for m,p in calls],["bot_actor_updates_capture","bot_actor_updates_ack",
            "bot_actor_updates_capture","bot_actor_updates_ack","bot_actor_updates_capture"])
        old_id=calls[1][1]["operation_id"]
        async def unknown(state,method,payload):
            if method=="bot_actor_updates_capture":return page(KEYS[:1])
            self.assertEqual(payload["operation_id"],old_id)
            return {"ok":False,"outcome":"outcome_unknown","error":{"kind":"fixture_lost"}}
        result=await consume_updates(Path("/fixture"),OPTIONS,follow=True,acknowledge=True,emit=output.append,call=unknown)
        self.assertEqual(result["outcome"],"outcome_unknown")
        self.assertEqual(result["operation_id"],old_id)
        self.assertEqual(result["acknowledged"],0)

    async def test_emit_failure_prevents_native_ack(self):
        async def call(state,method,payload):
            self.assertEqual(method,"bot_actor_updates_capture")
            return page(KEYS)
        def broken(value):
            raise BrokenPipeError()
        with self.assertRaises(BrokenPipeError):
            await consume_updates(Path("/fixture"),OPTIONS,acknowledge=True,emit=broken,call=call)

    async def test_native_wait_budget_and_cancellation_drains_transport(self):
        conn=MagicMock()
        conn.getresponse.return_value.status=200
        conn.getresponse.return_value.read.return_value=b'{"ok":true,"result":[]}'
        with patch("telyx.bot_api.http.client.HTTPSConnection",return_value=conn) as native:
            self.assertEqual(await BotAPI("1:synthetic","test",10).call("getUpdates",timeout=7,limit=2),[])
            native.assert_called_once_with("api.telegram.org",timeout=17)
        entered=threading.Event()
        release=threading.Event()
        def receive(*args):
            entered.set()
            if not release.wait(5):raise RuntimeError("fixture")
            return []
        api=BotAPI("1:synthetic","test",10)
        with patch.object(api,"_request",side_effect=receive):
            task=asyncio.create_task(api.call("getUpdates",timeout=7))
            try:
                self.assertTrue(await asyncio.wait_for(asyncio.to_thread(entered.wait,2),3))
                for _ in range(3):
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(task.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
