# organize-review/labels — notes

- Rewritten 2026-12: labels are saved searches (docs/development/photo-search.md). The
  vocabulary in Settings, the Classify labels automation, its confidence threshold, and
  Re-classify are gone. Don't bring them back.
- Shot set: new-label.webp, media-labels.webp.
- Starter labels = the 15 names in STARTER_LABELS
  (scripts/db/migrations/024_MIGRATION_20261225_labels_as_searches.py); the page lists all.
- The walkthrough answers the save POST with a stub page (a 204 would hang the click). Everything else is a real read.
- The first search in a fresh app loads the model, which takes a while under emulation.
