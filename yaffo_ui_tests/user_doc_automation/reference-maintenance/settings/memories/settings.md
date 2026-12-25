# reference-maintenance/settings — settings-overview.webp

- The shot clips `.main-content`, so it includes System Information at the bottom.
  Its `Build Version` and `Build Timestamp` values differ on every build (a source
  build renders "development build" instead of a timestamp). Both `code` values are
  in `ignoreRegions`; the rest of the section (paths, models) is stable.
- `#thumbnail-stats` renders `#thumbnail-count` and `#thumbnail-size` from the
  NDJSON stats stream. The count differs with the fixture's generated thumbnails
  (seen 128 -> 96 files), so ignore both `#thumbnail-count` and `#thumbnail-size`.
  `setup` waits for `#thumbnail-size` to leave "Counting…", which also means the
  final count has landed (the `done` record sets both).
- Layout is stable: `.main-container` went to 2400px but `.settings-page` caps the
  column at 1360px, the same width the old 1400px container gave it.
