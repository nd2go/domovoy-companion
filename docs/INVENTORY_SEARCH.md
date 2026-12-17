# Active inventory

Use `GET /api/inventory/search` with the normal Companion session and selected collection. The server verifies the Homebox user and group. The route only reads Homebox. It does not call a model or maintain a second catalog.

## Filters

Combine all conditions with AND. Repeat `tag`, `field` or `unknown` for several conditions. The limit is 16 entries per list.

| Parameter | Meaning |
| --- | --- |
| `q` | Words, item names in either language, measurements and location labels. Limit 200 characters. |
| `location_id` | Ancestor UUID in the Homebox containment path. This can be a box. A different physical location override is separate. |
| `tag` | Required tag UUID. |
| `field` | Exact `key=value`. Use a canonical text key or `manufacturer`, `model_number`, `serial_number`. Preserve case and leading zeros. |
| `unknown` | Require an empty or missing value for this key. |
| `reviewed` | Select records with or without a time zone in a valid `reviewed_at` timestamp. A later direct edit in Homebox can leave the old timestamp in place. |
| `offset`, `limit` | Select the returned records. The default limit is 20 and the maximum is 50. |
| `pageSize` | Set the size of upstream pages from 1 to 100. This does not limit the totals. |

For red clothing use `?field=inventory_category%3Dclothing&field=color%3Dred`. For an unknown size add `&unknown=size`.

## Typed properties

Use the shared `Search` and `SearchResult` types in `homebox_companion.core.inventory_search`. The `filters` parameter contains a JSON array with up to 16 `PropertyFilter` objects. URL-encode the array. The decoded parameter has a limit of 4,096 characters. The collection schema supplies the types and canonical units.

Each key can occur once. Combine values of one field with OR. For a list of choices, one common choice is sufficient. Combine different fields with AND. Use strings for decimal inputs. Empty values never match numeric zero. Ranges include their limits. The same unit conversion rules apply to entry and search.

For 5 mm or 6 mm HSS drill bits, combine `location_id` and `field=inventory_category%3Ddrill` with these filters.

```json
[{"key":"diameter_mm","values":["5","6"],"unit":"mm"},{"key":"material","values":["HSS"]}]
```

For a 5 to 6 mm range, use `[{"key":"diameter_mm","minimum":"0.5","maximum":"0.6","unit":"cm"}]`. A range can also have only one bound. For M5×20 use `[{"key":"thread","values":["M5"]},{"key":"length_mm","values":["20"],"unit":"mm"}]`. This route receives structured arguments. Natural language interpretation is separate.

## Results

The server reads all active pages. It reads details before applying the field filters. Homebox 0.27.1 omits archived items by default. The integration test checks the archive with `includeArchived=true` through an independent client. This route has no other status filter.

Each record has photo attachment IDs, the Homebox primary photo ID if present, an ID, a path through the item, a link relative to the Homebox web root, quantity, properties, source and review information. `matched_records` includes unreviewed records. `total_quantity` counts only reviewed pieces. Read `by_unit` for pairs, sets, packages and other units. `known_contents` sums only explicit contents. Check `unreviewed_records` and `unknown_count_records` before using a zero count. Missing values remain unknown.

If a page, item or path fails, `complete` is false and the final counts are null. `observed_records` only describes matches seen before the failure. A complete scan of stored records does not establish that the owner has catalogued the whole home. The reads do not share a database snapshot. Repeat the query after concurrent changes.

The server allows two active searches per process, four concurrent item reads per search, 45 seconds and 10,000 rows per search. It stops with a partial result if a record exceeds 32 KiB. Reads use the existing bounded Homebox transport. Authentication errors stop the request.

Run `pytest -q tests/test_inventory_search.py` and `pytest -q -m live tests/test_inventory_search_live.py`. The second command uses an isolated Homebox instance.

## Inventory progress

Open **Inventory progress** on the location page before you select a location. Use **Return to** to select the room of the latest visible session. The last box name appears separately. The selection does not change the parent of an existing draft.

`GET /api/inventory/progress` reads the Homebox tree, active locations and active records. It joins them to local draft, area and packing sessions for the current collection. It does not keep a copy of the inventory. Each row includes children at all levels. Do not add a room to its boxes. The record count includes containers. Only reviewed quantities with a known unit contribute to the unit totals.

| State | Meaning |
| --- | --- |
| `not_started` | No recorded session |
| `in_progress` | An open session |
| `needs_review` | A pending draft, unresolved operation or incomplete check |
| `complete` | A manual finish for this session |
| `recount_required` | A reopened session, later child activity or missing confirmed record |

The search path shows the local state of each ancestor. The progress tree also checks the children and confirmed IDs. If a read fails, refresh the tree before using the counts. A manual finish cannot establish the absence of an item.

## Local client and browser

Open **Search inventory** before you select a location. Select a room or a box to include its descendants. Select a category to include its subcategories. Open **Properties, tags and review** to add a condition. Choose **Exact value** for a serial number. Choose **Range** for minimum or maximum measurements. For a set, separate the values with `|`. Use the separate **Unknown** condition for a missing value.

