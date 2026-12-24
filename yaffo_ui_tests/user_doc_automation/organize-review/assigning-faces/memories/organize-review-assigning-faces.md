# organize-review/assigning-faces — shot notes

## faces-assign-01-overview.webp (clip .main-container-layout)
- 2026 run: recapture 2784x2992 -> 2784x3006 device px = the same +7 CSS px frame
  growth as shot 02 (and the locations incident). 84,646 px differ (~1.0%), all in
  the sidebar column: "Assign Selected" button and the Filters card from
  "Similarity Threshold" down (labels/values doubled by a small vertical offset,
  plus a bottom edge band). Faces, header counts (54 of 54, 14 faces, Cluster 0,
  50%, 2,000) and all text are identical.
- Consequence of the same 100vh/sticky height rounding drift, not a product
  change -> environment_instability, quarantine. Do not promote a reframed shot
  whose sidebar content moved.
- Prose updated 2026-12-24: added "Include ignored faces" bullet to the Filters
  list and a paragraph in "Ignore Faces" (ignored faces rejoin the groups marked
  as ignored; header then counts unassigned and ignored faces together).
  Walkthrough unchanged — all five shots still frame the same selectors. Note
  the Person filter is hidden in Similarity mode (filters/_people.html skipped),
  so shot 01/02 no longer show it; the page never described that control.
- 2026-12-24 recapture: real product change, not frame drift. Header now
  "Showing 1–54 of 54 unassigned faces" (template prints first–last),
  Person filter hidden in similarity mode (filters/_people.html skipped when
  group_by=similarity), new "Include ignored faces" checkbox + info tip
  ("Faces you ignored earlier join the groups, marked Ignored."). Cluster 0 is
  now 29 faces, Oct 10 2015 – Jul 12 2026 (similarity band recalibrated to
  buffalo_l (0.10, 0.80), so 50% ≈ cosine 0.45 pulls look-alikes together).
  Untouched count 54 of 54. Layout clean, prose unaffected -> intended_change,
  promote.

## faces-assign-04-refine.webp (clip .suggestion-group:visible)
- 2026-12-24 run: committed shot was still the pre-recalibration capture — Cluster 0
  with 14 faces (Oct 10 2015 – Jul 11 2021), 2 rows, footer "Showing 1–14 of 14
  faces" plus the cluster pager row (First/Previous/Page 1 of 1/Next/Last). New
  capture is 2104x1390 (was 2104x1064): Cluster 0 with 29 faces (Oct 10 2015 –
  Jul 12 2026), 4 rows, first face deselected as the caption says, Shuffle
  disabled (29 < SAMPLE_SIZE 50), footer "Showing 1–29 of 29 faces". Same 29-face
  cluster shot 01 already promoted -> intended_change, promote.
- Prose still holds: the page quotes no face count, no cluster pager and no date
  range; "Shuffle … only when a cluster contains more faces than the current
  thumbnail page" matches the greyed Shuffle; "Clear selection" is the chip's
  label while the whole cluster is selected (it reads "Select all 29 faces" once
  one face is removed).
- Resolved: that capture had no pager row because the 29-face card was taller than
  the 900px viewport, which cuts the clip. The app still shows the pager. The
  viewport is now 1600px; a missing bottom edge means it is too short again.

## faces-assign-02-controls.webp (clip .sidebar-container)
- 2026 run: recapture 624x2992 -> 624x3006 device px = +7 CSS px of sidebar frame
  height (1496 -> 1503 CSS). 54,334 px differ (~2.9%), concentrated in the Filters
  card below the "Group by" row, where labels/values render doubled by a small
  vertical offset — i.e. the lower part of the sidebar reflowed with the frame.
- Content is identical: same Actions panel (Assign to Person, Assign Selected,
  Ignore Selected, Create Person, KEYBOARD SHORTCUTS 1-4 Elena/Marcus/Maya/Theo,
  Enter / i or 0, gear, "Press ? for help") and same Filters values (All Years,
  All Months, Any Person, Similarity, 50%, 2,000, Apply/Clear Filters).
- `assigning-faces.lock.json` dependency hashes unchanged (sidebar.css, faces/index.css,
  templates/faces/index.html, etc.), so this cannot be a product change.
- Same +7 CSS px frame growth as the recorded `organize-review/locations` incident
  (1596 -> 1603 CSS). Treat as viewport/height rounding drift -> quarantine; do not
  promote a reframed shot whose content moved.
- If the 7 px growth recurs every run, the sidebar height is not reproducible
  (100vh / sticky rounding) and the crop strategy needs a fixed height instead.
- Page prose unaffected; no sentences needed edits.

## Threshold: 80% since 2026-12-24
- The Similarity shots here and faces-review.webp use 80%, chosen so the first
  cluster is Maya alone (7 faces, "Cluster 3"). 78-80% gives the same 7, 77% and
  below mixes in Theo or splits differently, 50% mixes three people (29 faces).
  Notes above about a 14- or 29-face "Cluster 0" describe older captures.
