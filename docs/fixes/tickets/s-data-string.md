# Edited items store `s_data` as the JSON string `"{}"` (`s-data-string`)

**Decision (2026-12-09, GitHub #76): option 1**, implemented. A missing `s_data` is stored as `{}`; items that
already store the string keep it (no data migration).

**Where:** `editor/forms.py` `clean_s_data`: a missing `s_data` becomes the string `'{}'`, which the JSONField stores as
the JSON *string* `"{}"` instead of the empty object `{}`. Add, copy and split copy only the category attributes, so
new items get `{}`; the string is written by an edit request without the hidden `s_data` field (the edit form itself
always sends it, so this concerns requests made outside the form).

**Export effect:** `s_data` is exported (project ZIP `spec_items.csv`), so the cell differs:

    ...,"""{}""",...   (string, before)        ...,,...   (empty object: an empty cell, like every other item)

**Options (to decide):**
1. Fix for new items only (one line, `return {}`); existing rows keep `"{}"` -> mixed data, exports of old and new
   items differ.
2. Option 1 plus a data migration converting existing `"{}"` rows to `{}` (changes stored data and the export of
   every affected item once).
3. Leave as is.

**Import:** the ZIP importer must accept both forms (see `import-project-s-data-double-encoded`, track K Task 7.4).

**Check in consumer scripts:** code reading `s_data` from `spec_items.csv` must accept `{}` as well as `"{}"`.
