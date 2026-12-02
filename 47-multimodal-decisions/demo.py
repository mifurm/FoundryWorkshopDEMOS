"""Use native Decision 1.1 image assets, typed probabilities and explicit deferral."""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
from time import perf_counter, sleep
from urllib.parse import urlsplit

from azure.identity import AzureCliCredential
import httpx
from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parent
SHAPES = {
    "circle": "One clearly visible filled circle on the background.",
    "square": "One clearly visible filled square on the background.",
    "unclear": "No circle or square is visible, or the shape cannot be determined.",
}
CASES = (
    ("sample-1", "circle", True),
    ("sample-2", "square", True),
    ("sample-3", "unclear", False),
)


def image_bytes(case_id: str) -> bytes:
    if case_id not in {case[0] for case in CASES}:
        raise ValueError(f"Unknown synthetic image: {case_id}")
    image = Image.new("RGB", (336, 336), "white")
    draw = ImageDraw.Draw(image)
    if case_id == "sample-1":
        draw.ellipse((64, 64, 272, 272), fill="red")
    elif case_id == "sample-2":
        draw.rectangle((64, 64, 272, 272), fill="blue")
    with BytesIO() as stream:
        image.save(stream, format="PNG")
        return stream.getvalue()


def request_body(deployment: str, image: bytes) -> dict:
    if not deployment.strip() or not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("A deployment and a synthetic PNG are required.")
    with Image.open(BytesIO(image)) as decoded:
        if decoded.format != "PNG" or min(decoded.size) < 280:
            raise ValueError("Decision 1.1 image assets require at least 280 pixels on each side.")
        decoded.verify()
    return {
        "model": deployment,
        "state": "Inspect the geometric shape in image:sample.png. The image may be blank.",
        "assets": {"sample.png": {
            "type": "image", "format": "png",
            "data_base64": base64.b64encode(image).decode("ascii"),
        }},
        "questions": {
            "shape": {
                "type": "choice",
                "instructions": "Which shape is visible? Use unclear when neither is visible.",
                "criteria": SHAPES,
            },
            "has_shape": {
                "type": "noul",
                "instructions": "Is a filled circle or filled square visible in the image?",
                "criteria": {
                    "true": "A filled circle or square is visible.",
                    "false": "No filled circle or square is visible.",
                },
            },
        },
    }


def probability(value: object, field: str) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not 0 <= value <= 1):
        raise RuntimeError(f"Invalid native probability: {field}={value!r}")
    return float(value)


