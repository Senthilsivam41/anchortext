#!/usr/bin/env python3
"""Evaluate AnchorText on the offline Sculta engineering-drawing samples.

Default mode starts an in-process FastAPI TestClient, loads reference_source.json
locally, and does not call S3 or download a PaddleOCR model when --engine
ground-truth is set. Pass --base-url to score a running server instead.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.detect import ORIENT_MIN_SIDE, RawRegion, decode_image, is_rotated  # noqa: E402
from app.main import create_app  # noqa: E402
from eval.scoring import format_summary, load_json, score_run  # noqa: E402

DUMMY_SOURCE = "s3://anchortext-eval/reference_source.json"
DEFAULT_API_KEY = "eval-key"


class _UnusedEngine:
    def detect(self, _image):
        raise RuntimeError("ground-truth eval does not call the OCR engine")

    def recognize(self, _crop):
        raise RuntimeError("ground-truth eval does not call the OCR engine")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _index_samples(samples_dir: Path, ground_truth: dict[str, Any]) -> dict[str, dict[str, Any]]:
    indexed = {}
    for sample in ground_truth["samples"]:
        payload = (samples_dir / sample["image"]).read_bytes()
        indexed[_sha256(payload)] = sample
    return indexed


def ground_truth_recognizer(samples_dir: Path, ground_truth: dict[str, Any]):
    indexed = _index_samples(samples_dir, ground_truth)

    def recognize_image(image_bytes: bytes, _engine):
        image = decode_image(image_bytes)
        sample = indexed.get(_sha256(image_bytes))
        if sample is None:
            raise ValueError("image is not one of the committed Sculta samples")
        regions = [
            RawRegion(
                polygon=region["polygon"],
                text=region["text_raw"],
                confidence=0.99,
                rotation_degrees=float(region.get("rotation_degrees") or 0.0),
            )
            for region in sample["regions"]
        ]
        height, width = image.shape[:2]
        if max(height, width) >= ORIENT_MIN_SIDE or any(is_rotated(region.polygon) for region in regions):
            work_level = "oriented"
        else:
            work_level = "standard"
        return image, work_level, regions

    return recognize_image


def build_test_client(samples_dir: Path, work_dir: Path, api_key: str = DEFAULT_API_KEY):
    from fastapi.testclient import TestClient

    reference = load_json(samples_dir / "reference_source.json")
    ground_truth = load_json(samples_dir / "ground_truth.json")
    work_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(
        database_url=f"sqlite:///{work_dir / 'eval.db'}",
        api_key=api_key,
        ocr_engine=_UnusedEngine(),
        reference_loader=lambda _uri: reference,
        image_dir=work_dir / "images",
    )
    import app.main as main

    main.recognize_image = ground_truth_recognizer(samples_dir, ground_truth)
    client = TestClient(app)
    client.headers["X-API-Key"] = api_key
    return client, app


def _register_source(post, source_location: str) -> str:
    response = post(
        "/v1/match-config",
        json={"source_type": "s3_json", "source_location": source_location},
    )
    if response.status_code != 200:
        raise RuntimeError(f"match-config failed: {response.status_code} {response.text}")
    return response.json()["source_id"]


def _detect_with_client(client, source_id: str, image_path: Path) -> dict[str, Any]:
    payload = base64.b64encode(image_path.read_bytes()).decode()
    response = client.post("/v1/detect", json={"image": payload, "source_id": source_id})
    if response.status_code != 200:
        raise RuntimeError(f"detect failed for {image_path.name}: {response.status_code} {response.text}")
    return response.json()


def _run_testclient(
    samples_dir: Path,
    work_dir: Path,
    engine: str,
    api_key: str,
) -> dict[str, dict[str, Any]]:
    if engine == "ground-truth":
        client, _app = build_test_client(samples_dir, work_dir, api_key=api_key)
    elif engine == "paddle":
        from fastapi.testclient import TestClient

        reference = load_json(samples_dir / "reference_source.json")
        work_dir.mkdir(parents=True, exist_ok=True)
        app = create_app(
            database_url=f"sqlite:///{work_dir / 'eval.db'}",
            api_key=api_key,
            reference_loader=lambda _uri: reference,
            image_dir=work_dir / "images",
        )
        client = TestClient(app)
        client.headers["X-API-Key"] = api_key
    else:
        raise ValueError(f"unknown engine: {engine}")

    source_id = _register_source(client.post, DUMMY_SOURCE)
    ground_truth = load_json(samples_dir / "ground_truth.json")
    detections = {}
    for sample in ground_truth["samples"]:
        detections[sample["image"]] = _detect_with_client(
            client, source_id, samples_dir / sample["image"]
        )
    return detections


def _run_http(
    base_url: str,
    samples_dir: Path,
    api_key: str,
    source_location: str | None,
    source_id: str | None,
) -> dict[str, dict[str, Any]]:
    import httpx

    headers = {"X-API-Key": api_key}
    with httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=120.0) as client:
        if source_id is None:
            if not source_location:
                raise RuntimeError(
                    "HTTP eval needs --source-id or --source-location s3://bucket/key. "
                    "Upload reference_source.json to that URI first."
                )
            source_id = _register_source(client.post, source_location)
        ground_truth = load_json(samples_dir / "ground_truth.json")
        detections = {}
        for sample in ground_truth["samples"]:
            detections[sample["image"]] = _detect_with_client(
                client, source_id, samples_dir / sample["image"]
            )
        return detections


def run_eval(
    *,
    samples_dir: Path = EVAL_DIR,
    engine: str = "ground-truth",
    json_path: Path | None = None,
    work_dir: Path | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    source_location: str | None = None,
    source_id: str | None = None,
) -> dict[str, Any]:
    samples_dir = Path(samples_dir)
    ground_truth = load_json(samples_dir / "ground_truth.json")
    reference = load_json(samples_dir / "reference_source.json")
    api_key = api_key or os.environ.get("ANCHORTEXT_API_KEY") or DEFAULT_API_KEY
    if base_url:
        detections = _run_http(base_url, samples_dir, api_key, source_location, source_id)
    else:
        detections = _run_testclient(
            samples_dir,
            work_dir or (samples_dir / ".eval-work"),
            engine,
            api_key,
        )
    report = score_run(
        ground_truth,
        detections,
        reference_texts=[entry["text"] for entry in reference],
    )
    report["mode"] = "http" if base_url else "testclient"
    report["engine"] = "remote" if base_url else engine
    if json_path is not None:
        Path(json_path).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples-dir", type=Path, default=EVAL_DIR)
    parser.add_argument("--base-url", help="Score a running AnchorText server, e.g. http://127.0.0.1:8000")
    parser.add_argument("--api-key", help="X-API-Key value. Defaults to ANCHORTEXT_API_KEY or eval-key.")
    parser.add_argument("--source-location", help="s3:// URI of the uploaded reference_source.json")
    parser.add_argument("--source-id", help="Existing match-config source_id on the running server")
    parser.add_argument(
        "--engine",
        choices=("ground-truth", "paddle"),
        default="ground-truth",
        help="In-process engine. ground-truth is offline; paddle needs the ocr extra.",
    )
    parser.add_argument("--json", type=Path, dest="json_path", help="Write the full report as JSON")
    parser.add_argument("--work-dir", type=Path, help="Scratch directory for the in-process database")
    args = parser.parse_args(argv)
    report = run_eval(
        samples_dir=args.samples_dir,
        engine=args.engine,
        json_path=args.json_path,
        work_dir=args.work_dir,
        base_url=args.base_url,
        api_key=args.api_key,
        source_location=args.source_location,
        source_id=args.source_id,
    )
    sys.stdout.write(format_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
