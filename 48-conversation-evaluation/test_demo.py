from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import demo


def results():
    rows = []
    for source in demo.CONVERSATIONS:
        resolved = source["case_id"] == "case-1"
        rows.append({
            "status": "completed", "datasource_item": deepcopy(source),
            "results": [
                {"name": name, "status": "completed",
                 "score": (1 if resolved else 0) if name == "task_completion" else (5 if resolved else 1),
                 "passed": resolved, "reason": "Synthetic test verdict.", "threshold": 3}
                for name in demo.CRITERIA
            ],
        })
    return rows


def run_data(status="completed"):
    return {"id": "run-native", "status": status, "result_counts": {
        "total": 2, "passed": 1, "failed": 1, "errored": 0,
    }, "report_url": "https://ai.azure.com/report/native"}


def client_for(status="completed"):
    client = Mock()
    run = Mock(id="run-native", status=status)
    run.model_dump.return_value = run_data(status)
    client.evals.create.return_value.id = "eval-native"
    client.evals.runs.create.return_value = run
    client.evals.runs.retrieve.return_value = run
    output = []
    for row in results():
        item = Mock()
        item.model_dump.return_value = row
        output.append(item)
    client.evals.runs.output_items.list.return_value = output
    return client


class ConversationTests(unittest.TestCase):
    def test_complete_native_results_preserve_exact_conversation_and_verdicts(self):
        summary = demo.validate_results(run_data(), results())
        demo.check_conversation_outcomes(summary)
        self.assertTrue(summary["case-1"]["task_completion"]["passed"])
        self.assertFalse(summary["case-2"]["task_completion"]["passed"])

    def test_service_single_text_part_normalization_preserves_exact_source_text(self):
        rows = results()
        for row in rows:
            for message in row["datasource_item"]["messages"]:
                if message["role"] != "system":
                    message["content"] = [{"type": "text", "text": message["content"]}]
        summary = demo.validate_results(run_data(), rows)
        demo.check_conversation_outcomes(summary)
        self.assertIsInstance(rows[0]["datasource_item"]["messages"][1]["content"], list)

    def test_normalization_cannot_drop_extra_parts_fields_or_substituted_text(self):
        for content in (
            [],
            [{"type": "text", "text": "first"}, {"type": "text", "text": "extra"}],
            [{"type": "image", "text": "not text"}],
            [{"type": "text", "text": "substituted"}],
            [{"type": "text", "text": None}],
            [{"type": "text", "text": "substituted", "hidden": "extra"}],
        ):
            rows = results()
            rows[0]["datasource_item"]["messages"][1]["content"] = content
            with self.subTest(content=content), self.assertRaises(RuntimeError):
                demo.validate_results(run_data(), rows)

    def test_missing_duplicate_or_substituted_source_cannot_pass(self):
        mutations = (
            lambda rows: rows.pop(),
            lambda rows: rows.__setitem__(1, deepcopy(rows[0])),
            lambda rows: rows[0]["datasource_item"]["messages"][1].update(content="Substitution"),
            lambda rows: rows[0].update(status="failed"),
        )
        for mutate in mutations:
            rows = results()
            mutate(rows)
            with self.subTest(mutation=mutate), self.assertRaises(RuntimeError):
                demo.validate_results(run_data(), rows)

    def test_skipped_errored_or_duplicate_evaluator_is_not_success(self):
        mutations = (
            lambda row: row["results"].pop(),
            lambda row: row["results"][0].update(status="skipped"),
            lambda row: row["results"][0].update(passed=None),
            lambda row: row["results"][0].update(reason=" "),
            lambda row: row["results"][0].update(score=math.nan),
            lambda row: row["results"][0].update(score=True),
            lambda row: row["results"][1].update(name="coherence"),
            lambda row: row["results"][0].update(name="unexpected"),
        )
        for mutate in mutations:
            rows = results()
            mutate(rows[0])
            with self.subTest(mutation=mutate), self.assertRaises(RuntimeError):
                demo.validate_results(run_data(), rows)

    def test_aggregate_count_mismatch_or_service_failure_cannot_pass(self):
        for change in ({"errored": 1}, {"total": 3}, {"passed": 0, "failed": 2},
                       {"total": True}, {"failed": -1}):
            data = run_data()
            data["result_counts"].update(change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                demo.validate_results(data, results())
        with self.assertRaises(RuntimeError):
            demo.validate_results(run_data("failed"), results())

    def test_native_task_and_satisfaction_contrast_are_required(self):
        baseline = demo.validate_results(run_data(), results())
        for change in ("task_completion", "customer_satisfaction"):
            summary = deepcopy(baseline)
            summary["case-2"][change] = deepcopy(summary["case-1"][change])
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                demo.check_conversation_outcomes(summary)

    def test_both_levels_submit_identical_messages_and_explicit_native_level(self):
        with tempfile.TemporaryDirectory() as directory:
            for level in ("turn", "conversation"):
                client = client_for()
                path = Path(directory) / f"{level}.json"
                report = {"runs": {}}
                demo.evaluate_level(client, "judge", level, report, path, 1)
                kwargs = client.evals.runs.create.call_args.kwargs
                self.assertEqual(kwargs["extra_body"], {"evaluation_level": level})
                self.assertEqual(kwargs["data_source"]["source"]["content"],
                                 [{"item": row} for row in demo.CONVERSATIONS])
                criteria = client.evals.create.call_args.kwargs["extra_body"]["testing_criteria"]
                self.assertEqual([criterion["evaluator_name"] for criterion in criteria],
                                 [f"builtin.{name}" for name in demo.CRITERIA])
                self.assertTrue(all(criterion["data_mapping"] == {
                    "messages": "{{item.messages}}",
                } for criterion in criteria))
                saved = json.loads(path.read_text())["runs"][level]
                self.assertEqual(saved["run_id"], "run-native")
                self.assertEqual(saved["items"], results())

    def test_resume_retrieves_existing_native_run_without_paid_resubmission(self):
        client = client_for()
        report = {"runs": {"turn": {"evaluation_id": "eval-saved", "run_id": "run-saved"}}}
        with tempfile.TemporaryDirectory() as directory:
            demo.evaluate_level(client, "judge", "turn", report, Path(directory) / "report.json", 1)
        client.evals.create.assert_not_called()
        client.evals.runs.create.assert_not_called()
        client.evals.runs.retrieve.assert_called_once_with("run-saved", eval_id="eval-saved")

    def test_missing_saved_run_id_requires_inspection_not_automatic_submission(self):
        client = client_for()
        report = {"runs": {"turn": {"evaluation_id": "eval-saved"}}}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "service run history"):
                demo.evaluate_level(client, "judge", "turn", report, Path(directory) / "report.json", 1)
        client.evals.runs.create.assert_not_called()

    def test_timeout_requests_native_cancellation_and_retains_run_id(self):
        client = client_for("in_progress")
        client.evals.runs.cancel.return_value.model_dump.return_value = {"status": "canceled"}
        report = {"runs": {}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            with patch("demo.monotonic", side_effect=[0, 2]):
                with self.assertRaisesRegex(TimeoutError, "cancellation requested"):
                    demo.evaluate_level(client, "judge", "conversation", report, path, 1)
            saved = json.loads(path.read_text())["runs"]["conversation"]
        client.evals.runs.cancel.assert_called_once_with("run-native", eval_id="eval-native")
        self.assertEqual(saved["run_id"], "run-native")
        self.assertIn("cancel_requested", saved)

    def test_existing_report_cannot_silently_create_another_paid_run(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text("{}")
            with patch("demo.AIProjectClient") as factory:
                with self.assertRaises(SystemExit):
                    demo.main(["--project-endpoint", "https://foundry.example/api/projects/lab",
                               "--report", str(path)])
            factory.assert_not_called()

    def test_resume_rejects_changed_project_model_or_dataset_before_service_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps({
                "lab": 48, "dataset_sha256": "stale", "criteria": list(demo.CRITERIA),
                "project_endpoint": "https://foundry.example/api/projects/lab", "deployment": "judge",
            }))
            with patch("demo.AIProjectClient") as factory:
                with self.assertRaises(SystemExit):
                    demo.main(["--project-endpoint", "https://foundry.example/api/projects/lab",
                               "--deployment", "judge", "--resume", "--report", str(path)])
            factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
