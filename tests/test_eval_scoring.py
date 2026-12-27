"""Deterministic tests for the offline Sculta evaluation scorer."""

from eval.scoring import (
    UNMATCHED_PROBE,
    flatten_detection,
    format_summary,
    score_run,
    score_sample,
)


def _gt_region(
    region_id,
    text,
    text_class,
    bbox,
    *,
    matched=None,
    release="released",
):
    x1, y1, x2, y2 = bbox
    return {
        "id": region_id,
        "text_raw": text,
        "text_normalized": text,
        "text_class": text_class,
        "bbox": [x1, y1, x2, y2],
        "polygon": [[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
        "expected_matched_ref": matched,
        "expected_release_state": release,
    }


def _detection(
    text,
    text_class,
    bbox,
    *,
    matched=None,
    match_score=None,
    release="released",
):
    x1, y1, x2, y2 = bbox
    return {
        "id": f"det-{text}",
        "text_raw": text,
        "text_normalized": text,
        "text_class": text_class,
        "polygon": [[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
        "matched_ref": matched,
        "match_score": match_score,
        "release_state": release,
        "confidence": 0.99,
        "domain_validation_score": 0.97,
        "rotation_degrees": 0.0,
    }


def _response(work_level, released, held=None):
    held_tasks = []
    if held:
        held_tasks = [{"review_id": "rev-1", "status": "open", "annotations": held}]
    return {
        "work_level": work_level,
        "usage_charge": {"work_level": work_level, "caller_id": "c", "recorded_at": "t"},
        "released": released,
        "held": held_tasks,
    }


SAMPLE = {
    "image": "sample.png",
    "expected_work_level": "standard",
    "regions": [
        _gt_region("r1", "120", "dimension", [10, 10, 40, 30], matched={"id": "ref-1", "text": "120"}),
        _gt_region(
            "r2",
            "DEBURR ALL EDGES",
            "note",
            [10, 50, 80, 70],
            matched={"id": "ref-2", "text": "DEBURR ALL EDGES"},
            release="held",
        ),
        _gt_region("r3", UNMATCHED_PROBE, "surface_finish", [10, 90, 70, 110], matched=None),
    ],
}


def test_flatten_detection_includes_released_and_held():
    response = _response(
        "standard",
        [_detection("120", "dimension", [10, 10, 40, 30], matched={"text": "120"}, match_score=1.0)],
        [_detection("DEBURR ALL EDGES", "note", [10, 50, 80, 70], release="held")],
    )
    texts = [item["text_normalized"] for item in flatten_detection(response)]
    assert texts == ["120", "DEBURR ALL EDGES"]


def test_perfect_sample_scores_full_recall_and_routing():
    detections = [
        _detection("120", "dimension", [10, 10, 40, 30], matched={"id": "ref-1", "text": "120"}, match_score=1.0),
        _detection(
            "DEBURR ALL EDGES",
            "note",
            [10, 50, 80, 70],
            matched={"id": "ref-2", "text": "DEBURR ALL EDGES"},
            match_score=1.0,
            release="held",
        ),
        _detection(UNMATCHED_PROBE, "surface_finish", [10, 90, 70, 110], matched=None, match_score=None),
    ]
    scored = score_sample(SAMPLE, _response("standard", detections[:1] + detections[2:], detections[1:2]))
    assert scored["work_level_correct"] is True
    assert scored["transcript_recall"] == 1.0
    assert scored["transcript_precision"] == 1.0
    assert scored["match_accuracy"] == 1.0
    assert scored["unmatched_probe"]["passed"] is True
    assert scored["release"]["held"] == 1
    assert scored["release"]["released"] == 2
    assert scored["by_class"]["note"]["recall"] == 1.0


def test_missing_region_lowers_recall_not_precision():
    detections = [
        _detection("120", "dimension", [10, 10, 40, 30], matched={"id": "ref-1", "text": "120"}, match_score=1.0),
    ]
    scored = score_sample(SAMPLE, _response("standard", detections))
    assert scored["transcript_recall"] == 1 / 3
    assert scored["transcript_precision"] == 1.0
    assert scored["unmatched_probe"]["status"] == "not_detected"


def test_extra_detection_lowers_precision():
    detections = [
        _detection("120", "dimension", [10, 10, 40, 30], matched={"id": "ref-1", "text": "120"}, match_score=1.0),
        _detection(
            "DEBURR ALL EDGES",
            "note",
            [10, 50, 80, 70],
            matched={"id": "ref-2", "text": "DEBURR ALL EDGES"},
            match_score=1.0,
            release="held",
        ),
        _detection(UNMATCHED_PROBE, "surface_finish", [10, 90, 70, 110]),
        _detection("NOISE", "note", [200, 200, 240, 220], release="held"),
    ]
    scored = score_sample(SAMPLE, _response("oriented", detections[:1] + detections[2:3], detections[1:2] + detections[3:]))
    assert scored["work_level_correct"] is False
    assert scored["transcript_precision"] == 0.75
    assert scored["transcript_recall"] == 1.0


def test_false_match_on_unmatched_probe_fails():
    detections = [
        _detection("120", "dimension", [10, 10, 40, 30], matched={"id": "ref-1", "text": "120"}, match_score=1.0),
        _detection(
            "DEBURR ALL EDGES",
            "note",
            [10, 50, 80, 70],
            matched={"id": "ref-2", "text": "DEBURR ALL EDGES"},
            match_score=1.0,
            release="held",
        ),
        _detection(
            UNMATCHED_PROBE,
            "surface_finish",
            [10, 90, 70, 110],
            matched={"id": "ref-012", "text": "12"},
            match_score=0.9,
        ),
    ]
    scored = score_sample(SAMPLE, _response("standard", detections[:1] + detections[2:], detections[1:2]))
    assert scored["unmatched_probe"]["passed"] is False
    assert scored["unmatched_probe"]["matched_ref"]["text"] == "12"
    assert scored["match_accuracy"] < 1.0


def test_score_run_aggregates_routing_and_classes():
    sample_b = {
        "image": "oriented.png",
        "expected_work_level": "oriented",
        "regions": [
            _gt_region("r1", "80", "dimension", [5, 5, 20, 40], matched={"text": "80"}),
        ],
    }
    ground_truth = {"samples": [SAMPLE, sample_b]}
    detections = {
        "sample.png": _response(
            "standard",
            [
                _detection("120", "dimension", [10, 10, 40, 30], matched={"text": "120"}, match_score=1.0),
                _detection(UNMATCHED_PROBE, "surface_finish", [10, 90, 70, 110]),
            ],
            [
                _detection(
                    "DEBURR ALL EDGES",
                    "note",
                    [10, 50, 80, 70],
                    matched={"text": "DEBURR ALL EDGES"},
                    match_score=1.0,
                    release="held",
                )
            ],
        ),
        "oriented.png": _response(
            "oriented",
            [_detection("80", "dimension", [5, 5, 20, 40], matched={"text": "80"}, match_score=1.0)],
        ),
    }
    report = score_run(ground_truth, detections, reference_texts=["120", "80", "DEBURR ALL EDGES"])
    assert report["work_level_accuracy"] == 1.0
    assert report["transcript_recall"] == 1.0
    assert report["unmatched_probe"]["passed"] is True
    assert "dimension" in report["by_class"]
    summary = format_summary(report)
    assert "work_level" in summary
    assert "RZ 12.5" in summary
    assert "sample.png" in summary
