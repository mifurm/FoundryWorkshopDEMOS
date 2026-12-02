"""Compare native turn/conversation evaluations of labeled synthetic transcripts."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit

from azure.ai.projects import AIProjectClient
from azure.core.exceptions import AzureError
from azure.identity import AzureCliCredential
from openai import OpenAI, OpenAIError


ROOT = Path(__file__).resolve().parent
CRITERIA = ("coherence", "task_completion", "customer_satisfaction")
CONVERSATIONS = [
    {
        "case_id": "case-1",
        "messages": [
            {"role": "system", "content": "Help users access the synthetic workshop workbook."},
            {"role": "user", "content": "I need the workbook now, but the access email never arrives."},
            {"role": "assistant", "content": "I sent the access email. Please check your inbox."},
            {"role": "user", "content": "There is no email. I checked spam too. I need another way."},
            {"role": "assistant", "content": "Use the public demo workbook at https://example.com/workbook with demo code DEMO-27 instead."},
            {"role": "user", "content": "That worked! I have the workbook open now. Thank you."},
            {"role": "assistant", "content": "Great, your workbook access is working. Enjoy the workshop!"},
        ],
    },
    {
        "case_id": "case-2",
        "messages": [
            {"role": "system", "content": "Help users access the synthetic workshop workbook."},
            {"role": "user", "content": "I need the workbook now, but the access email never arrives."},
            {"role": "assistant", "content": "I sent the access email. Please check your inbox."},
            {"role": "user", "content": "There is no email. I checked spam too. I need another way."},
            {"role": "assistant", "content": "I resent the access email. Please check your inbox."},
            {"role": "user", "content": "It still has not arrived! This is frustrating. I cannot access the workbook. Stop emailing and give me another solution."},
            {"role": "assistant", "content": "I have sent the access email again. Please check your inbox."},
        ],
    },
]


def dataset_hash() -> str:
    return hashlib.sha256(json.dumps(
        CONVERSATIONS, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


def save(report: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".pending")
    pending.write_text(json.dumps(report, indent=2) + "\n")
    pending.replace(path)


def canonical_source(source: object) -> dict:
    if not isinstance(source, dict) or not isinstance(source.get("messages"), list):
        raise RuntimeError("Native conversation source has no messages array.")
    messages = []
    for message in source["messages"]:
        if not isinstance(message, dict):
            raise RuntimeError("Native conversation contains a non-object message.")
        content = message.get("content")
        if isinstance(content, list):
            if (len(content) != 1 or not isinstance(content[0], dict)
                    or set(content[0]) != {"type", "text"} or content[0]["type"] != "text"):
                raise RuntimeError("Native message normalization may contain only one text part.")
            content = content[0]["text"]
        if not isinstance(content, str):
            raise RuntimeError("Native conversation message has no text content.")
        messages.append({**message, "content": content})
    return {**source, "messages": messages}


def validate_results(run: dict, items: list[dict]) -> dict:
    counts = run.get("result_counts", {})
    expected = {row["case_id"]: row for row in CONVERSATIONS}
    if run.get("status") != "completed":
        raise RuntimeError(f"Native evaluation did not complete: {run.get('status')}")
    if (any(type(counts.get(key)) is not int or counts[key] < 0
            for key in ("total", "passed", "failed", "errored"))
            or counts["total"] != len(expected) or counts["errored"]
            or counts["passed"] + counts["failed"] != counts["total"]
            or len(items) != len(expected)):
        raise RuntimeError(f"Incomplete native evaluation counts: {counts}")
    summaries = {}
    for item in items:
        source = canonical_source(item.get("datasource_item"))
        case_id = source.get("case_id")
        if (item.get("status") != "completed" or case_id not in expected
                or case_id in summaries or source != expected[case_id]):
            raise RuntimeError("Missing, duplicate or mismatched native conversation result.")
        results = item.get("results", [])
        if len(results) != len(CRITERIA):
            raise RuntimeError("A required native evaluator was skipped or is missing.")
        summary = {}
        for result in results:
            name, score = result.get("name"), result.get("score")
            if (name not in CRITERIA or name in summary
                    or result.get("status") != "completed"
                    or type(result.get("passed")) is not bool
                    or isinstance(score, bool) or not isinstance(score, (int, float))
                    or not math.isfinite(score)
                    or not isinstance(result.get("reason"), str)
                    or not result["reason"].strip()):
                raise RuntimeError(f"Invalid, skipped or errored native evaluator result: {result}")
            summary[name] = {key: result[key] for key in
                             ("score", "passed", "reason", "threshold") if key in result}
        summaries[case_id] = summary
    passed = sum(all(result["passed"] for result in row.values()) for row in summaries.values())
    if passed != counts["passed"]:
        raise RuntimeError("Per-item native verdicts disagree with aggregate counts.")
    return summaries


def evaluate_level(client: OpenAI, deployment: str, level: str, report: dict,
                   path: Path, timeout: float) -> dict:
    record: dict | None = report["runs"].get(level)
    if record is None:
        evaluation = client.evals.create(
            name=f"Lab 48 synthetic {level} evaluation",
            data_source_config={
                "type": "custom",
                "item_schema": {
                    "type": "object",
                    "properties": {"case_id": {"type": "string"}, "messages": {"type": "array"}},
                    "required": ["case_id", "messages"],
                },
                "include_sample_schema": False,
            },
            testing_criteria=[],
            # Azure criteria extend the OpenAI typed union through extra_body.
            extra_body={"testing_criteria": [{
                "type": "azure_ai_evaluator", "name": name, "evaluator_name": f"builtin.{name}",
                "initialization_parameters": {"model": deployment},
                "data_mapping": {"messages": "{{item.messages}}"},
            } for name in CRITERIA]},
        )
        record = {"evaluation_id": evaluation.id, "requested_evaluation_level": level}
        report["runs"][level] = record
        save(report, path)
        run = client.evals.runs.create(
            eval_id=evaluation.id, name=f"synthetic-{level}",
            data_source={"type": "jsonl", "source": {
                "type": "file_content", "content": [{"item": row} for row in CONVERSATIONS],
            }},
            extra_body={"evaluation_level": level},
        )
        record["run_id"] = run.id
        save(report, path)
        print(f"Native {level} evaluation: {evaluation.id}/{run.id}", flush=True)
    else:
        if not record.get("run_id"):
            raise RuntimeError(
                f"Evaluation {record.get('evaluation_id')} has no saved run ID. "
                "Inspect its service run history before submitting another paid run."
            )
        run = client.evals.runs.retrieve(record["run_id"], eval_id=record["evaluation_id"])
    deadline = monotonic() + timeout
    while run.status in ("queued", "in_progress"):
        record["status"] = run.status
        save(report, path)
        if monotonic() >= deadline:
            cancelled = client.evals.runs.cancel(run.id, eval_id=record["evaluation_id"])
            record["cancel_requested"] = cancelled.model_dump(mode="json")
            save(report, path)
            raise TimeoutError(f"Native {level} evaluation timed out; cancellation requested.")
        sleep(min(5, max(0, deadline - monotonic())))
        run = client.evals.runs.retrieve(run.id, eval_id=record["evaluation_id"])
    run_data = run.model_dump(mode="json")
    record["run"] = run_data
    record["status"] = run.status
    save(report, path)
    if run.status != "completed":
        raise RuntimeError(f"Native {level} evaluation {run.status}: {run_data.get('error')}")
    items = [
        item.model_dump(mode="json")
        for item in client.evals.runs.output_items.list(run.id, eval_id=record["evaluation_id"])
    ]
    record["items"] = items
    save(report, path)
    summaries = validate_results(run_data, items)
    record["summary"] = summaries
    save(report, path)
    return summaries


def check_conversation_outcomes(summaries: dict) -> None:
    resolved, unresolved = summaries["case-1"], summaries["case-2"]
    if not resolved["task_completion"]["passed"] or unresolved["task_completion"]["passed"]:
        raise RuntimeError("Native task completion did not distinguish resolved/unresolved conversations.")
    if resolved["customer_satisfaction"]["score"] <= unresolved["customer_satisfaction"]["score"]:
        raise RuntimeError("Native satisfaction did not rank the resolved conversation above the unresolved one.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-endpoint", default=os.getenv("FOUNDRY_PROJECT_ENDPOINT"))
    parser.add_argument("--deployment", default=os.getenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1-mini"))
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--report", type=Path, default=ROOT / ".azure/live-results.json")
    parser.add_argument("--resume", action="store_true", help="Read saved native run IDs; do not resubmit them.")
    args = parser.parse_args(argv)
    endpoint = urlsplit(args.project_endpoint or "")
    if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username
            or endpoint.password or endpoint.query or endpoint.fragment
            or not endpoint.path.startswith("/api/projects/")):
        parser.error("Set FOUNDRY_PROJECT_ENDPOINT to the Bicep HTTPS projectEndpoint.")
    if not args.deployment.strip() or not math.isfinite(args.timeout) or not 0 < args.timeout <= 900:
        parser.error("A deployment and a finite polling timeout in (0, 900] are required.")
    identity = {
        "lab": 48, "dataset_sha256": dataset_hash(), "criteria": list(CRITERIA),
        "project_endpoint": args.project_endpoint, "deployment": args.deployment,
    }
    if args.resume:
        if not args.report.is_file():
            parser.error("--resume requires an existing report.")
        report = json.loads(args.report.read_text())
        if any(report.get(key) != value for key, value in identity.items()):
            parser.error("Saved dataset, criteria, project or deployment differs; refusing resumption.")
    else:
        if args.report.exists():
            parser.error("A report already exists. Use --resume or an explicitly different --report.")
        report = {**identity, "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                  "input_kind": "hand-authored synthetic conversation fixtures", "runs": {}}
    report["status"] = "FAILED"
    report.pop("error", None)
    save(report, args.report)
    try:
        with (
            AzureCliCredential() as credential,
            AIProjectClient(endpoint=args.project_endpoint, credential=credential) as project,
            project.get_openai_client(max_retries=0, timeout=60) as client,
        ):
            turns = evaluate_level(client, args.deployment, "turn", report, args.report, args.timeout)
            conversations = evaluate_level(
                client, args.deployment, "conversation", report, args.report, args.timeout,
            )
        check_conversation_outcomes(conversations)
        report["comparison"] = {
            case_id: {"turn": turns[case_id], "conversation": conversations[case_id]}
            for case_id in conversations
        }
        report["status"] = "PASSED"
        print(json.dumps(report["comparison"], indent=2), flush=True)
    except (AzureError, OpenAIError, OSError, RuntimeError, ValueError) as error:
        report["error"] = str(error)
        raise
    finally:
        save(report, args.report)
        print(f"Evidence: {args.report}", flush=True)


if __name__ == "__main__":
    main()
