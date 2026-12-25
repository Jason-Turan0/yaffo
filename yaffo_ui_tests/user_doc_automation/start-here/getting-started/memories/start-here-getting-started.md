# start-here/getting-started — shot notes

## media-detail.webp
- Clip `.photo-viewer`, whose height is `calc(100dvh - 60px)`
  (`yaffo/web/static/media/view.css`), so the captured frame is viewport/dvh-derived and
  gets capped by the visible viewport.
- 2026 run: recapture 2784x2092 -> 2784x2106 (+14 device px = +7 CSS px). 39181 px
  differ, but 2784x14 = 38976 of them are the new bottom band; only ~200 px differ
  inside the overlap (the "No tags" placeholder at the sidebar's bottom edge, which was
  cut off before). No dependency in `getting-started.lock.json` changed, and the photo,
  file info, location, people (3), faces (3) and labels (2) are pixel-identical.
- Same signature as organize-review/locations `locations-map.webp` (3192 -> 3206, thin
  bottom band): viewport/100dvh frame rounding, not a product change -> quarantine.
  A reframed shot, so the "tiny + not reframed" promote exemption does not apply.
- Watch for recurrence: if the 7 px frame growth returns run after run, the pane height
  is not reproducible and the shot needs a fixed crop (e.g. clip a wrapper with a pinned
  height) rather than a new baseline.
- Recurrence: same +14 device px bottom band seen again on a later run (now with a large
  dependency diff on the page: media/view.css, responsive.css, index.css, nav.js...). Geometry
  is still dvh/viewport-derived, content inside the overlap still pixel-identical, so still
  fixture/frame, not the product change the diff touches -> quarantine, still needs a pinned crop.
- Prose unaffected: the section text lists preview / file info / capture date+device /
  location / people / faces / labels, all still visible; nothing describes the tags
  section.

- 2026 run: 1199 px differ (0.0198%), one 203x89 box at the sidebar's label
  block: "LABELS (2)" + `cake` -> "LABEL (1)" + `birthday party` only. Photo,
  file info, location, people (3), faces (3), tags (0) pixel-identical, no
  dependency change. Labels are saved-search phrase matches
  (`yaffo/lib/search/labels.py`, LABEL_THRESHOLD 0.093); `birthday party` is a
  STARTER_LABEL (migration 024), `cake` survived 024 only because it had photos,
  so its rows are recomputed from embeddings on a fixture rebuild and follow
  the search model -> non-reproducible fixture label, not product or capture.
  Material (a label/count, not noise), so quarantine, not promote.
- Fix applied: `media-detail.webp` now ignores
  `.detail-section:has(.labels-chips)` (whole section, heading included), the
  same "host/fixture-dependent, not what this shot is about" treatment as
  `.media-dir-path` in settings-overview. The chips are documented by their own
  shot on organize-review/labels (`media-labels.webp`, same photo, clips the
  same section), so nothing is lost. Prose still holds: "any automatic labels"
  makes no count claim.

## gallery-home.webp
- 2026 run: 12618 device px differ (0.2836% of the 2784x1600 frame), all inside one 242x82
  device box at (2468, 73) = the header's Grid|Timeline `view-toggle` (`yaffo/web/templates/index.html`
  + `.view-toggle` in `yaffo/web/static/index.css`). Frame size, clip, grid, sidebar, subtitle count
  ("Showing 25 of 32 photos") and both card rows are pixel-identical; the labels and the active
  (Grid) state match too.
- No dependency hash in `getting-started.lock.json` changed, so the same templates + CSS rendered
  this one control a pixel or two differently: the pill is right-aligned and content-sized, so its
  width and edges follow text metrics. Not a product change, not a capture error, not a broken
  render -> environment_instability.
- 0.2836% is ~3x the 0.1% "tiny variation" promote gate and the whole control repainted, so do not
  adopt: quarantine. If the toggle keeps jittering run after run, pin the header metrics (fixed-size
  view-toggle / explicit crop) instead of chasing a baseline.
- 2026 run (later): gallery-home gained the description search bar above the
  Photo Library header (`_photo_search.html`, `filters/photo_search.js/css`,
  `home.py` `q` param + 'Save as label' in the dependency diff). Frame
  2784x1598 -> 2784x1710 (+112 device px = the new bar's height); grid, sidebar,
  "Showing 25 of 32 photos" and all cards just shifted down. Real product change
  -> intended_change / promote. Walkthrough framing (clip `.main-container-layout`,
  rows pin 2 photo-grid rows) still fine, no change needed.
- Prose brought into line: "Browse Your Library" now mentions typing a
  description in the search box above the grid and clicking **Search**, links to
  library-basics/browsing-filtering.md#search-by-description, and the alt text
  names the search box.