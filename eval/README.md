# Offline Sculta evaluation

Synthetic engineering drawings for AnchorText, built from Sculta 0.5.1 blueprints. Runtime API code is unchanged. `make demo` and `make check` stay offline: they score fixtures and a ground-truth engine, and they do not call S3 or download PaddleOCR.

## Sample set

| Image | Size | Expected `work_level` | What it stresses |
|---|---|---|---|
| `sample_01_flange_standard.png` | 1200×900 | `standard` | Horizontal text only |
| `sample_02_bracket_oriented_tilt.png` | 1200×900 | `oriented` | 30°, −45°, and 90° callouts |
| `sample_03_housing_oriented_hires.png` | 1800×1350 | `oriented` | Longest side ≥ 1600 px, mixed 0/90/180/270° text |
| `sample_04_manifold_noisy_review.png` | 1200×900 | `standard` | Blur, speckle, faint note, unmatched `Rz 12.5` |

`ground_truth.json` labels 57 regions across all eight text classes. `reference_source.json` has 46 entries and omits `RZ 12.5` so the matcher can be scored on unmatched text.

Native Sculta labels such as `120.000 mm` are redrawn as `120`. AnchorText classifies a dimension with a unit suffix as a `note`.

## Score a local run

In-process TestClient, local reference JSON, no S3:

```bash
uv run python eval/eval_samples.py --engine ground-truth
uv run python eval/eval_samples.py --engine ground-truth --json /tmp/anchortext-eval.json
```

`--engine ground-truth` feeds the labeled polygons and transcripts through `/v1/detect` so routing, normalization, matching, and the release bar can be checked without a model. Live OCR needs the optional extra and a real engine:

```bash
uv sync --extra ocr
uv run python eval/eval_samples.py --engine paddle
```

Against a running server (`make dev`):

```bash
# upload eval/reference_source.json to S3 first
uv run python eval/eval_samples.py \
  --base-url http://127.0.0.1:8000 \
  --api-key "$ANCHORTEXT_API_KEY" \
  --source-location s3://your-bucket/reference_source.json
```

`--source-id` skips registration when the source is already configured. HTTP mode uses the server's S3 loader; the in-process modes inject `reference_source.json` and still register a dummy `s3://` URI so the public match-config contract stays the same.

The summary reports:

- `work_level` routing against `ground_truth.json`
- transcript recall and precision per image and per `text_class`
- reference `matched_ref` / `match_score` accuracy, including the unmatched `RZ 12.5` probe
- released vs held counts, for calibrating the placeholder release-bar cutoffs

With the current RapidFuzz cutoff, `RZ 12.5` can still match the dimension `12` at score 0.90 when the exact reference entry is absent. The eval reports that false match; it does not change matcher behavior.

## Rebuild the drawings

The committed PNGs, SVGs, and JSON labels are the evaluation fixtures. Rebuild only when the sheets need to change.

Native blueprints:

```bash
npx -y sculta-3d draw --out eval/flange_4bolt.svg eval/flange_4bolt.sculta
npx -y sculta-3d draw --out eval/l_bracket.svg eval/l_bracket.sculta
npx -y sculta-3d draw --out eval/bearing_housing.svg eval/bearing_housing.sculta
npx -y sculta-3d draw --out eval/manifold_block.svg eval/manifold_block.sculta
```

Or regenerate every SVG, then the sheets:

```bash
uv run --with pillow python eval/build_samples.py --regenerate
```

Without `--regenerate`, `build_samples.py` reads the committed SVGs and rewrites the PNGs, `ground_truth.json`, and `reference_source.json`. Regeneration needs Node for `npx`, Pillow, NumPy, and a TrueType font with engineering symbols (DejaVu Sans Bold is enough).
