# Photo Search and Labels

How searching photos by description works, and how labels are built on it.

## Overview

SigLIP 2 (ViT-B/16) has two encoders that turn photos and phrases into vectors of the
same space. A phrase's dot product with a photo's vector says how well it describes the
photo.

1. The `prepare_search` automation encodes each photo once and stores the vector.
2. When someone searches, the web app encodes the phrase and compares it with every
   stored vector.
3. A label is a saved search: a name, a phrase, and a cutoff. Everything that scores at
   least the cutoff has the label.

| File | What it does |
|---|---|
| `yaffo/lib/search/search_model.py` | Both encoders, and `MATCH_THRESHOLD` |
| `yaffo/lib/search/tokenizer.py` | `clean_phrase` and the phrase tokenizer |
| `yaffo/lib/search/media_search.py` | `MediaSearch`, the web app's search |
| `yaffo/lib/search/labels.py` | Matching labels, and `LABEL_THRESHOLD` |
| `yaffo/tasks/implementations/prepare_search.py` | Encodes media and labels them |
| `yaffo/lib/db/repositories/media_embedding_repository.py` | Stored vectors |
| `yaffo/web/routes/home.py`, `yaffo/web/helpers/filter_chips.py` | The search and its filters on the home page |
| `yaffo/web/routes/labels.py`, `yaffo/web/static/labels/edit.js` | The label page |

## Preparing media

`prepare_search` runs hourly and after indexing. Every run covers whatever is missing,
newest photos first and videos last, and commits in batches, so an interrupted run
continues where it stopped.

- `media_embeddings` has one float16 vector per photo, or one per sampled frame of a
  video. The best frame counts.
- A row with a NULL vector means the file couldn't be read. It isn't tried again.
- Files that aren't there, on an unplugged drive for example, are left for a later run.
- Photos are turned upright first and squeezed into a square, not cropped, as the model
  was trained.

Vectors only work with the model that made them. Changing the model means encoding every
library again.

## Searching

`MediaSearch` belongs to the web process. It loads the phrase encoder and all vectors on
the first search, which takes a few seconds, and frees them (over 1 GB) after 10 minutes
without one. While a library is being prepared, it reads only the new rows.

Only scores of `MATCH_THRESHOLD` or more are shown. The cutoff applies to the score, not
to the rank within the filtered photos, so filtering to a year without beach photos finds
nothing instead of the least bad ones.

A search and the filters apply together. When a search says the same as a label that is
also in the filter, the home page redirects to the label alone.

## Labels

`classification_labels` holds the name, phrase, threshold, and the phrase's vector.
`media_labels` holds which media have the label, and their scores.

- **Saved on the label page:** matched with the whole library in the request. The page
  starts at `MATCH_THRESHOLD`, so a label begins with the photos the search found.
- **Added by an automation or Ask Yaffo:** stored with a NULL vector and the stricter
  `LABEL_THRESHOLD`, because nobody looks at the matches. A `prepare_search` run then
  matches it.
- **New media:** labeled in the same transaction as their vectors are saved.

Changes emit `media_labeled`. Migration 024 converted the labels of the earlier
classifier. Until the whole library has been prepared once, relabeling media up to
`labels_converted_through_id` emits nothing.

## Tests

- `tests/yaffo/search/` covers the model wrapper, search, and matching.
- `tests/yaffo/background_tasks/test_prepare_search.py` covers preparing and videos.
- `tests/yaffo/routes/test_home_search.py` and `test_labels.py` cover the pages. They use
  `FakeSearchModel`; no unit test loads the real model.
- `yaffo_ui_tests/generated_tests/photo_search/` and `labels/` run against the real model.
