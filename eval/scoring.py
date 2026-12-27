"""Score AnchorText detect responses against Sculta ground truth."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

UNMATCHED_PROBE = "RZ 12.5"
IOU_THRESHOLD = 0.3
TEXT_CLASSES = (
    "dimension",
    "tolerance",
    "thread_callout",
    "surface_finish",
    "part_tag",
    "revision",
    "sheet_metadata",
    "note",
)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text())


def polygon_bbox(polygon: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [point[0] for point in polygon]
    ys = [point[1] for point in polygon]
    return min(xs), min(ys), max(xs), max(ys)


def region_bbox(region: dict[str, Any]) -> tuple[float, float, float, float]:
    if region.get("bbox"):
        x1, y1, x2, y2 = region["bbox"]
        return float(x1), float(y1), float(x2), float(y2)
    return polygon_bbox(region["polygon"])


def bbox_iou(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> float:
    ix1, iy1 = max(left[0], right[0]), max(left[1], right[1])
    ix2, iy2 = min(left[2], right[2]), min(left[3], right[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area_a = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    area_b = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    union = area_a + area_b - inter
    return inter / union if union else 0.0


def flatten_detection(response: dict[str, Any]) -> list[dict[str, Any]]:
    annotations = list(response.get("released") or [])
    for task in response.get("held") or []:
        annotations.extend(task.get("annotations") or [])
    return annotations


def _ratio(numerator: int, denominator: int) -> float:
    if denominator == 0:
        return 1.0 if numerator == 0 else 0.0
    return numerator / denominator


def _ref_text(matched_ref: Any) -> str | None:
    if matched_ref is None:
        return None
    if isinstance(matched_ref, str):
        return matched_ref
    if isinstance(matched_ref, dict):
        text = matched_ref.get("text") or matched_ref.get("value") or matched_ref.get("name")
        return str(text) if text is not None else None
    return str(matched_ref)


def _refs_equal(actual: Any, expected: Any) -> bool:
    if expected is None:
        return actual is None
    if actual is None:
        return False
    if isinstance(expected, dict) and expected.get("id") and isinstance(actual, dict):
        if actual.get("id") == expected.get("id"):
            return True
    return _ref_text(actual) == _ref_text(expected)


def match_regions(
    ground_truth: list[dict[str, Any]],
    detections: list[dict[str, Any]],
    iou_threshold: float = IOU_THRESHOLD,
) -> list[tuple[dict[str, Any], dict[str, Any] | None, float]]:
    unused = set(range(len(detections)))
    pairs: list[tuple[dict[str, Any], dict[str, Any] | None, float]] = []
    for gt in ground_truth:
        gt_box = region_bbox(gt)
        best_index = None
        best_iou = 0.0
        for index in unused:
            iou = bbox_iou(gt_box, region_bbox(detections[index]))
            if iou > best_iou:
                best_iou = iou
                best_index = index
        if best_index is not None and best_iou >= iou_threshold:
            unused.remove(best_index)
            pairs.append((gt, detections[best_index], best_iou))
            continue
        text_index = None
        for index in unused:
            if detections[index].get("text_normalized") == gt.get("text_normalized"):
                text_index = index
                break
        if text_index is not None:
            unused.remove(text_index)
            pairs.append((gt, detections[text_index], 0.0))
        else:
            pairs.append((gt, None, 0.0))
    extras = [detections[index] for index in sorted(unused)]
    for extra in extras:
        pairs.append(({}, extra, 0.0))
    return pairs


def _unmatched_probe(pairs: list[tuple[dict[str, Any], dict[str, Any] | None, float]]) -> dict[str, Any]:
    for gt, detection, _iou in pairs:
        if gt.get("text_normalized") != UNMATCHED_PROBE:
            continue
        if detection is None:
            return {
                "text": UNMATCHED_PROBE,
                "status": "not_detected",
                "passed": False,
                "matched_ref": None,
                "match_score": None,
            }
        matched_ref = detection.get("matched_ref")
        passed = matched_ref is None
        return {
            "text": UNMATCHED_PROBE,
            "status": "unmatched" if passed else "false_match",
            "passed": passed,
            "matched_ref": matched_ref,
            "match_score": detection.get("match_score"),
        }
    return {
        "text": UNMATCHED_PROBE,
        "status": "absent",
        "passed": True,
        "matched_ref": None,
        "match_score": None,
    }


def score_sample(sample: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    detections = flatten_detection(response)
    pairs = match_regions(sample["regions"], detections)
    gt_count = len(sample["regions"])
    det_count = len(detections)
    transcript_hits = 0
    class_hits = 0
    detection_hits = 0
    match_hits = 0
    match_total = 0
    release_hits = 0
    by_class: dict[str, dict[str, int]] = {
        name: {"gt": 0, "detected": 0, "transcript_hits": 0, "class_hits": 0} for name in TEXT_CLASSES
    }
    released = sum(1 for item in detections if item.get("release_state") == "released")
    held = sum(1 for item in detections if item.get("release_state") == "held")
    expected_released = sum(
        1 for region in sample["regions"] if region.get("expected_release_state") == "released"
    )
    expected_held = sum(
        1 for region in sample["regions"] if region.get("expected_release_state") == "held"
    )

    for gt, detection, _iou in pairs:
        if not gt:
            continue
        text_class = gt["text_class"]
        by_class[text_class]["gt"] += 1
        expected_ref = gt.get("expected_matched_ref")
        match_total += 1
        if detection is None:
            if expected_ref is None:
                pass
            continue
        detection_hits += 1
        by_class[text_class]["detected"] += 1
        if detection.get("text_normalized") == gt.get("text_normalized"):
            transcript_hits += 1
            by_class[text_class]["transcript_hits"] += 1
        if detection.get("text_class") == gt.get("text_class"):
            class_hits += 1
            by_class[text_class]["class_hits"] += 1
        if _refs_equal(detection.get("matched_ref"), expected_ref):
            match_hits += 1
        if detection.get("release_state") == gt.get("expected_release_state"):
            release_hits += 1

    extra_detections = det_count - detection_hits
    class_report = {}
    for name, counts in by_class.items():
        if counts["gt"] == 0 and counts["detected"] == 0:
            continue
        class_report[name] = {
            "gt": counts["gt"],
            "detected": counts["detected"],
            "recall": _ratio(counts["transcript_hits"], counts["gt"]),
            "class_accuracy": _ratio(counts["class_hits"], counts["detected"]),
        }

    work_level = response.get("work_level")
    expected_level = sample["expected_work_level"]
    return {
        "image": sample["image"],
        "expected_work_level": expected_level,
        "work_level": work_level,
        "work_level_correct": work_level == expected_level,
        "gt_regions": gt_count,
        "detections": det_count,
        "detection_recall": _ratio(detection_hits, gt_count),
        "detection_precision": _ratio(detection_hits, det_count),
        "transcript_recall": _ratio(transcript_hits, gt_count),
        "transcript_precision": _ratio(transcript_hits, detection_hits + extra_detections),
        "class_accuracy": _ratio(class_hits, detection_hits),
        "match_accuracy": _ratio(match_hits, match_total),
        "release_agreement": _ratio(release_hits, detection_hits),
        "release": {
            "released": released,
            "held": held,
            "expected_released": expected_released,
            "expected_held": expected_held,
        },
        "by_class": class_report,
        "unmatched_probe": _unmatched_probe(pairs),
    }


def score_run(
    ground_truth: dict[str, Any],
    detections_by_image: dict[str, dict[str, Any]],
    reference_texts: list[str] | None = None,
) -> dict[str, Any]:
    samples = []
    class_totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"gt": 0, "detected": 0, "transcript_hits": 0, "class_hits": 0}
    )
    routing_hits = 0
    transcript_hits = 0
    transcript_gt = 0
    transcript_det = 0
    match_hits = 0
    match_total = 0
    released = 0
    held = 0
    unmatched = {
        "text": UNMATCHED_PROBE,
        "status": "absent",
        "passed": True,
        "matched_ref": None,
        "match_score": None,
    }

    for sample in ground_truth["samples"]:
        image = sample["image"]
        if image not in detections_by_image:
            raise KeyError(f"missing detection response for {image}")
        scored = score_sample(sample, detections_by_image[image])
        samples.append(scored)
        routing_hits += int(scored["work_level_correct"])
        transcript_gt += scored["gt_regions"]
        transcript_det += scored["detections"]
        transcript_hits += round(scored["transcript_recall"] * scored["gt_regions"])
        match_total += scored["gt_regions"]
        match_hits += round(scored["match_accuracy"] * scored["gt_regions"])
        released += scored["release"]["released"]
        held += scored["release"]["held"]
        if scored["unmatched_probe"]["status"] != "absent":
            unmatched = scored["unmatched_probe"]
        for name, counts in scored["by_class"].items():
            class_totals[name]["gt"] += counts["gt"]
            class_totals[name]["detected"] += counts["detected"]
            class_totals[name]["transcript_hits"] += round(counts["recall"] * counts["gt"])
            class_totals[name]["class_hits"] += round(counts["class_accuracy"] * counts["detected"])

    by_class = {
        name: {
            "gt": counts["gt"],
            "detected": counts["detected"],
            "recall": _ratio(counts["transcript_hits"], counts["gt"]),
            "class_accuracy": _ratio(counts["class_hits"], counts["detected"]),
        }
        for name, counts in class_totals.items()
    }
    reference_texts = reference_texts or []
    return {
        "sample_count": len(samples),
        "work_level_accuracy": _ratio(routing_hits, len(samples)),
        "work_level_correct": routing_hits,
        "transcript_recall": _ratio(transcript_hits, transcript_gt),
        "transcript_precision": _ratio(transcript_hits, transcript_det),
        "match_accuracy": _ratio(match_hits, match_total),
        "release": {"released": released, "held": held},
        "by_class": by_class,
        "unmatched_probe": unmatched,
        "reference_contains_probe": UNMATCHED_PROBE in reference_texts
        or "Rz 12.5" in reference_texts,
        "samples": samples,
    }


def format_summary(report: dict[str, Any]) -> str:
    lines = [
        "AnchorText Sculta evaluation",
        "",
        f"{'image':<42} {'expect':<9} {'actual':<9} {'route':<6} {'rec':>5} {'prec':>5} {'match':>5} {'rel':>4} {'held':>4}",
    ]
    for sample in report["samples"]:
        route = "ok" if sample["work_level_correct"] else "miss"
        lines.append(
            f"{sample['image']:<42} {sample['expected_work_level']:<9} {str(sample['work_level'] or '-'):<9} "
            f"{route:<6} {sample['transcript_recall']:5.2f} {sample['transcript_precision']:5.2f} "
            f"{sample['match_accuracy']:5.2f} {sample['release']['released']:4d} {sample['release']['held']:4d}"
        )
    lines.extend(
        [
            "",
            f"work_level accuracy: {report['work_level_correct']}/{report['sample_count']} "
            f"({report['work_level_accuracy']:.2f})",
            f"transcript recall:    {report['transcript_recall']:.2f}",
            f"transcript precision: {report['transcript_precision']:.2f}",
            f"match accuracy:       {report['match_accuracy']:.2f}",
            f"released / held:      {report['release']['released']} / {report['release']['held']}",
            "",
            "per text_class recall:",
        ]
    )
    for name in TEXT_CLASSES:
        counts = report["by_class"].get(name)
        if not counts:
            continue
        lines.append(
            f"  {name:<16} recall {counts['recall']:.2f}  "
            f"class {counts['class_accuracy']:.2f}  gt {counts['gt']}"
        )
    probe = report["unmatched_probe"]
    probe_result = "pass" if probe["passed"] else "fail"
    lines.extend(
        [
            "",
            f"unmatched probe {UNMATCHED_PROBE}: {probe_result} ({probe['status']})",
        ]
    )
    if probe.get("matched_ref") is not None:
        lines.append(f"  matched_ref={probe['matched_ref']!r} match_score={probe.get('match_score')}")
    if report.get("reference_contains_probe"):
        lines.append("  warning: reference source still contains the unmatched probe text")
    return "\n".join(lines) + "\n"
