# Labels Tests — Current State (2026-12-24)

## Status
- Written from `yaffo_ui_tests/specs/labels.yaml`.
- Needs the photo search model in the test app; without it `/labels/new` can't match photos and `#label-save` stays disabled.

## Label Page
- `/labels/new?phrase=...` and `/labels/<id>`. `#label-save` is enabled once the matches are loaded; the first one takes a few seconds while the model loads.
- `#label-photos` holds `.label-photo` buttons and one `.label-line`, right after the last photo that gets the label. Only the photos around the line are on the page.
- Clicking a photo puts the line after it. Photos with equal scores (copies) stay on the same side, so the line may land one further.
- `[data-note]` paragraphs say what happened (`moved`, `none`, `empty`, `failed`); one is visible at a time.
- Save, Cancel and Delete return to the gallery as it was. Messages are `.alert`.
- The gallery header has one link: "Save as label" for a search, "Edit label" when a label already has that phrase or one label is filtered.

## Gallery / Details
- Gallery label filter uses a `.multi-select-wrapper` containing `input[name="labels"]` options.
- The match type is a hidden radio group, not a select: `#labels-match-type input[value="any|all"]`. It becomes visible only after at least two labels are selected.
- Apply filters through `#filter-form button[type="submit"]`; selected labels appear in the query string as `labels=...` and `labels-match-type=...`.
- Filter option labels use `data-label` for display text, but the submitted `labels` query parameters are numeric option values.
- Photo cards are `.photo-card`; the media view path is embedded in `onclick="window.open('/media/view/{id}', '_blank')"`.
- Media detail labels render inside a `.detail-section` with an `h3` containing `Label` or `Labels`. If labels exist, chips are `.labels-chips .label-chip`; otherwise the section contains `.no-data` text `No labels`.

## Test Data / Stability Notes
- Which photos match depends on the model and the sample images. Tests don't assume that a photo has a specific label.
- The suite is serial because it creates and deletes a label.
