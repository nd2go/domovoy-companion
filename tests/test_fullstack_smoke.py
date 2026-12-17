"""Optional browser -> Companion -> Homebox smoke; see tests/README.md."""

from __future__ import annotations

import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from conftest import HomeboxTestAccount, _find_free_port
from PIL import Image

from homebox_companion.core.counts import page_counts

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def chat_provider():
    """Replace only the provider's HTTP boundary, leaving LiteLLM and tools real."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            assert self.path == "/v1/chat/completions"
            assert body["stream"] is True
            assert any(tool["function"]["name"] == "list_locations" for tool in body["tools"])
            results = [message for message in body["messages"] if message["role"] == "tool"]
            if results:
                result = json.loads(results[-1]["content"])
                assert result["success"] is True
                assert any(location["name"] == "Smoke storage" for location in result["data"])
                delta = {"content": "Your inventory includes Smoke storage."}
                finish_reason = "stop"
            else:
                delta = {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_smoke_locations",
                            "type": "function",
                            "function": {"name": "list_locations", "arguments": "{}"},
                        }
                    ]
                }
                finish_reason = "tool_calls"
            chunks = [
                {
                    "id": "chatcmpl-smoke",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "gpt-5.6-luna",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                },
                {
                    "id": "chatcmpl-smoke",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "gpt-5.6-luna",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
                },
            ]
            content = ("".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_reviewed_photo_reaches_homebox(
    homebox_test_account: HomeboxTestAccount, homebox_key_factory, chat_provider, tmp_path
):
    """Drive the real UI, then verify persisted data with an independent control credential."""
    node = shutil.which("node")
    cli = ROOT / "frontend/node_modules/@playwright/test/cli.js"
    build = ROOT / "frontend/build"
    assert node and cli.is_file(), "Install frontend dependencies and Node; see tests/README.md"
    assert (build / "index.html").is_file(), "Build the frontend before running the smoke test"
    account = homebox_test_account
    key = homebox_key_factory()
    port = _find_free_port()
    url = f"http://127.0.0.1:{port}"
    # Keep personal configuration and provider credentials out of the child process.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HBC_", "OPENAI_", "ANTHROPIC_"))}
    env.update(
        HBC_HOMEBOX_URL=account.server.base_url,
        HBC_HOMEBOX_API_KEY=key.token,
        HBC_LLM_API_KEY="smoke-only-no-provider-call",
        HBC_LLM_MODEL="gpt-5.6-luna",
        HBC_LLM_API_BASE=chat_provider[0],
        HBC_DISABLE_UPDATE_CHECK="true",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "src")]),
    )
    headers = {"Authorization": f"Bearer {account.control_token}"}
    with httpx.Client(base_url=account.api_url + "/", headers=headers, trust_env=False, timeout=15) as control:
        types = control.get("entity-types")
        types.raise_for_status()
        location_type = next(row["id"] for row in types.json() if row["isLocation"])
        location = control.post("entities", json={"name": "Smoke storage", "entityTypeId": location_type})
        location.raise_for_status()
        location_id = location.json()["id"]
        boxes = []
        for number in [2, 3]:
            box = control.post("entities", json={"name": f"Box {number}", "parentId": location_id, "quantity": 1})
            box.raise_for_status()
            boxes.append(box.json()["id"])
        tag = control.post("tags", json={"name": "Smoke verified", "description": "", "color": "#336699"})
        tag.raise_for_status()
        tag_id = tag.json()["id"]
        log_path = ROOT / "frontend/test-results/fullstack-server.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("w", encoding="utf-8") as log:

            def launch():
                return subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), str(port), str(build)],
                    cwd=tmp_path,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )

            def ready():
                deadline = time.monotonic() + 40
                with httpx.Client(trust_env=False, timeout=2) as probe:
                    while time.monotonic() < deadline:
                        assert process.poll() is None, f"Companion exited; see {log_path}"
                        try:
                            if probe.get(f"{url}/api/version").status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        time.sleep(0.2)
                    else:
                        pytest.fail(f"Companion did not become ready; see {log_path}")

            process = launch()
            try:
                ready()
                browser_env = {**os.environ, "HBC_SMOKE_URL": url, "HBC_TEST_OTHER_BOX": boxes[1]}
                with httpx.Client(
                    base_url=url, headers={"X-Companion-Request": "1"}, trust_env=False, timeout=15
                ) as companion:
                    preferences = companion.put("/api/settings/field-preferences", json={"default_tag_id": tag_id})
                    preferences.raise_for_status()
                    fields = companion.put(
                        "/api/settings/custom-fields",
                        json=[{"name": "Smoke Material", "ai_instruction": "Identify material"}],
                    )
                    fields.raise_for_status()
                    draft = str(uuid4())
                    companion.post("/api/drafts", json={"id": draft}).raise_for_status()
                    image = io.BytesIO()
                    Image.new("RGB", (32, 32), (2, 30, 0)).save(image, format="PNG")
                    photo = ("lamp.png", image.getvalue(), "image/png")
                    companion.put(f"/api/drafts/{draft}/photos/{uuid4()}", files={"file": photo}).raise_for_status()

                    def detect(**headers):
                        return companion.post(
                            "/api/tools/vision/detect",
                            headers={
                                "X-Companion-Draft-ID": draft,
                                "X-Companion-Draft-Revision": "0",
                                "X-Request-ID": str(uuid4()),
                                **headers,
                            },
                            data={"extra_instructions": "simulate-lost-ack"},
                            files={"image": photo},
                        )

                    assert detect().status_code == 504
                    unknown = detect()
                    assert unknown.status_code == 409, unknown.text
                    assert unknown.json()["code"] == "VISION_API_UNKNOWN"
                    recovered = detect(**{"X-Companion-Retry-ID": unknown.json()["retry_id"]})
                    assert recovered.status_code == 200, recovered.text
                    assert detect().json() == recovered.json()
                    usage = companion.get("/api/tools/vision/usage", params={"draft_id": draft})
                    assert usage.json()["card"]["calls"] == 2
                    companion.delete(f"/api/drafts/{draft}").raise_for_status()
                result = subprocess.run(
                    [node, str(cli), "test", "--config=tests/fullstack/playwright.config.ts"],
                    cwd=ROOT / "frontend",
                    env=browser_env,
                    timeout=120,
                    check=False,
                )
                assert result.returncode == 0, f"Browser smoke failed; see frontend/test-results and {log_path}"
                assert len(chat_provider[1]) == 2, "Chat must complete the provider/tool/provider round trip"
                listing = control.get("entities", params={"isLocation": "false", "parentIds": boxes[0]})
                listing.raise_for_status()
                reviewed = []
                for box_id, number, count in zip(boxes, [2, 3], [2, 5], strict=True):
                    result_set = control.get("entities", params={"isLocation": "false", "parentIds": box_id})
                    result_set.raise_for_status()
                    matches = [ent for ent in result_set.json()["items"] if ent["name"] == f"Red T-shirt {number}"]
                    assert len(matches) == 1
                    shirt = control.get(f"entities/{matches[0]['id']}").json()
                    assert shirt["quantity"] == count and shirt["parent"]["id"] == box_id
                    values = {field["name"]: field.get("textValue") for field in shirt["fields"]}
                    assert values["Fabric finish"] == "Matte"
                    assert values["quantity_unit"] == "pcs" and values["inventory_category"] == "clothing"
                    assert values["source_note"] == "Manual count from photo" and values["color"] == "red"
                    assert values["domovoy.text.v1"] == "ru"
                    assert shirt["description"] == "Short sleeves"
                    assert values["domovoy.description.ru"] == "Короткие рукава"
                    assert values["domovoy.name.ru"] == f"Красная футболка {number}"
                    assert datetime.fromisoformat(values["reviewed_at"]).tzinfo
                    reviewed.append(shirt)
                assert page_counts(reviewed)["by_unit"] == {"pcs": 7}
                items = [ent for ent in listing.json()["items"] if not ent["name"].startswith("Red T-shirt")]
                assert len(items) == 2, "Expected exactly two items under Box 2"
                by_name = {row["name"]: row["id"] for row in items}
                basic = control.get(f"entities/{by_name['Plain socket']}")
                basic.raise_for_status()
                assert basic.json()["parent"]["id"] == boxes[0] and len(basic.json()["attachments"]) == 1
                response = control.get(f"entities/{by_name['Smoke desk lamp recovered']}")
                response.raise_for_status()
                item = response.json()
                assert all(field["name"] not in {"reviewed_at", "color", "Fabric finish"} for field in item["fields"])
                assert item["name"] == "Smoke desk lamp recovered"
                assert item["quantity"] == 7
                assert item["description"] == "Recovered description — verified"
                assert item["manufacturer"] == "Smoke Manufacturing"
                assert item["modelNumber"] == "Smoke Model"
                assert item["serialNumber"] == "Smoke Serial"
                assert float(item["purchasePrice"]) == 12.34
                assert item["purchaseFrom"] == "Smoke Shop"
                assert item["notes"] == "Recovered notes — 日本語"
                assert item["assetId"] == "032-001"
                assert {row["id"] for row in item["tags"]} == {tag_id}
                assert any(
                    field["name"] == "Smoke Material" and field["textValue"] == "Steel — verified"
                    for field in item["fields"]
                )
                assert item["parent"]["id"] == boxes[0]
                assert len(item["attachments"]) == 1, "The recovered item must include exactly its selected photo"
                attachment = control.get(f"entities/{item['id']}/attachments/{item['attachments'][0]['id']}")
                attachment.raise_for_status()
                assert attachment.content == (ROOT / "tests/assets/multi_item_single_image.jpg").read_bytes()
                assert attachment.headers["content-type"].startswith("image/")
                room = control.get(f"entities/{location_id}").raise_for_status().json()
                assert len(room["attachments"]) == 1
                photo_id = room["attachments"][0]["id"]
                overview = control.get(f"entities/{location_id}/attachments/{photo_id}").raise_for_status()
                assert overview.content == (ROOT / "tests/assets/multi_item_single_image.jpg").read_bytes()
                for box_id in boxes:
                    assert control.get(f"entities/{box_id}").raise_for_status().json()["parent"]["id"] == location_id
                process.terminate()
                process.wait(timeout=10)
                process = launch()
                ready()
                with httpx.Client(
                    base_url=url, headers={"X-Companion-Request": "1"}, trust_env=False, timeout=15
                ) as check:
                    route = f"/api/packing/areas/{location_id}"
                    state = check.get(route).raise_for_status().json()
                    assert len(state["history"]) == 2
                    open_step, finished = state["history"]
                    assert open_step["finished_at"] is None and finished["attachment_id"] == photo_id
                    retry = check.post(f"{route}/{finished['session_id']}/finish").raise_for_status().json()
                    assert retry["finished_at"] == finished["finished_at"]
                    assert check.get(route).json()["history"] == state["history"]
                    same = control.get(f"entities/{location_id}").raise_for_status().json()
                    assert [row["id"] for row in same["attachments"]] == [photo_id]
                    progress = check.get("/api/inventory/progress").raise_for_status().json()
                    assert progress["complete"] and progress["last_id"] == location_id
                    rows = {r["id"]: r for r in progress["rows"]}
                    assert rows[location_id]["by_unit"] == {"pcs": 7}
                    assert rows[location_id]["state"] == "recount_required"
                    assert rows[boxes[0]]["records"] == 3 and rows[boxes[1]]["records"] == 1
                    assert rows[boxes[0]]["state"] == rows[boxes[1]]["state"] == "complete"
                    revision = check.get("/api/packing").raise_for_status().json()["revision"]
                    check.post(
                        "/api/packing",
                        json={
                            "operation_id": str(uuid4()),
                            "box_id": boxes[0],
                            "action": "reopen",
                            "revision": revision,
                        },
                    ).raise_for_status()
                    changed = check.get("/api/inventory/progress").raise_for_status().json()
                    assert changed["last_id"] == boxes[0]
                    assert next(row for row in changed["rows"] if row["id"] == boxes[0])["state"] == "recount_required"
                    found = (
                        check.get("/api/inventory/search", params={"q": "футболка", "location_id": boxes[0]})
                        .raise_for_status()
                        .json()
                    )
                    assert found["items"][0]["path"][-2]["progress"] == "recount_required"
                    assert found["total_quantity"] == 2
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == "__main__":
    from types import SimpleNamespace

    import uvicorn

    from homebox_companion.ai import llm, vision_budget
    from server.app import create_app

    failures = [TimeoutError()]

    async def fixed_completion(_system, user, _images, **kwargs):
        scan = vision_budget.active.get()
        assert scan

        async def send(**params):
            if "simulate-lost-ack" in user and failures:
                raise failures.pop()
            return None

        await scan.dispatch(SimpleNamespace(acompletion=send), {})

        return {
            "items": [
                {
                    "name": "Detected lamp",
                    "quantity": 1,
                    "description": "A desk lamp",
                    "smokeMaterial": "Wood",
                    "inventorySuggestion": {
                        "category_id": "clothing",
                        "source_note": "Visible red fabric",
                        "properties": [
                            {"key": "color", "value": "red", "evidence": "visible"},
                            {"new_label": "Fabric finish", "value": "Matte", "evidence": "visible"},
                        ],
                    },
                }
            ]
        }

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(llm, "_litellm_vision_completion", fixed_completion)
        uvicorn.run(
            create_app(static_directory=sys.argv[2]), host="127.0.0.1", port=int(sys.argv[1]), log_level="warning"
        )
