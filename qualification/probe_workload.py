# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Execute independent, explicit Telyx scenario plans through the private API."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time
from typing import get_args

from pydantic import ValidationError
from telyx.bot_api import redact_json
from telyx.config import TelyxError, state_directory
from telyx.diagnostic import exception_details
from telyx.local_api import request
from telyx.scenario import ScenarioRun, ScenarioState
from telyx.scenario_results import verify_scenario_view


RUN_STATES = get_args(ScenarioState)


class WorkloadError(Exception):
    pass


def validate(plans, parallel):
    if type(parallel) is not int or parallel <= 0:
        raise WorkloadError("invalid_parallelism")
    if not isinstance(plans, list) or not plans:
        raise WorkloadError("nonempty_plan_array_required")
    seen = set()
    for index, plan in enumerate(plans):
        try:
            model = ScenarioRun.model_validate(plan)
        except ValidationError:
            raise WorkloadError(f"invalid_plan_at_index_{index}") from None
        if model.run_id in seen:
            raise WorkloadError("duplicate_run_id")
        seen.add(model.run_id)


async def run_workload(plans, parallel, invoke):
    validate(plans, parallel)
    pending = iter(enumerate(plans))
    records = [None] * len(plans)
    start = time.monotonic()

    async def worker():
        for index, plan in pending:
            run_id = plan["run_id"]
            began = time.monotonic()
            try:
                response = await invoke({**plan, "result_view": {"mode": "summary"}})
            except Exception as exc:
                response = {"ok": False, "status": "outcome_unknown",
                            "error": {"kind": "workload_transport_failure", **exception_details(exc)}}
            if not isinstance(response, dict):
                response = {"error": {"kind": "workload_response_invalid",
                                      "error_type": type(response).__name__}}
            status = response.get("status")
            if (response.get("run_id") not in (None, run_id) or
                    (status in RUN_STATES
                     and (response.get("run_id") != run_id
                          or response.get("ok") is not (status == "passed")))):
                status = "outcome_unknown"
                response = {"error": {"kind": "workload_response_identity_or_status_mismatch"}}
            if status in RUN_STATES:
                try:
                    verify_scenario_view({"run_id": run_id, "result_view": {"mode": "summary"}}, response)
                except ValueError:
                    status = "outcome_unknown"
                    response = {"error": {"kind": "workload_response_diagnostics_mismatch"}}
            if status not in (*RUN_STATES, "outcome_unknown"):
                status = "unconfirmed"
            record = {"run_id": run_id, "status": status,
                      "elapsed_ms": round((time.monotonic() - began) * 1000)}
            error = response.get("error")
            if isinstance(error, dict) and isinstance(error.get("kind"), str):
                record["error_kind"] = error["kind"]
                record["error"] = error
            if status == "failed":
                # The Core already identifies actual failed expectations,
                # including unexpected success; don't load all step payloads.
                for step in response["diagnostics"]:
                    if step["state"] != "failed":
                        continue
                    record["failed_step"] = {"id": step["id"], "action": step["action"]}
                    if "error" in step:
                        record["failed_step"]["error"] = step["error"]
                    if step.get("expectation", {}).get("matched") is False:
                        record["failed_step"]["expectation_matched"] = False
                    break
            records[index] = record

    await asyncio.gather(*(worker() for _ in range(min(parallel, len(plans)))))
    counts = {}
    for record in records:
        status = record["status"]
        counts[status] = counts.get(status, 0) + 1
    return redact_json({"ok": counts.get("passed", 0) == len(plans),
                        "basis": "local_scenario_execution",
                        "parallelism": min(parallel, len(plans)),
                        "elapsed_ms": round((time.monotonic() - start) * 1000),
                        "counts": counts, "runs": records})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--parallel", type=int, default=1)
    args = parser.parse_args()
    try:
        plans = json.load(sys.stdin)
        state = state_directory(args.state)
        async def invoke(plan):
            return await request(state, "scenario_run", plan)
        result = asyncio.run(run_workload(plans, args.parallel, invoke))
    except WorkloadError as exc:
        result = {"ok": False, "error": {"kind": str(exc)}}
    except (ValueError, UnicodeError):
        result = {"ok": False, "error": {"kind": "invalid_plan_json"}}
    except TelyxError as exc:
        result = {"ok": False, "error": exc.details}
    except KeyboardInterrupt:
        result = {"ok": False, "error": {"kind": "interrupted",
                 "note": "Inspect original run IDs through scenario_status; do not allocate replacement IDs."}}
    print(json.dumps(redact_json(result), ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
