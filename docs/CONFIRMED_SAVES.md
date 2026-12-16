# Confirmed draft saves

Use this API after the user checks the draft and confirms the items.
Send the same credentials, collection and request guard as for the draft.
Each draft has one confirmed operation. The item order identifies its rows.
The existing browser uses the earlier item route until the recovery UI is ready.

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
before you report success. It covers the card fields only.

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

## Recovery

The operations table in the draft database stores the confirmed data and row states.
A process lock protects each write sequence. A process exit releases the lock.
The service records an uncertain state before it sends a create request.
Keep the database and photos together. Stop writers before a backup or rollback.
Resolve incomplete operations before you start an older build that cannot read these states.
