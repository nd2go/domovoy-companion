"""Check progress with stale trees and mixed session states."""

from uuid import uuid4

import pytest

from server.api.inventory_progress import empty, visible_rows
from server.services import draft_store, progress_store


def test_manual_coverage_and_partial_tree():
    room, box, archived = (str(uuid4()) for _ in range(3))
    children = [dict(id=box, name="Spares", type="item", children=[])]
    tree = [
        dict(id=room, name="Office", type="location", children=children),
        dict(id=archived, name="Old", type="location", children=[]),
    ]
    active = {room: empty(), box: empty()}
    event = dict(started_at="1", finished_at="3", last_at="3", blockers=[], reopened=False)
    events = {room: event, box: event, archived: {**event, "last_at": "8"}}

    def view(complete=True):
        return visible_rows(tree, active, events, complete)

    assert [row["state"] for row in view()["rows"]] == ["complete", "complete"]
    events[box] = {**event, "finished_at": None, "last_at": "4", "reopened": True}
    assert [row["state"] for row in view()["rows"]] == ["recount_required"] * 2
    assert view()["last_id"] == box
    events[box]["blockers"] = [{"status": "unknown"}]
    assert [row["state"] for row in view()["rows"]] == ["needs_review"] * 2
    events[box] = {**event, "confirmed_ids": [str(uuid4())]}
    assert view()["rows"][1]["state"] == "recount_required"
    events[box] = event
    assert all(row["records"] is None and row["state"] == "needs_review" for row in view(False)["rows"])
    active[str(uuid4())] = empty()
    assert not view()["complete"]
    with pytest.raises(ValueError):
        visible_rows(tree + tree, active, events, True)


def test_empty_capture_and_unfinished_draft(monkeypatch, tmp_path):
    for name, path in (("ROOT", "drafts"), ("DB", "drafts/data.db"), ("PHOTOS", "originals"), ("DERIVED", "derived")):
        monkeypatch.setattr(draft_store, name, tmp_path / path)
    key, room = str(uuid4()), str(uuid4())
    draft_store.create(key, "scope", "owner", "dev", "instance", "group")
    shell = {"locationId": room, "submission": {"itemStatuses": {}, "createdItemIds": {}, "lastErrors": {}}}
    draft_store.update(key, "scope", 0, shell)
    assert progress_store.snapshots("scope") == {}
    draft_store.update(key, "scope", 1, {**shell, "activeReviewDraft": {"name": "Fan"}})
    pending = progress_store.snapshots("scope")[room]
    assert progress_store.state(pending) == "needs_review"
    assert pending["blockers"] == [{"draft_id": key, "status": "draft"}]
    assert progress_store.state({}) == "not_started"
    assert progress_store.state({**pending, "blockers": []}) == "in_progress"


@pytest.mark.asyncio
async def test_location_pagination(monkeypatch, tmp_path):
    import httpx
    from test_auth_http_contracts import _contract_client, _settings
    from test_inventory_search import HEADERS, Catalog

    from homebox_companion.core import persistent_settings

    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(draft_store, "DB", tmp_path / "drafts.sqlite3")
    catalog = Catalog()
    rooms = [dict(id=str(uuid4()), name=str(i), type="location", children=[]) for i in range(101)]

    def respond(req):
        if req.url.path.endswith("/entities/tree"):
            return httpx.Response(200, json=rooms)
        if req.url.params.get("isLocation") == "true":
            page = int(req.url.params["page"])
            data = rooms[:100] if page == 1 else rooms[100:]
            if page == 2 and catalog.fault:
                data = [] if catalog.fault == "missing" else rooms[:1]
            return httpx.Response(200, json={"items": data, "total": 101, "page": page, "pageSize": 100})
        return catalog(req)

    async with _contract_client(_settings(_env_file=None), respond) as client:
        url = "/api/inventory/progress"
        result = await client.get(url, headers=HEADERS)
        assert result.status_code == 200 and len(result.json()["rows"]) == 101
        for failure in ("missing", "duplicate"):
            catalog.fault = failure
            assert (await client.get(url, headers=HEADERS)).status_code == 503
        assert (await client.post(url, headers=HEADERS)).status_code == 405
