#!/usr/bin/env python3
"""Build AnchorText sample images and labels from Sculta SVG blueprints.

Requires Pillow and NumPy. Run: python3 build_samples.py [--regenerate]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
SS = 2  # supersampling
INK = (15, 23, 42)
BLUE = (29, 78, 160)

# (raw text, expected class, center x, center y, counterclockwise rotation)
SAMPLES = [
    dict(
        part="flange_4bolt", image="sample_01_flange_standard.png",
        size=(1200, 900), level="standard",
        description="Clean four-bolt flange; small image with horizontal text only.",
        native_views=[2, 0], native_vertical=0,
        callouts=[
            ("Ø 40", "dimension", 1000, 105, 0),
            ("± 0.10", "tolerance", 1000, 225, 0),
            ("H7", "tolerance", 1000, 345, 0),
            ("M10x1.5", "thread_callout", 1000, 465, 0),
            ("Ra 1.6", "surface_finish", 1000, 585, 0),
            ("DEBURR ALL EDGES", "note", 1000, 705, 0),
        ],
        title=["FLANGE-1001", "REV A", "SCALE 1:1", "SHEET 1 OF 4"],
    ),
    dict(
        part="l_bracket", image="sample_02_bracket_oriented_tilt.png",
        size=(1200, 900), level="oriented",
        description="L-bracket; small image with 30, -45 and 90 degree callouts.",
        native_views=[0, 2], native_vertical=90,
        callouts=[
            ("Ø 9", "dimension", 1000, 95, 0),
            ("± 0.20", "tolerance", 1000, 215, 30),
            ("M8x1.25", "thread_callout", 1000, 350, -45),
            ("Rz 6.3", "surface_finish", 925, 565, 30),
            ("+0.10/-0.05", "tolerance", 1100, 565, 90),
            ("BREAK SHARP EDGES", "note", 1000, 735, 0),
        ],
        title=["BRACKET-2001", "rev b", "SCALE 1:2", "SHEET 2 OF 4"],
    ),
    dict(
        part="bearing_housing", image="sample_03_housing_oriented_hires.png",
        size=(1800, 1350), level="oriented",
        description="High-resolution bearing housing with mixed orthogonal orientations.",
        native_views=[0, 2], native_vertical=90,
        callouts=[
            ("Ø 42", "dimension", 1000, 90, 0),
            ("H7", "tolerance", 910, 260, 90),
            ("± 0.05", "tolerance", 1080, 260, 270),
            ("M12x1.75", "thread_callout", 1000, 425, 180),
            ("Ra 0.8", "surface_finish", 1000, 535, 0),
            ("+0.20/-0.10", "tolerance", 1000, 640, 180),
            ("REMOVE ALL BURRS", "note", 1000, 740, 0),
        ],
        title=["HOUSING-3001", "REV C", "SCALE 1:1", "SHEET 3 OF 4"],
    ),
    dict(
        part="manifold_block", image="sample_04_manifold_noisy_review.png",
        size=(1200, 900), level="standard", degraded=True,
        description="Scanned manifold drawing with blur, speckle noise and a faint note.",
        native_views=[2, 0], native_vertical=0,
        callouts=[
            ("Ø 16", "dimension", 1000, 105, 0),
            ("± 0.25", "tolerance", 1000, 225, 0),
            ("M16x2", "thread_callout", 1000, 345, 0),
            ("Ra 3.2", "surface_finish", 1000, 465, 0),
            ("Rz 12.5", "surface_finish", 1000, 585, 0),
            ("CLEAN INTERNAL PORTS", "note", 1000, 705, 0),
        ],
        title=["MANIFOLD-4001", "REV D", "SCALE 1:2", "SHEET 4 OF 4"],
    ),
]

PATTERNS = [
    ("sheet_metadata", r"^(?:SCALE\s+\d+\s*:\s*\d+|SHEET\s+\d+\s+OF\s+\d+)$", re.I),
    ("revision", r"^REV\s+[A-Z0-9]+$", re.I),
    ("surface_finish", r"^(?:Ra|Rz)\s*\d+(?:\.\d+)?$", re.I),
    ("thread_callout", r"^(?:M\d+(?:\.\d+)?(?:\s*×\s*\d+(?:\.\d+)?)?|\d+/\d+-\d+\s+UNC)$", re.I),
    ("tolerance", r"^(?:±\s*\d+(?:\.\d+)?|\+\d+(?:\.\d+)?/-\d+(?:\.\d+)?|[HhGg]\d{1,2})$", 0),
    ("dimension", r"^(?:[Øø⌀R]\s*)?\d+(?:\.\d+)?$", re.I),
    ("part_tag", r"^[A-Z]{1,12}-\d+[A-Z0-9]*$", re.I),
]


def normalize(raw: str) -> tuple[str, str, float]:
    """Mirror AnchorText app/normalize.py so this generator runs standalone."""
    original = raw.strip()
    c = re.sub(r"(?<=\d)[Oo](?=\s|[xX×]|$)", "0", original)
    c = re.sub(r"(?<=[A-Za-z])[Oo](?=\d)", "0", c)
    c = re.sub(r"(?<=\d)\s*[xX]\s*(?=\d)", " × ", c)
    c = re.sub(r"\s+", " ", c).strip()

    def classify(t):
        return next((k for k, p, f in PATTERNS if re.match(p, t, f)), None)

    def present(t, k):
        return t.upper() if k in {"revision", "surface_finish", "sheet_metadata", "part_tag"} else t

    oc, cc = classify(original), classify(c)
    if cc and c != original:
        return present(c, cc), cc, 0.9
    if oc:
        return present(original, oc), oc, 0.97
    if cc:
        return present(c, cc), cc, 0.9
    return c or original, "note", 0.4


def tag(e):
    return e.tag.split("}")[-1]


def font_path():
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]
    for p in candidates:
        if Path(p).exists():
            return p
    found = subprocess.check_output(["fc-match", "-f", "%{file}", "DejaVu Sans:bold"], text=True).strip()
    if not found:
        raise RuntimeError("A TrueType font with engineering symbols is required.")
    return found


def overlap(a, b, pad=0):
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


class Sheet:
    def __init__(self, size):
        self.size = size
        self.k = size[0] / 1200 * SS
        self.im = Image.new("RGB", (size[0] * SS, size[1] * SS), "white")
        self.d = ImageDraw.Draw(self.im)
        self.regions = []
        self.font = font_path()

    def p(self, x, y):
        return (x * self.k, y * self.k)

    def line(self, a, b, color=INK, width=1.4, dash=None):
        w = max(1, round(width * self.k))
        if not dash:
            self.d.line([self.p(*a), self.p(*b)], fill=color, width=w)
            return
        length = math.dist(a, b)
        if length == 0:
            return
        pos = 0.0
        while pos < length:
            end = min(length, pos + dash[0])
            q1 = (a[0] + (b[0] - a[0]) * pos / length, a[1] + (b[1] - a[1]) * pos / length)
            q2 = (a[0] + (b[0] - a[0]) * end / length, a[1] + (b[1] - a[1]) * end / length)
            self.d.line([self.p(*q1), self.p(*q2)], fill=color, width=w)
            pos += sum(dash)

    def rect(self, box, color=INK, width=1.5):
        self.d.rectangle([self.p(box[0], box[1]), self.p(box[2], box[3])], outline=color,
                         width=max(1, round(width * self.k)))

    def arrow(self, tip, toward):
        dx, dy = toward[0] - tip[0], toward[1] - tip[1]
        n = math.hypot(dx, dy) or 1
        ux, uy = dx / n, dy / n
        base = (tip[0] + ux * 9, tip[1] + uy * 9)
        pts = [tip, (base[0] - uy * 3.5, base[1] + ux * 3.5), (base[0] + uy * 3.5, base[1] - ux * 3.5)]
        self.d.polygon([self.p(*q) for q in pts], fill=BLUE)

    def text(self, raw, expected, cx, cy, angle=0, size=27, source="overlay", color=INK, extra=None):
        normalized, cls, validation = normalize(raw)
        assert cls == expected, (raw, cls, expected)
        font = ImageFont.truetype(self.font, round(size * self.k))
        b = font.getbbox(raw, anchor="ls")
        mask = Image.new("L", (b[2] - b[0] + 8, b[3] - b[1] + 8), 0)
        ImageDraw.Draw(mask).text((4 - b[0], 4 - b[1]), raw, font=font, fill=255, anchor="ls")
        mask = mask.crop(mask.getbbox())
        w, h = mask.size
        rotated = mask.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True) if angle else mask
        left = round(cx * self.k - rotated.width / 2)
        top = round(cy * self.k - rotated.height / 2)
        rb = rotated.getbbox()
        box = [left + rb[0], top + rb[1], left + rb[2], top + rb[3]]
        final_box = [
            math.floor(box[0] / SS), math.floor(box[1] / SS),
            math.ceil(box[2] / SS), math.ceil(box[3] / SS),
        ]
        W, H = self.size
        assert final_box[0] > 18 * W / 1200 and final_box[1] > 18 * W / 1200, (raw, final_box)
        assert final_box[2] < W - 18 * W / 1200 and final_box[3] < H - 18 * W / 1200, (raw, final_box)
        for other in self.regions:
            assert not overlap(final_box, other["bbox"], 4), ("Text overlap", raw, other["text_raw"], final_box, other["bbox"])
        pad = round(4 * self.k)
        background = np.asarray(self.im.crop((box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)).convert("L"))
        assert int((background < 245).sum()) == 0, ("Text overlaps drawing", raw, final_box)

        self.im.paste(color, (left, top, left + rotated.width, top + rotated.height), rotated)
        a = math.radians(angle)
        mx, my = left + rotated.width / 2, top + rotated.height / 2
        polygon = []
        for x, y in [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]:
            polygon.append([
                round((mx + x * math.cos(a) + y * math.sin(a)) / SS, 2),
                round((my - x * math.sin(a) + y * math.cos(a)) / SS, 2),
            ])
        region = dict(
            id=f"r{len(self.regions) + 1:02d}",
            text_raw=raw, text_normalized=normalized, text_class=cls,
            rotation_degrees=angle, bbox=final_box, polygon=polygon,
            domain_validation_score=validation, source=source,
        )
        if extra:
            region.update(extra)
        self.regions.append(region)


def read_views(path):
    root = ET.parse(path).getroot()
    views = []
    current = None
    for e in root:
        if tag(e) == "text":
            current = dict(name="".join(e.itertext()), groups=[])
            views.append(current)
        elif tag(e) == "g" and current is not None:
            if any(tag(c) == "rect" for c in e):
                continue  # native title block is replaced by the sample title block
            current["groups"].append(e)
    if len(views) != 4:
        raise ValueError(f"Unexpected Sculta SVG layout in {path}")
    return views


def coords(e):
    return (float(e.get("x1")), float(e.get("y1"))), (float(e.get("x2")), float(e.get("y2")))


def draw_view(sheet, view, cell, native_vertical):
    x0, y0, x1, y1 = cell
    geometry = [g for g in view["groups"] if g.get("stroke") != "#2563eb"]
    dims = [g for g in view["groups"] if g.get("stroke") == "#2563eb"]
    points = [p for g in geometry for e in g if tag(e) == "line" for p in coords(e)]
    gx0, gy0 = min(p[0] for p in points), min(p[1] for p in points)
    gx1, gy1 = max(p[0] for p in points), max(p[1] for p in points)
    right_space = (100 if native_vertical == 0 else 70) if dims else 22
    bottom_space = 62 if dims else 22
    ax0, ay0 = x0 + 22, y0 + 22
    ax1, ay1 = x1 - right_space, y1 - bottom_space
    scale = min((ax1 - ax0) / max(gx1 - gx0, 1), (ay1 - ay0) / max(gy1 - gy0, 1))
    ox = (ax0 + ax1) / 2 - (gx0 + gx1) / 2 * scale
    oy = (ay0 + ay1) / 2 - (gy0 + gy1) / 2 * scale

    def tr(p):
        return (p[0] * scale + ox, p[1] * scale + oy)

    for g in geometry:
        hidden = bool(g.get("stroke-dasharray"))
        for e in g:
            if tag(e) == "line":
                a, b = coords(e)
                sheet.line(tr(a), tr(b), (190, 198, 209) if hidden else INK,
                           0.65 if hidden else 1.8, (4, 3) if hidden else None)

    labels = []
    for g in dims:
        lines = [e for e in g if tag(e) == "line"]
        texts = [e for e in g if tag(e) == "text"]
        assert len(lines) == 6 and len(texts) == 2
        for j, t in enumerate(texts):
            ext1, ext2, dim = lines[j * 3:j * 3 + 3]
            a, b = coords(dim)
            native = "".join(t.itertext())
            m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*mm", native)
            if not m:
                raise ValueError(f"Unexpected native dimension: {native}")
            value = f"{float(m.group(1)):g}"
            if j == 0:
                # Place the horizontal dimension below the geometry.
                bottom = gy1 * scale + oy
                yy = bottom + 16
                for ext in (ext1, ext2):
                    p, q = coords(ext)
                    px = tr(p)[0]
                    sheet.line((px, tr(p)[1] + 4), (px, yy + 5), (100, 116, 139), 1)
                da, db = (tr(a)[0], yy), (tr(b)[0], yy)
                labels.append((value, native, (da[0] + db[0]) / 2, yy + 22, 0))
            else:
                right = gx1 * scale + ox
                xx = right + 16
                for ext in (ext1, ext2):
                    p, q = coords(ext)
                    py = tr(p)[1]
                    sheet.line((tr(p)[0] + 4, py), (xx + 5, py), (100, 116, 139), 1)
                da, db = (xx, tr(a)[1]), (xx, tr(b)[1])
                if native_vertical:
                    labels.append((value, native, xx + 24, (da[1] + db[1]) / 2, native_vertical))
                else:
                    labels.append((value, native, xx + 35, (da[1] + db[1]) / 2, 0))
            sheet.line(da, db, BLUE, 1.2)
            sheet.arrow(da, db)
            sheet.arrow(db, da)
    return [(lab, view["name"]) for lab in labels]


def degrade(im):
    arr = np.asarray(im).astype(np.float32)
    # Slightly warm paper and reduced print contrast.
    arr = 28 + arr * (232 - 28) / 255
    arr += np.array([4, 2, -5], dtype=np.float32)
    im = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.75))
    arr = np.asarray(im).astype(np.float32)
    rng = np.random.default_rng(2026)
    arr += rng.normal(0, 5.0, arr.shape[:2])[..., None]
    speckles = rng.random(arr.shape[:2])
    arr[speckles < 0.006] -= 65
    arr[speckles > 0.997] += 25
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def build():
    references = {}
    unmatched = "RZ 12.5"  # normalized form of the deliberate unmatched callout "Rz 12.5"
    for s in SAMPLES:
        texts = [(c[0], c[1]) for c in s["callouts"]]
        texts += list(zip(s["title"], ["part_tag", "revision", "sheet_metadata", "sheet_metadata"]))
        for v in read_views(ROOT / f'{s["part"]}.svg'):
            for g in v["groups"]:
                if g.get("stroke") == "#2563eb":
                    for t in g:
                        if tag(t) == "text":
                            texts.append((f'{float("".join(t.itertext()).split()[0]):g}', "dimension"))
        for raw, cls in texts:
            n, actual, _ = normalize(raw)
            assert actual == cls
            if n != unmatched and n not in references:
                references[n] = dict(id=f"ref-{len(references) + 1:03d}", text=n, text_class=cls)

    output = []
    for s in SAMPLES:
        sheet = Sheet(s["size"])
        sheet.rect((16, 16, 1184, 884), width=2)
        sheet.line((820, 16), (820, 790), (100, 116, 139), 1.2)
        sheet.line((16, 790), (1184, 790), INK, 1.5)

        views = read_views(ROOT / f'{s["part"]}.svg')
        first, second = s["native_views"]
        # Preserve the two most informative orthographic views plus the isometric view.
        # Use a larger primary view on the upper half and two views below.
        placements = [
            (first, (16, 16, 820, 425)),
            (second, (16, 425, 418, 790)),
            (3, (418, 425, 820, 790)),
        ]
        labels = []
        for idx, cell in placements:
            labels.extend(draw_view(sheet, views[idx], cell, s["native_vertical"]))

        title_x = [16, 360, 580, 850, 1184]
        for x in title_x[1:-1]:
            sheet.line((x, 790), (x, 884), INK, 1.2)

        for (value, native, x, y, angle), view_name in labels:
            sheet.text(value, "dimension", x, y, angle, size=25, source="sculta_dimension",
                       color=BLUE, extra=dict(sculta_text=native, view=view_name))

        for raw, cls, x, y, angle in s["callouts"]:
            faint = bool(s.get("degraded") and cls == "note")
            sheet.text(raw, cls, x, y, angle, size=23 if cls == "note" else 30,
                       color=(190, 190, 190) if faint else INK,
                       extra=dict(degradation="low_contrast") if faint else None)

        for i, (raw, cls) in enumerate(zip(s["title"], ["part_tag", "revision", "sheet_metadata", "sheet_metadata"])):
            sheet.text(raw, cls, (title_x[i] + title_x[i + 1]) / 2, 837, size=28)

        for r in sheet.regions:
            r["id"] = f'{s["part"]}-{r["id"]}'
            r["expected_matched_ref"] = references.get(r["text_normalized"])
            if r["text_normalized"] == unmatched:
                r["expected_unmatched"] = True
            held = r["domain_validation_score"] < 0.6 or r.get("degradation") == "low_contrast"
            r["expected_release_state"] = "held" if held else "released"
            if r["domain_validation_score"] < 0.6:
                r["review_reason"] = "Notes have domain validation score 0.4, below the 0.6 release threshold."
            elif held:
                r["review_reason"] = "Faint text is intended to reduce OCR confidence below 0.85; not verified by OCR."

        im = sheet.im.resize(s["size"], Image.Resampling.LANCZOS)
        if s.get("degraded"):
            im = degrade(im)
        im.save(ROOT / s["image"])
        output.append(dict(
            image=s["image"], width=s["size"][0], height=s["size"][1],
            source_script=f'{s["part"]}.sculta', source_svg=f'{s["part"]}.svg',
            description=s["description"], expected_work_level=s["level"],
            expected_review=any(r["expected_release_state"] == "held" for r in sheet.regions),
            degradation=dict(gaussian_blur_radius=0.75, noise_sigma=5.0, speckle_fraction=0.006,
                             contrast_reduced=True, seed=2026) if s.get("degraded") else None,
            regions=sheet.regions,
        ))
        print(f'{s["image"]}: {im.width}x{im.height}, {len(sheet.regions)} regions')

    classes = {r["text_class"] for s in output for r in s["regions"]}
    assert classes == {p[0] for p in PATTERNS} | {"note"}
    (ROOT / "reference_source.json").write_text(json.dumps(list(references.values()), indent=2, ensure_ascii=False) + "\n")
    gt = dict(
        schema_version=1,
        reference_source="reference_source.json",
        coordinate_system="Pixels in the final PNG; origin top-left; bbox = [x1, y1, x2, y2].",
        rotation_convention="Degrees counterclockwise as displayed. AnchorText's oriented ensemble instead reports its corrective recognition rotation.",
        verification="Expected labels are synthetic ground truth; live PaddleOCR has not been run.",
        samples=output,
    )
    (ROOT / "ground_truth.json").write_text(json.dumps(gt, indent=2, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--regenerate", action="store_true", help="Regenerate SVG blueprints with npx sculta-3d.")
    args = parser.parse_args()
    if args.regenerate:
        for s in SAMPLES:
            p = s["part"]
            subprocess.run(["npx", "-y", "sculta-3d", "draw", "--out", f"{p}.svg", f"{p}.sculta"],
                           cwd=ROOT, check=True)
    build()


if __name__ == "__main__":
    main()
