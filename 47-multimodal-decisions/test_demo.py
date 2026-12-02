import base64
from copy import deepcopy
from io import BytesIO
import math
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

import demo


def payload(choice="circle", present=0.99):
    return {
        "model": "Microsoft-Decision-1.1",
        "answers": {
            "shape": {
                "type": "choice", "choice": choice,
                "probabilities": {
                    label: 0.98 if label == choice else 0.01 for label in demo.SHAPES
                },
                "confidence": 0.95,
            },
            "has_shape": {"type": "noul", "noul": present},
        },
        "usage": {"prompt_tokens": 100, "total_tokens": 100},
    }


class DecisionTests(unittest.TestCase):
    def test_assets_contain_real_distinct_pngs_without_ground_truth_in_the_prompt(self):
        digests = set()
        for case_id, expected, _ in demo.CASES:
            image = demo.image_bytes(case_id)
            body = demo.request_body("native-decision", image)
            self.assertEqual(body["model"], "native-decision")
            self.assertEqual(base64.b64decode(
                body["assets"]["sample.png"]["data_base64"], validate=True,
            ), image)
            self.assertIn("image:sample.png", body["state"])
            self.assertNotIn(case_id, body["state"])
            self.assertEqual(body["questions"]["has_shape"]["type"], "noul")
            with Image.open(BytesIO(image)) as decoded:
                self.assertGreaterEqual(min(decoded.size), 280)
                self.assertEqual(decoded.getpixel((decoded.width // 2, decoded.height // 2)),
                                 {"circle": (255, 0, 0), "square": (0, 0, 255),
                                  "unclear": (255, 255, 255)}[expected])
            digests.add(image)
        self.assertEqual(len(digests), 3)

    def test_unknown_image_or_non_png_is_rejected(self):
        with self.assertRaises(ValueError):
            demo.image_bytes("other")
        for deployment, image in (("", b"\x89PNG\r\n\x1a\n"), ("model", b"not PNG")):
            with self.subTest(deployment=deployment), self.assertRaises(ValueError):
                demo.request_body(deployment, image)

    def test_native_minimum_image_dimension_is_enforced_before_a_paid_request(self):
        for size in ((279, 336), (336, 279), (280, 280)):
            with self.subTest(size=size), BytesIO() as stream:
                Image.new("RGB", size, "white").save(stream, format="PNG")
                if min(size) < 280:
                    with self.assertRaisesRegex(ValueError, "280 pixels"):
                        demo.request_body("decision", stream.getvalue())
                else:
                    demo.request_body("decision", stream.getvalue())

    def test_native_choice_and_presence_are_read_without_chat_parsing(self):
        result = demo.read_decision(payload())
        self.assertEqual(result["choice"], "circle")
        self.assertEqual(result["top_probability"], 0.98)
        self.assertEqual(result["has_shape_probability"], 0.99)
        self.assertEqual(result["confidence"], 0.95)

    def test_model_answer_types_and_usage_are_required(self):
        mutations = (
            lambda value: value.update(model="Microsoft-Decision-1"),
            lambda value: value.update(answers=None),
            lambda value: value["answers"]["shape"].update(type="refusal"),
            lambda value: value["answers"]["shape"].update(choice="triangle"),
            lambda value: value["answers"]["has_shape"].update(type="choice"),
            lambda value: value.pop("usage"),
        )
        for mutation in mutations:
            value = payload()
            mutation(value)
            with self.subTest(mutation=mutation), self.assertRaises(RuntimeError):
                demo.read_decision(value)
        with self.assertRaises(RuntimeError):
            demo.read_decision([])

    def test_probabilities_require_exact_labels_normalization_and_consistent_choice(self):
        for values in (
            {"circle": 1},
            {"circle": 0.5, "square": 0.5, "unclear": 0, "extra": 0},
            {"circle": 0.9, "square": 0.9, "unclear": 0.9},
            {"circle": 0.2, "square": 0.7, "unclear": 0.1},
        ):
            value = payload()
            value["answers"]["shape"]["probabilities"] = values
            with self.subTest(values=values), self.assertRaises(RuntimeError):
                demo.read_decision(value)

    def test_non_numeric_boolean_nonfinite_and_out_of_range_probabilities_fail(self):
        for value in (True, "0.5", None, math.nan, math.inf, -0.1, 1.1):
            for answer, field in (("has_shape", "noul"), ("shape", "confidence")):
                data = payload()
                data["answers"][answer][field] = value
                with self.subTest(value=value, field=field), self.assertRaises(RuntimeError):
                    demo.read_decision(data)

    def test_deferral_boundary_is_application_policy_not_model_calibration(self):
        self.assertEqual(demo.application_action("circle", 0.8, 0.8), "ACCEPT")
        self.assertEqual(demo.application_action("circle", 0.799999, 0.8), "REVIEW")
        self.assertEqual(demo.application_action("unclear", 1, 0.8), "REVIEW")
        for threshold in (0, -0.1, 1.1, math.nan, math.inf):
            with self.subTest(threshold=threshold), self.assertRaises(ValueError):
                demo.application_action("square", 0.9, threshold)

    def test_live_request_uses_native_route_and_requires_service_request_id(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=payload(), headers={"apim-request-id": "native-1"})

        with httpx.Client(base_url="https://foundry.example/",
                          transport=httpx.MockTransport(handler)) as client:
            result, request_id = demo.decide(client, demo.request_body(
                "decision", demo.image_bytes("sample-1"),
            ))
        self.assertEqual(str(requests[0].url),
                         "https://foundry.example/providers/microsoft/v1/systemone")
        self.assertEqual(request_id, "native-1")
        self.assertEqual(result["choice"], "circle")
        with httpx.Client(base_url="https://foundry.example/", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=payload()),
        )) as client, self.assertRaisesRegex(RuntimeError, "request ID"):
            demo.decide(client, {})

    def test_auth_failures_surface_service_status_and_are_not_retried(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(403, json={"error": {"code": "Forbidden"}},
                                  headers={"apim-request-id": "denied"})

        with httpx.Client(base_url="https://foundry.example/",
                          transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(RuntimeError, "HTTP 403.*denied"):
                demo.decide(client, {})
        self.assertEqual(len(calls), 1)

    def test_throttle_retries_are_visible_and_bounded(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(429, json={"error": "throttle"}, headers={"retry-after": "1"})

        with httpx.Client(base_url="https://foundry.example/",
                          transport=httpx.MockTransport(handler)) as client:
            with patch("demo.sleep") as sleep, self.assertRaisesRegex(RuntimeError, "HTTP 429"):
                demo.decide(client, {})
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_ground_truth_mismatch_cannot_pass_even_with_valid_native_probabilities(self):
        answers = [payload(), payload("square"), payload("circle", 0.01)]

        def handler(request):
            return httpx.Response(200, json=answers.pop(0),
                                  headers={"apim-request-id": "native"})

        report: dict = {"status": "FAILED"}
        with httpx.Client(base_url="https://foundry.example/",
                          transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(RuntimeError, "ground truth"):
                demo.demonstrate(client, "decision", 0.8, report)
        self.assertEqual(report["status"], "FAILED")
        self.assertFalse(report["cases"][-1]["correct"])

    def test_all_visual_cases_must_pass_and_blank_case_is_reviewed(self):
        answers = [payload(), payload("square"), payload("unclear", 0.01)]
        original = deepcopy(answers)
        with httpx.Client(base_url="https://foundry.example/", transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json=answers.pop(0), headers={"apim-request-id": "native"},
            ),
        )) as client:
            report: dict = {"status": "FAILED"}
            demo.demonstrate(client, "decision", 0.8, report)
        self.assertEqual(report["status"], "PASSED")
        self.assertEqual(report["cases"][-1]["action"], "REVIEW")
        self.assertEqual([row["usage"] for row in report["cases"]],
                         [value["usage"] for value in original])


if __name__ == "__main__":
    unittest.main()
