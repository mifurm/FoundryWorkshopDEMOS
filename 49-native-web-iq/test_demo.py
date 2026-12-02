import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

import demo


URL = "https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision"
SOURCE = {"title": "Synthetic documentation result", "url": URL,
          "content": "Synthetic test passage about the image assets contract."}
SEARCH = {"traceId": "native-search", "webResults": [SOURCE]}
PAGE = {**SOURCE, "traceId": "native-browse"}


class WebIqTests(unittest.TestCase):
    def test_native_search_requires_structured_sources_and_trace(self):
        self.assertEqual(demo.search_evidence(SEARCH), SEARCH)
        for value in ([], {}, {"traceId": "trace", "webResults": []},
                      {"webResults": [SOURCE]}, {"traceId": "trace", "webResults": ["plain URL"]}):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                demo.search_evidence(value)

    def test_empty_passage_title_or_url_is_not_grounding_evidence(self):
        for key in ("title", "url", "content"):
            for value in ("", " ", None):
                source = {**SOURCE, key: value}
                with self.subTest(key=key, value=value), self.assertRaises(RuntimeError):
                    demo.source_evidence(source)

    def test_only_actual_microsoft_learn_results_are_browsed(self):
        for url in ("https://learn.microsoft.com.evil.example/page",
                    "https://example.com/learn.microsoft.com/page"):
            with self.subTest(url=url), self.assertRaisesRegex(RuntimeError, "Microsoft Learn"):
                demo.documentation_source({"webResults": [{**SOURCE, "url": url}]})
        self.assertEqual(demo.documentation_source(SEARCH)["url"], URL)

    def test_non_https_and_credential_bearing_sources_are_rejected(self):
        for url in ("http://learn.microsoft.com/page", "https://user:password@learn.microsoft.com/page",
                    "/relative", "file:///tmp/page"):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                demo.source_evidence({**SOURCE, "url": url})

    def test_browse_requires_matching_provenance_and_real_trace(self):
        self.assertEqual(demo.browse_evidence(PAGE, URL), PAGE)
        for value in ({**PAGE, "url": "https://example.com/other"}, SOURCE,
                      {**PAGE, "content": ""}):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                demo.browse_evidence(value, URL)

    def test_native_flow_makes_only_two_bounded_calls_to_documented_endpoints(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=SEARCH if request.url.path.endswith("search/web") else PAGE)

        report: dict = {"status": "FAILED"}
        with httpx.Client(base_url=demo.BASE_URL, transport=httpx.MockTransport(handler)) as client:
            demo.demonstrate(client, report)
        self.assertEqual([str(request.url) for request in requests], [
            "https://api.microsoft.ai/v3/search/web", "https://api.microsoft.ai/v3/browse",
        ])
        self.assertEqual(json.loads(requests[0].content)["maxResults"], 3)
        self.assertEqual(json.loads(requests[1].content)["url"], URL)
        self.assertEqual(report["status"], "PASSED")
        self.assertEqual(report["browse"]["traceId"], "native-browse")

    def test_pending_browse_does_not_pass_or_automatically_repeat_paid_calls(self):
        requests = []

        def handler(request):
            requests.append(request)
            if request.url.path.endswith("search/web"):
                return httpx.Response(200, json=SEARCH)
            return httpx.Response(202, json={
                "retryAfter": "2026-12-01T22:00:00Z", "traceId": "pending-native",
            })

        report: dict = {"status": "FAILED"}
        with httpx.Client(base_url=demo.BASE_URL, transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(RuntimeError, "pending.*202"):
                demo.demonstrate(client, report)
        self.assertEqual(len(requests), 2)
        self.assertEqual(report["status"], "FAILED")
        self.assertIn("search", report)
        self.assertNotIn("browse", report)

    def test_http_errors_and_redirects_do_not_become_empty_successes(self):
        for status in (301, 401, 403, 429, 500):
            with httpx.Client(base_url=demo.BASE_URL, transport=httpx.MockTransport(
                lambda request: httpx.Response(status, json={"error": "native error"}),
            )) as client:
                with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, str(status)):
                    demo.post(client, "search/web", {})

    def test_missing_runtime_credential_is_recorded_as_blocked_without_network_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preflight.json"
            with patch.dict(os.environ, {}, clear=True), patch("demo.httpx.Client") as client:
                with self.assertRaisesRegex(RuntimeError, "BLOCKED.*WEBIQ_API_KEY"):
                    demo.main(["--preflight", "--report", str(path)])
            client.assert_not_called()
            report = json.loads(path.read_text())
        self.assertEqual(report["status"], "BLOCKED")

    def test_configured_preflight_does_not_claim_live_success_or_leak_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preflight.json"
            with patch.dict(os.environ, {"WEBIQ_API_KEY": "synthetic-test-key"}, clear=True):
                with patch("demo.httpx.Client") as client:
                    demo.main(["--preflight", "--report", str(path)])
            client.assert_not_called()
            serialized = path.read_text()
            report = json.loads(serialized)
        self.assertNotIn("synthetic-test-key", serialized)
        self.assertEqual(report["status"], "CONFIGURED_NOT_LIVE_VERIFIED")
        self.assertFalse(report["resource_profile_binding_verified"])


if __name__ == "__main__":
    unittest.main()
