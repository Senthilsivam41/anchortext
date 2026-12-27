"""Offline smoke tests for the Sculta sample set and eval CLI."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.normalize import normalize
from eval.eval_samples import EVAL_DIR, build_test_client, run_eval
from eval.scoring import UNMATCHED_PROBE

EVAL = Path(__file__).resolve().parents[1] / "eval"


def test_sample_set_covers_routing_classes_and_unmatched_probe():
    ground_truth = json.loads((EVAL / "ground_truth.json").read_text())
    reference = json.loads((EVAL / "reference_source.json").read_text())
    samples = ground_truth["samples"]
    assert len(samples) == 4
    assert sum(len(sample["regions"]) for sample in samples) == 57
    levels = {sample["image"]: sample["expected_work_level"] for sample in samples}
    assert levels["sample_01_flange_standard.png"] == "standard"
    assert levels["sample_02_bracket_oriented_tilt.png"] == "oriented"
    assert levels["sample_03_housing_oriented_hires.png"] == "oriented"
    assert levels["sample_04_manifold_noisy_review.png"] == "standard"
    classes = {region["text_class"] for sample in samples for region in sample["regions"]}
    assert classes == {
        "dimension",
        "tolerance",
        "thread_callout",
        "surface_finish",
        "part_tag",
        "revision",
        "sheet_metadata",
        "note",
    }
    ref_texts = {entry["text"] for entry in reference}
    assert UNMATCHED_PROBE not in ref_texts
    assert "Rz 12.5" not in ref_texts
    probe = [
        region
        for sample in samples
        for region in sample["regions"]
        if region["text_normalized"] == UNMATCHED_PROBE
    ]
    assert len(probe) == 1
    assert probe[0]["expected_matched_ref"] is None
    for sample in samples:
        image_path = EVAL / sample["image"]
        assert image_path.is_file()
        for region in sample["regions"]:
            normalized = normalize(region["text_raw"])
            assert normalized.text_normalized == region["text_normalized"]
            assert normalized.text_class == region["text_class"]


def test_eval_cli_runs_offline_with_ground_truth_engine(tmp_path):
    report_path = tmp_path / "report.json"
    report = run_eval(
        samples_dir=EVAL,
        engine="ground-truth",
        json_path=report_path,
        work_dir=tmp_path / "work",
    )
    assert report_path.is_file()
    saved = json.loads(report_path.read_text())
    assert saved["work_level_accuracy"] == 1.0
    assert saved["transcript_recall"] == 1.0
    assert saved["transcript_precision"] == 1.0
    assert "unmatched_probe" in saved
    assert saved["unmatched_probe"]["text"] == UNMATCHED_PROBE
    assert saved["unmatched_probe"]["status"] in {"unmatched", "false_match", "not_detected"}
    assert saved["reference_contains_probe"] is False
    assert report["samples"][0]["image"] == "sample_01_flange_standard.png"
    # Notes stay below the placeholder release bar, so every sheet holds at least one region.
    assert all(sample["release"]["held"] >= 1 for sample in report["samples"])


def test_test_client_registers_local_reference_without_s3(tmp_path):
    client, _app = build_test_client(EVAL, tmp_path)
    assert isinstance(client, TestClient)
    registered = client.post(
        "/v1/match-config",
        json={"source_type": "s3_json", "source_location": "s3://eval/reference_source.json"},
    )
    assert registered.status_code == 200
    source_id = registered.json()["source_id"]
    fetched = client.get(f"/v1/match-config/{source_id}")
    assert fetched.status_code == 200
    image = (EVAL / "sample_01_flange_standard.png").read_bytes()
    detected = client.post(
        "/v1/detect",
        files={"image": ("sample_01_flange_standard.png", image, "image/png")},
        data={"source_id": source_id},
    )
    assert detected.status_code == 200
    body = detected.json()
    assert body["work_level"] == "standard"
    texts = {item["text_normalized"] for item in body["released"]}
    held = [item for task in body["held"] for item in task["annotations"]]
    texts.update(item["text_normalized"] for item in held)
    assert "FLANGE-1001" in texts
    assert "DEBURR ALL EDGES" in {item["text_normalized"] for item in held}


def test_eval_dir_constant_points_at_committed_samples():
    assert EVAL_DIR == EVAL
    assert (EVAL_DIR / "build_samples.py").is_file()
