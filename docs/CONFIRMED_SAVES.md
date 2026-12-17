# Confirmed draft saves

Use this API after the user checks the draft and confirms the items.
Send the same credentials, collection and request guard as for the draft.
Each draft has one confirmed operation. The item order identifies its rows.
The browser uses the save journal for drafts with recovery version 1.
For an earlier submission, the browser keeps the original row checkpoints.

## Confirm

Send a POST to `/api/drafts/{draft_id}/save`. Supply a new operation UUID,
the current draft revision and the confirmed item array. Put the parent and
location on each item. Use at most 50 items and 2 MiB of confirmed data.
Keep the same operation ID, revision and items for every retry.

```json
{
  "operation_id": "c0ad0428-ae79-41e6-9173-48417fd077f1",
  "revision": 3,
  "items": [
    {
      "name": "Bearing",
      "parent_id": "3da56346-f3a6-42f3-aa44-afa86c294605",
      "quantity": 1,
      "manufacturer": "Example"
    }
  ]
}
```

A 202 response means a writer has the lock before the initial commit.
Wait for the specified interval. Read the status with GET on the same path.
A 404 can mean the first writer has not yet committed the confirmation.
Retry the same request. A 409 requires a check of the draft or operation.
A 200 response contains the confirmed data and row states. Check `complete`
before you report success. It covers the card fields and all selected photos.

| Row status | Next step |
| --- | --- |
| `pending` | Repeat the same confirmation to start the row. |
| `uncertain` | The create request can still be active. Wait for the writer to finish. Check Homebox before a decision. |
| `incomplete` | Use the known entity ID. Repeat the same confirmation to check and finish the update. |
| `saved` | Keep this entity ID. A retry skips this row. |

Do not send a failed row to the earlier batch create route.
A failed update never deletes an entity. A retry reads the current entity,
keeps unrelated fields, and skips an update that already took effect.
If a catalog edit conflicts with the confirmed data, check the entity first.

## Check an uncertain create

Use GET on `/api/drafts/{draft_id}/save/{index}/candidates` with a zero-based index.
The service checks up to ten search results. The list can be incomplete.
Check the parent, quantity, description, tags and creation time with the user.
An empty list does not prove that the create failed.

Send a POST to `/api/drafts/{draft_id}/save/{index}/resolve`.
Include the operation ID, revision, current row attempt UUID and one action.

- `defer` keeps the row for a later check.
- `link` requires the selected `entity_id` and its current `fingerprint`.
  The server reads the entity again and rejects a stale choice.
- `create_new` requires an explicit user decision. It can cause a duplicate.
  A new request gets a new attempt UUID before the Homebox call.

## Recover photos

Optionally add `photos` to the confirmation. Supply one list per item in item order.
Use an empty list for an item without photos. The first photo is the primary photo.
Use each source file once per item. Two photo IDs with identical bytes cannot belong to the same item.
One photo can belong to different items. The browser sends the original file even after a thumbnail edit.
HEIC and HEIF files keep their original bytes. The vision service uses a JPEG copy.
A client can request an edited copy with the draft derivative SHA-256 in `derived`.
Earlier receipts keep their recorded upload settings. The capture limit applies to each list.
A batch accepts up to 200 selections.

```json
{
  "photos": [
    [{"photo_id": "d658d9d4-b152-4c85-8904-044998033ed9"}],
    []
  ]
}
```

Repeat the same confirmation after an interruption. Check the known entity ID.
Each row with photos has a `photos` list and a `primary` status.
A verified photo has an attachment ID and the checksum of the uploaded bytes.
The server checks newly added attachments by size and SHA-256.
It checks at most ten new photos per attempt and stops at 256 existing photos.
It selects the primary photo only after all uploads pass verification.

| Photo status | Next step |
| --- | --- |
| `pending` | Continue the same confirmation. |
| `rejected` | The upload returned HTTP 500. Check for an existing upload before another POST. |
| `uncertain` | Repeat the confirmation to check for a matching attachment. This does not upload the photo again. |
| `retry_requested` | The user requested a retry. Check again for a late attachment before the next POST. |
| `verified` | Keep the attachment. Never repeat the upload. |

The server links a single exact match. For multiple matches, ask the user to select one.
Send a POST to `/api/drafts/{draft_id}/save/{index}/photos/{photo_id}/resolve`.
Supply the operation ID, revision and the current photo attempt UUID.
Use `action` of `link` and an `attachment_id` from `candidates`.
The service checks the selected bytes again. If no match exists, check Homebox with the user.
Use `retry` without an attachment ID only after the user accepts the risk of a duplicate.
Then repeat the same confirmation. A decision alone never uploads a file.

## Recovery

The operations table in the draft database stores the confirmed data and row states.
A process lock protects each write sequence. A process exit releases the lock.
The service records an uncertain state before it sends a create request.
Keep the database and photos together. Stop writers before a backup or rollback.
Resolve incomplete operations before you start an older build that cannot read these states.
