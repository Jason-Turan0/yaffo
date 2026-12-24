# Face benchmark findings (Nov 2026)

Context for picking this work up again. Covers the labeled test set, the scripts, and
what each experiment found. Only the CoreML change (candidate 1) has reached app code
(`yaffo/`). `README.md` still describes
the older Turan-Benchmark folder dataset and is out of date.

## Test set

- **Location:** `/Volumes/Jason-SDHC/yaffo-testset/`. It holds `manifest.json`,
  `labels.json`, `proposals.json`, `photos/`, `videos/` and `_cache/` (rendered jpgs and
  video frames, with PNGs in `_cache/frames_png/`).
- **Contents:** 800 photos and 123 videos, sampled from the production library by
  `build_testset/select_sample.py`.
  - Seed 20261111.
  - Photo buckets: A 400 representative, B 250 coverage, C 150 hard. Videos: 45 / 45 / 30.
  - Bursts deduplicated within 10 s.
  - Dev/test split by day.
- **Labels:** Jason labeled everything in `labeler/` (stdlib server, port 5055).
  - 1,526 real photo faces.
  - 725 photos checked for missed faces.
  - Missed faces were proposed by the 640 and 960 detectors (`propose_faces.py`) and each
    one was decided by hand.
- **Birth years:** `people.json` in the test set folder (personal data, kept out of this repo) drives the life-stage galleries.
  `facebench/testset.py` marks a label's life stage unknown when its date is before the
  person's birth (p1831, p1834, p1836, p1838, p1839, p1841, p15632).
- **Production DB:** read only, with sqlite `mode=ro`
  (`~/Library/Application Support/yaffo/yaffo.db`).

## Scripts

| Script | What it does |
|---|---|
| `run.py` | Detection and recognition per backend; caches results to `results/cache/<backend>.pkl` (invalidated when the config changes) |
| `facebench/evaluate.py` | IoU-0.4 matching, metrics, and gallery strategies (stage_medoid = app, all_faces, random_k8, kmedoids_k3/5/8, cover) |
| `facebench/backends.py` | Configurable `InsightFaceBackend`, the `insightface_experiments()` variants, `quality_backend(pack)` |
| `compare_prod.py` | Production assignments vs labels |
| `quality_report.py` | Which per-face signals predict unrecognizable faces (AUC) |
| `video_tracks.py` | Frame grouping and track-matching experiment (`--dedup`, `--pack`, `--matches`) |
| `video_thresholds.py` | Honest dev→test thresholds with clip-bootstrap 95% CIs |

`build_testset/` is build-only: `select_sample.py` created the test set from the
production library, and `fix_orientation.py` corrected its boxes. Benchmark runs never use
them and never open the production database; they read only the test set folder. Rerun
`select_sample.py` only to build a new test set, with a new `--out` folder: `--force`
replaces the manifest that the existing labels depend on.

Results text files are in `results/`. The main ones:
- `testset-v2.2.txt`
- `insightface-experiments-final.txt`
- `quality-report.txt`
- `video-tracks*.txt`
- `video-thresholds.txt`

## How production is doing (`compare_prod.py`)

- **Photos:** about 99% of auto-assigned faces are correct. The main error is family
  faces that were never assigned: 58 in photos, 120 in videos.
- **Videos:** 15 errors between two siblings, all with similarity below 0.35.
- **Old indexer bug:** photos indexed by the old code have no width stored, so faces in
  rotated photos had raw-buffer boxes. In the test set, 103 faces in 69 photos were fixed
  with `build_testset/fix_orientation.py`. **Production still has the bad boxes.** Don't
  fix them with a library re-index: it deletes every face on the photo along with its
  person assignment or ignored status. Repair the boxes in place instead.
- **Birthdates:** the estimated birthdates in the app are wrong for 8 people. Real
  years are in `people.json`.

## Detection (725 checked photos)

| Config | Recall | Notes |
|---|---|---|
| buffalo_l 640 (app) | 91% | Family 98%, strangers 82%, tiny faces 37%; 95 ms |
| det 320 | 74% | |
| det 960 | 97% | |
| multi-scale 640+960 | 100% | 302 ms |
| buffalo_m | 85% | 57 ms |
| OpenCV YuNet | 81% | 60% precision |

The misses are almost all small faces of strangers. Family recall at 640 is already 98%.

## Photo recognition (threshold 0.485)

Format: correct / wrong / missed. The gallery is enrolled from the other split.

| Gallery | Result |
|---|---|
| stage_medoid (app: one medoid per life stage) | 67 / 0 / 33 |
| kmedoids_k8 | 76 / 1 / 24 |
| all_faces | 86 / 2 / 12 |

More reference embeddings per person is the biggest lever for photos. Doing this in the
app would need a schema change to `people_embeddings`.

## Runtime and model variants (`insightface-experiments-final.txt`)

- **CoreML provider:** 68 ms/image against 252 ms on CPU. Embeddings have cosine ≥ 0.996
  with CPU, so no re-index is needed. It's Apple-only; DirectML would be the Windows
  equivalent, and Linux would stay on CPU with optional CUDA or OpenVINO. **App bug:**
  `ctx_id` must be ≥ 0 for non-CPU providers, or InsightFace forces CPU
  (`yaffo/lib/faces/face_analysis.py`). **640 only:** the detector crashes under CoreML at 320
  and 960, so those sizes must detect on the CPU; embedding can stay on CoreML.