Use an existing authenticated Companion session in an `httpx.AsyncClient` with the server origin as the base URL. Set the normal Companion request header and use the selected collection. The Python client and browser use the same GET routes under `/api/inventory/`.

| Operation | Input | Result |
| --- | --- | --- |
| `search_items` (also `search`) | Search filters | Matching records and totals |
| `get_item` | `item_id` | Search result for one active Homebox ID |
| `list_container` | `location_id` and filters | Matching contents at all levels |
| `count_items` | Search filters | Totals without the cards |
| `list_locations` | None | Active tree and progress |
| `get_inventory_status` (also `progress`) | None | Same tree, including manual checks |

```python
from homebox_companion.core.inventory_client import InventoryClient
from homebox_companion.core.inventory_search import Search

inventory = InventoryClient(session)
query = Search(
    field=["connector_a=USB-C", "connector_b=USB-C"],
    filters='[{"key":"power_w","minimum":"65","unit":"w"}]',
)
result = await inventory.search_items(query)
```

Use `category=fastener` for a branch and `field=inventory_category%3Dfastener` for an exact match. The client returns the selected collection ID. Check `complete` before using totals. The `coverage` field indicates the local session for the selected location. Without a location it is unknown. A stored count cannot establish physical absence, so `absence_confirmed` is always false. Check the inventory status for unfinished areas. Compatibility rules are separate.

## Russian and English

Search all the words together. The server checks both stored names and descriptions, properties, category keys and the original path. It normalizes case and the Russian letters е and ё. The small dictionary in `inventory_words.py` covers common forms such as кроссовки, кроссовок, sneakers and trainers. A single unlisted word of at least three letters can also match part of a word. Use `field=serial_number%3D00B-8172` for an exact serial.

Use `6 mm drill bit` or `сверло 6 мм` for a stored diameter. Bare mm and cm values refer to diameter. For a different dimension, use the property filter. The shorthand `M5×20` requires thread M5 and length 20 mm. These comparisons use the same schema and conversions as the property filters. Unknown measurements do not match numbers from a title.

The browser can show the original text, its confirmed translation or both. A missing translation falls back to the available text. Changing the display does not change the query. Record IDs, paths, units, sources and attachment IDs belong to one item. The server checks each active ID once in the verified collection. A repeated page makes the result incomplete. A duplicate name does not remove a record. The dictionary is finite. The search does not call a model or interpret general questions.

## Check a declared drill interface

Use `GET /api/inventory/find_compatible?kind=drill&item_id=<drill UUID>` or `await inventory.find_compatible(MatchQuery(item_id=drill_id))` with `MatchQuery` from `homebox_companion.core.inventory_compatibility`. Use `candidate_id` for one accessory or use `offset` and `limit` to page through the results. The server verifies the collection. A failed page suppresses all comparisons. No write operation or external tool is available through this route.

Both cards must have a review time. Select the drill category. On the drill, specify the single shank type that the chuck accepts in `chuck_type` and fill in `chuck_min_mm` and `chuck_max_mm`. On the accessory, specify `shank_type` and `shank_diameter_mm`. The available type keys are `round`, `hex`, `sds_plus` and `sds_max`. The comparison ignores case and accepts a hyphen in place of the underscore. The default schema includes the new field. Existing collection schemas stay unchanged. Add the field to a custom schema before relying on the comparison.

- A candidate has the same declared type and a positive shank diameter within the inclusive range. The cutting diameter is irrelevant.
- A mismatch has complete evidence but a different type or an out-of-range diameter.
- An unknown result lists the evidence to check. A name, photo or invalid range cannot establish a match.

The result includes the two records, original values, sources, locations, links and remaining checks. The record count includes all three outcomes. Check the material, operating mode and equipment condition separately. No adapter or alternative interface is assumed.

## Check other declared requirements

Select the reference item and use the same `find_compatible` operation. Set `kind` to a value in the table. On the accessory, set `accessory_role` to the same value. The role filter applies before pagination. You can also specify a candidate ID. An explicit candidate without the requested role returns unknown. The reference gives the requested properties. The accessory gives the offered properties.

| Kind | Comparison of recorded data |
| --- | --- |
| `battery` | Same battery platform and voltage in V |
| `supply` | Same voltage, connection type and standard. Offered power in W must meet or exceed the requirement. |
| `cable` | Same connector A, connector B and protocol in `standard`. Order matters. |
| `socket` | Same drive and socket sizes in mm. Use the existing unit conversion at entry for inch measurements. |

Use the same names for the platform, interfaces and standards on both sides. Text comparisons ignore case and leading or trailing spaces. Missing review, invalid units or missing specifications give an unknown result. A comparison only checks the fields in the table. It cannot certify electrical or mechanical compatibility. The response lists the remaining checks. The new fields are in the default schema. No existing schema or record is rewritten.
