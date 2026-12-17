# Active inventory

Use `GET /api/inventory/search` with the normal Companion session and selected collection. The server verifies the Homebox user and group. The route only reads Homebox. It does not call a model or maintain a second catalog.

## Filters

Combine all conditions with AND. Repeat `tag`, `field` or `unknown` for several conditions. The limit is 16 entries per list.

| Parameter | Meaning |
| --- | --- |
| `q` | Case-insensitive substring in the stored name, description or field values. Limit 200 characters. |
| `location_id` | Ancestor UUID in the Homebox containment path. This can be a box. A different physical location override is separate. |
| `tag` | Required tag UUID. |
| `field` | Exact `key=value`. Use a canonical text key or `manufacturer`, `model_number`, `serial_number`. Preserve case and leading zeros. |
| `unknown` | Require an empty or missing value for this key. |
| `reviewed` | Select records with or without a time zone in a valid `reviewed_at` timestamp. A later direct edit in Homebox can leave the old timestamp in place. |
| `offset`, `limit` | Select the returned records. The default limit is 20 and the maximum is 50. |
| `pageSize` | Set the size of upstream pages from 1 to 100. This does not limit the totals. |

For red clothing use `?field=inventory_category%3Dclothing&field=color%3Dred`. For an unknown size add `&unknown=size`.

## Results

The server reads all active pages. It reads details before applying the field filters. Homebox 0.27.1 omits archived items by default. The integration test checks the archive with `includeArchived=true` through an independent client. This route has no other status filter.

Each record has an ID, a path through the item, a link relative to the Homebox web root, quantity, properties, source and review information. `matched_records` includes unreviewed records. `total_quantity` counts only reviewed pieces. Read `by_unit` for pairs, sets, packages and other units. `known_contents` sums only explicit contents. Check `unreviewed_records` and `unknown_count_records` before using a zero count. Missing values remain unknown.

If a page, item or path fails, `complete` is false and the final counts are null. `observed_records` only describes matches seen before the failure. A complete scan of stored records does not establish that the owner has catalogued the whole home. The reads do not share a database snapshot. Repeat the query after concurrent changes.

The server allows two active searches per process, four concurrent item reads per search, 45 seconds and 10,000 rows per search. It stops with a partial result if a record exceeds 32 KiB. Reads use the existing bounded Homebox transport. Authentication errors stop the request.

Run `pytest -q tests/test_inventory_search.py` and `pytest -q -m live tests/test_inventory_search_live.py`. The second command uses an isolated Homebox instance.