- **Dropping genderage:** no measurable time saved.
- **Flip test-time augmentation:** +4 photo and +3 video faces found, at twice the
  embedding cost.
- **buffalo_m:** embeddings drift (median cosine 0.935 against buffalo_l), but
  recognition accuracy is the same.
- **antelopev2 (R100 Glint360K):**
  - Photos tie with buffalo_l, top-match accuracy is slightly worse, and it behaves
    unpredictably with k-medoids galleries.
  - Clearly better on video (below).
  - 370 ms/image on CPU.
  - Would need a full re-index and new thresholds; its scores run lower than buffalo_l's.

## Quality signals (`quality-report.txt`)

These predict family faces the recognizer can't place.
- **embedding_norm:** AUC 0.82 on photos, 0.84 on video. Dropping the lowest 10% of photo
  faces catches 55% of unrecognizable faces and costs 4% of good ones.
- **det_score:** AUC 0.84 on photos, 0.82 on video.
- **Logistic combination:** AUC 0.90 on photos, 0.87 on video.
- **Not-a-face:** too few examples to say (7 in photos, 4 in video).
- **App gap:** the app doesn't store embedding_norm, which is the prerequisite for any
  quality gate.

## Other app behavior noted

- **Same person twice in one image** happened 6 times (p641, p30, p20881, p48389, p49757,
  v42505). Photo auto-assign (`auto_assign_faces_automation.py` `_assign_faces`) matches
  each face independently.
- **Video deduplication** (`yaffo/lib/indexing/index_video.py` `_dedup_faces`) is greedy against
  each cluster's current representative:
  - faces join a cluster at cosine ≥ 0.5;
  - the representative is swapped for the best-quality crop (det_score × min_side × sharpness);
  - there's no same-frame constraint;
  - faces smaller than 50 px are dropped.
- **Video frame sampling:** one frame every 3 s, at most 20 frames per video.

## Video: clip-level "who is in this video"

148 appearances of family members across 123 clips (58 dev, 65 test). Frames are those
the app samples (1,265).

### Grouping sweep (`video-tracks-sweep.txt`, buffalo_l)
- The app's 0.5 cutoff is right at the edge. It makes 513 tracks for 148 real
  appearances, with no track mixing two people. Below 0.5, tracks start mixing people:
  3 at 0.45, 6 at 0.40, 11 at 0.30, 18 at 0.20.
- Mean-of-track matching collapses once tracks mix people. Max holds up better.
- The rule that two faces in the same frame can't be the same person never helped
  meaningfully.

### Honest check (`video-thresholds.txt`)
Thresholds were picked on one split and scored on the other; the ranges are 95%
bootstrap CIs by clip.

| Setup | Fixed 0.485: precision / recall | Honest ~95% precision: recall | Honest ~99% precision: precision / recall |
|---|---|---|---|
| buffalo_l, best crop (app today) | 99% / 60% [51–68] | 75% | 94% / 61% (misses its target) |
| buffalo_l, mean or max of track | 98–99% / 65–66% | 72–76% | 97–98% / 59–61% |
| antelopev2, best crop | 100% / 66% | 85% | 99% / 69% |
| antelopev2, mean of track | 100% / 70% [62–78] | 85% | 99% / 71% |
| antelopev2, max of track | 100% / 70% | 85% | 99% / 73% |
| antelopev2, every face on its own (no grouping) | 99% / 70% | 77% | 99% / 70% |

Conclusions:
- **antelopev2 is a robust video gain:** +7 to +12 points of recall over today. The CIs
  exclude 0 in nearly every comparison, and it holds precision at an honestly chosen
  threshold.
- **Frame combining with buffalo_l is not a real gain.** It gives +5 to +6 at the fixed
  0.485 threshold only; with honest thresholds it comes to −3 to +1. Averaging shifts the
  scores up, which acts like lowering the threshold. **Don't ship it on its own.**
- **Thresholds are unstable at this sample size.** buffalo_l's 99% threshold is 0.39 on
  dev against 0.53 on test; antelopev2's is 0.41 against 0.49. Set production thresholds
  on more data.

## Candidate app changes (each is a separate change)

1. **CoreML provider and the `ctx_id` fix.** Implemented Dec 2026. About 3.7× faster indexing on Mac with no
   re-index.
2. **Repair boxes in place on rotated photos** that the old indexer handled (a re-index
   would delete their assignments).
3. **Several reference embeddings per person** (k-medoids or all faces). The biggest
   photo gain; needs a schema change.
4. **Store embedding_norm** and use it as a quality gate for auto-assign and suggestions.
5. **antelopev2 for video,** with track mean or max. Most of the video gain; needs its own
   embeddings and thresholds, a second model, and a schema change.

## Open next steps

- A larger gallery and threshold test using production's trusted assignments, to
  stabilize the thresholds.
- antelopev2 photo performance with honest thresholds, before considering it for photos.
- Bootstrap CIs and honest thresholds in the main photo harness (`run.py` /
  `evaluate.py`).
