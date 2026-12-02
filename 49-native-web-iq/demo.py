"""Call actual Web IQ Search and Browse; never substitute built-in agent Web Search."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx


ROOT = Path(__file__).resolve().parent
BASE_URL = "https://api.microsoft.ai/v3/"
QUERY = "site:learn.microsoft.com Microsoft Foundry Microsoft-Decision-1.1 image assets"


def nonempty(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"Native Web IQ evidence is missing {field}.")
    return value


def source_evidence(value: object) -> dict:
    if not isinstance(value, dict):
        raise RuntimeError("Native Web IQ source must be an object.")
    source = {key: nonempty(value.get(key), key) for key in ("title", "url", "content")}
    url = urlsplit(source["url"])
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise RuntimeError("Native Web IQ returned a source without a public HTTPS URL.")
    if "crawledAt" in value:
        source["crawledAt"] = nonempty(value["crawledAt"], "crawledAt")
    return source


def search_evidence(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise RuntimeError("Native Web IQ Search returned a non-object response.")
    trace_id = nonempty(payload.get("traceId"), "search traceId")
    rows = payload.get("webResults")
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("Native Web IQ Search returned no source evidence.")
    return {"traceId": trace_id, "webResults": [source_evidence(row) for row in rows]}


def documentation_source(search: dict) -> dict:
    for source in search["webResults"]:
        if urlsplit(source["url"]).hostname == "learn.microsoft.com":
            return source
    raise RuntimeError("No actual Microsoft Learn result was returned; refusing another source.")


def browse_evidence(payload: object, requested_url: str) -> dict:
    if not isinstance(payload, dict):
        raise RuntimeError("Native Web IQ Browse returned a non-object response.")
    source = source_evidence(payload)
    if source["url"] != requested_url:
        raise RuntimeError("Native Browse provenance does not match the requested source URL.")
    return {**source, "traceId": nonempty(payload.get("traceId"), "browse traceId")}


def post(client: httpx.Client, operation: str, body: dict) -> dict:
    response = client.post(operation, json=body)
    if response.status_code == 202:
        pending = response.json()
        raise RuntimeError(
            f"Native Web IQ {operation} is pending (HTTP 202); "
            f"retryAfter={pending.get('retryAfter')}; traceId={pending.get('traceId')}. "
            "Pending extraction is not completed evidence."
        )
    if response.status_code != 200:
        raise RuntimeError(
            f"Native Web IQ {operation} failed with HTTP {response.status_code}; "
            f"request ID={response.headers.get('x-request-id', '(not supplied)')}. "
            "Check runtime credentials, profile permissions and service diagnostics."
        )
    value = response.json()
    if not isinstance(value, dict):
        raise RuntimeError(f"Native Web IQ {operation} returned a non-object response.")
    return value


def demonstrate(client: httpx.Client, report: dict) -> None:
    search = search_evidence(post(client, "search/web", {
        "query": QUERY, "maxResults": 3, "contentFormat": "passage", "maxLength": 1200,
    }))
    report["search"] = search
    selected = documentation_source(search)
    report["selected_url"] = selected["url"]
    report["browse"] = browse_evidence(post(client, "browse", {
        "url": selected["url"], "query": "How are image assets submitted to Microsoft-Decision-1.1?",
        "contentFormat": "passage", "maxLength": 1200, "liveCrawl": "fallback",
    }), selected["url"])
    report["status"] = "PASSED"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true",
                        help="Check credential configuration only; make no paid API requests.")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    path = args.report or ROOT / ".azure" / (
        "preflight-results.json" if args.preflight else "live-results.json"
    )
    report = {
        "lab": 49, "status": "FAILED", "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "endpoint": BASE_URL, "auth_method": "Developer Portal API key",
        "declared_resource_id": os.getenv("WEBIQ_RESOURCE_ID"),
        "resource_profile_binding_verified": False,
    }
    try:
        key = os.getenv("WEBIQ_API_KEY", "").strip()
        if not key:
            report["status"] = "BLOCKED"
            raise RuntimeError(
                "BLOCKED: WEBIQ_API_KEY is missing. Web IQ requires an enabled paid Azure "
                "subscription and a connected Developer Portal profile. ARM deployment, "
                "Azure CLI user sign-in and an Azure credit balance do not supply a runtime key."
            )
        if args.preflight:
            report["status"] = "CONFIGURED_NOT_LIVE_VERIFIED"
            print("Runtime key is configured; billing, profile binding and API access are NOT verified.")
            return
        with httpx.Client(
            base_url=BASE_URL, headers={"x-apikey": key}, timeout=30, follow_redirects=False,
        ) as client:
            demonstrate(client, report)
        print(json.dumps({key: value for key, value in report.items()
                          if key in ("search", "browse", "selected_url", "status")}, indent=2))
    except (httpx.HTTPError, RuntimeError, ValueError) as error:
        report["error"] = str(error)
        raise
    finally:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Evidence: {path}", flush=True)


if __name__ == "__main__":
    main()
