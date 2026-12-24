import base64
import json

import httpx
import pytest

from app.platforms import buffer as buf
from app.platforms.base import PostPayload


def test_draft_input_waits_for_approval():
    data = buf.build_post_input("hello", "chan1")
    assert data == {
        "text": "hello",
        "channelId": "chan1",
        "schedulingType": "automatic",
        "mode": "addToQueue",
        "saveToDraft": True,
    }


def test_queue_input_with_due_date_is_custom_scheduled():
    data = buf.build_post_input("hi", "c", mode="queue", due_at="2026-12-28T12:15:00+01:00")
    assert data["mode"] == "customScheduled"
    assert data["dueAt"] == "2026-12-28T12:15:00+01:00"
    assert "saveToDraft" not in data


def test_upload_metadata_is_base64_pairs():
    header = buf.upload_metadata("clip.mp4", "org9")
    pairs = dict(item.split(" ") for item in header.split(","))
    assert base64.b64decode(pairs["filename"]).decode() == "clip.mp4"
    assert base64.b64decode(pairs["organizationId"]).decode() == "org9"


def test_asset_entry_by_type():
    assert buf.asset_entry({"id": "v1", "type": "video"}) == {"video": {"id": "v1"}}
    assert buf.asset_entry({"id": "i1", "type": "image"})["image"]["id"] == "i1"


@pytest.mark.asyncio
async def test_authenticate_needs_key_and_channel():
    driver = buf.BufferPlatform()
    assert await driver.authenticate({"api_key": "k"}) is False
    assert await driver.authenticate({"api_key": "k", "channel_id": "c"}) is True


@pytest.mark.asyncio
async def test_post_uploads_video_then_creates_draft(tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"fake-video")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "uploads.buffer.com":
            return httpx.Response(201, json={"id": "asset1", "type": "video", "status": "ready"})
        body = json.loads(request.content)
        assert body["variables"]["input"]["saveToDraft"] is True
        assert body["variables"]["input"]["assets"] == [{"video": {"id": "asset1"}}]
        return httpx.Response(200, json={"data": {"createPost": {"post": {"id": "p42", "status": "draft"}}}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        buf.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    driver = buf.BufferPlatform()
    await driver.authenticate({"api_key": "k", "channel_id": "c"})
    driver._auth["organization_id"] = "org"
    post_id = await driver.post(PostPayload(content="Week 3 of my agent studio", media_paths=[clip]))
    assert post_id == "p42"
    assert seen[0].headers["Upload-Length"] == str(len(b"fake-video"))
    assert seen[1].headers["Authorization"] == "Bearer k"


@pytest.mark.asyncio
async def test_post_raises_buffer_message(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"data": {"createPost": {"message": "Channel is locked"}}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        buf.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    driver = buf.BufferPlatform()
    await driver.authenticate({"api_key": "k", "channel_id": "c"})
    with pytest.raises(buf.BufferError, match="locked"):
        await driver.post(PostPayload(content="x"))


def test_service_metadata_for_instagram_and_facebook():
    assert buf.service_metadata("instagram", True) == {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    assert buf.service_metadata("instagram", False)["instagram"]["type"] == "post"
    assert buf.service_metadata("facebook", False) == {"facebook": {"type": "post"}}
    assert buf.service_metadata("linkedin", True) is None