def read_decision(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise RuntimeError("Decision API returned a non-object response.")
    model = payload.get("model")
    if not isinstance(model, str) or model.lower() != "microsoft-decision-1.1":
        raise RuntimeError(f"Expected Microsoft-Decision-1.1, got {model!r}.")
    answers = payload.get("answers")
    if not isinstance(answers, dict):
        raise RuntimeError("Decision API returned no typed answers.")
    shape, presence = answers.get("shape"), answers.get("has_shape")
    if (not isinstance(shape, dict) or shape.get("type") != "choice"
            or shape.get("choice") not in SHAPES):
        raise RuntimeError(f"Invalid native shape decision: {shape!r}")
    values = shape.get("probabilities")
    if not isinstance(values, dict) or set(values) != set(SHAPES):
        raise RuntimeError("Native probabilities must cover exactly the permitted shapes.")
    probabilities = {key: probability(value, key) for key, value in values.items()}
    if not math.isclose(sum(probabilities.values()), 1, abs_tol=0.001):
        raise RuntimeError("Native shape probabilities do not sum to one.")
    choice = shape["choice"]
    if probabilities[choice] < max(probabilities.values()):
        raise RuntimeError("Native choice disagrees with its probability distribution.")
    if not isinstance(presence, dict) or presence.get("type") != "noul":
        raise RuntimeError(f"Invalid native presence decision: {presence!r}")
    usage = payload.get("usage")
    if not isinstance(usage, dict) or not usage:
        raise RuntimeError("Decision API returned no usage evidence.")
    return {
        "model": model, "choice": choice, "probabilities": probabilities,
        "top_probability": probabilities[choice],
        "confidence": probability(shape["confidence"], "confidence")
        if "confidence" in shape else None,
        "has_shape_probability": probability(presence.get("noul"), "has_shape"),
        "usage": usage,
    }


def application_action(choice: str, top_probability: float, threshold: float) -> str:
    if choice not in SHAPES:
        raise ValueError("Unknown decision label.")
    if not math.isfinite(threshold) or not 0 < threshold <= 1:
        raise ValueError("Threshold must be finite and in (0, 1].")
    value = probability(top_probability, "top_probability")
    return "REVIEW" if choice == "unclear" or value < threshold else "ACCEPT"


def decide(client: httpx.Client, body: dict) -> tuple[dict, str]:
    response = client.post("providers/microsoft/v1/systemone", json=body)
    for attempt in range(2):
        if response.status_code != 429:
            break
        milliseconds = response.headers.get("retry-after-ms")
        seconds = response.headers.get("retry-after")
        if milliseconds is None and seconds is None:
            break
        delay = float(milliseconds) / 1000 if milliseconds is not None else float(seconds)
        if not math.isfinite(delay) or not 0 <= delay <= 65:
            break
        print(f"Native HTTP 429; retrying in {delay:.2f}s ({attempt + 1}/2).", flush=True)
        sleep(delay)
        response = client.post("providers/microsoft/v1/systemone", json=body)
    request_id = response.headers.get("apim-request-id") or response.headers.get("x-request-id")
    if response.is_error:
        raise RuntimeError(
            f"Decision API HTTP {response.status_code}; request ID={request_id}; "
            f"service response={response.text}"
        )
    response.raise_for_status()
    if not request_id:
        raise RuntimeError("Decision API returned no service request ID.")
    return read_decision(response.json()), request_id


def demonstrate(client: httpx.Client, deployment: str, threshold: float, report: dict) -> None:
    report["cases"] = []
    for case_id, expected, expected_presence in CASES:
        image = image_bytes(case_id)
        start = perf_counter()
        decision, request_id = decide(client, request_body(deployment, image))
        observed_presence = decision["has_shape_probability"] >= 0.5
        correct = decision["choice"] == expected and observed_presence == expected_presence
        row = {
            "case_id": case_id, "expected_shape": expected,
            "expected_has_shape": expected_presence, "correct": correct,
            "image_sha256": hashlib.sha256(image).hexdigest(),
            "image_bytes": len(image), "request_id": request_id,
            "latency_seconds": perf_counter() - start, **decision,
            "action": application_action(
                decision["choice"], decision["top_probability"], threshold,
            ),
        }
        report["cases"].append(row)
        print(json.dumps(row, indent=2), flush=True)
    if not all(row["correct"] for row in report["cases"]):
        raise RuntimeError("Native visual decisions disagree with synthetic ground truth.")
    report["status"] = "PASSED"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default=os.getenv("AZURE_OPENAI_ENDPOINT"))
    parser.add_argument("--deployment", default=os.getenv("AZURE_OPENAI_DEPLOYMENT", "decision-vision"))
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("--report", type=Path, default=ROOT / ".azure/live-results.json")
    args = parser.parse_args(argv)
    endpoint = urlsplit(args.endpoint or "")
    if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username
            or endpoint.password or endpoint.query or endpoint.fragment
            or endpoint.path not in ("", "/")):
        parser.error("Set AZURE_OPENAI_ENDPOINT to the HTTPS Foundry resource root.")
    if not args.deployment.strip() or not math.isfinite(args.threshold) or not 0 < args.threshold <= 1:
        parser.error("A deployment and a finite threshold in (0, 1] are required.")
    report = {
        "lab": 47, "status": "FAILED",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "endpoint": args.endpoint, "deployment": args.deployment,
        "threshold": args.threshold, "input_kind": "synthetic PNG assets",
    }
    try:
        with AzureCliCredential() as credential:
            token = credential.get_token("https://cognitiveservices.azure.com/.default").token
            with httpx.Client(
                base_url=args.endpoint.rstrip("/") + "/",
                headers={"Authorization": f"Bearer {token}"}, timeout=90,
            ) as client:
                demonstrate(client, args.deployment, args.threshold, report)
    finally:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Evidence: {args.report}", flush=True)


if __name__ == "__main__":
    main()
