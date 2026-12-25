# start-here/ask-yaffo — notes

## 2026-09 shot review: ask-yaffo-change-card.webp
- The recapture shifted the whole page down 112 px because the Photo Library
  gained the new description search bar (`_photo_search.html`: combobox
  "Search your photos", placeholder "Describe a photo, like “kids building a
  sandcastle”", "Search" button). Intended app change, not a capture defect.
- The Ask Yaffo panel content in that shot is unchanged; all annotations are
  selector-driven in the walkthrough, so no coordinates/selectors needed edits.
- Page prose does not describe the library header, so nothing had to change.
  The Labels bullet ("Photos that fit get a new label in the background.")
  already matches the new `add_label_to_vocabulary` help string.
- Side effect: at the 1200x860 whole-viewport framing the gallery's bottom row
  dates are now clipped ~112 px at the bottom edge (background only, not the
  annotated subject). Left as is.

## 2026-09 shot review: ask-yaffo-conversation.webp
- Reframed 2784x1854 → 2864x1854 (40 CSS px wider clip). Cause is the container
  width change: base.css `.main-container` / `.navbar-container` max-width
  1400 → 2400, plus `.assistant-panel-page { max-width: 1090px }`. Panel and
  message box grow with it; the two right-aligned user bubbles shift right
  (hence the ~162k differing pixels, plus the new right-hand column that can't
  align). Conversation content, sidebar and message box text unchanged.
- Intended app change → promote. No prose describes the panel width.

## Environment
- The MCP browser is unusable here: chrome-for-testing is not installed, so
  visual checks must be done from the provided images.
