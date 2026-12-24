"""Buffer driver: posts through Buffer's official API instead of a browser.

Buffer (https://buffer.com) publishes to LinkedIn, X, Bluesky, Threads,
Instagram and more through each network's official connection, so nothing here
drives a logged-in browser and nothing breaks when a site changes its page.

auth_data carries:
    {"api_key": "...",           # personal key from publish.buffer.com/settings/api
     "channel_id": "...",        # the Buffer channel to post to (e.g. your LinkedIn)
     "organization_id": "...",   # needed to upload media
     "mode": "draft"}            # "draft" (default): wait for your approval in Buffer
                                  # "queue": Buffer publishes at the planned time

platform_options may carry {"due_at": "<ISO 8601 with offset>"} to plan the post
for a precise time; without it the post goes to the channel's next queue slot.
"""
from __future__ import annotations

import base64
from pathlib import Path

import httpx

from app.platforms.base import BasePlatform, PostPayload

API_URL = "https://api.buffer.com"
UPLOAD_URL = "https://uploads.buffer.com/uploads"
VIDEO_EXTENSIONS = (".mp4", ".mov", ".webm")

_CREATE_POST = """
mutation CreatePost($input: CreatePostInput!) {
  createPost(input: $input) {
    ... on PostActionSuccess { post { id status } }
    ... on MutationError { message }
  }
}
"""

_CHANNELS = """
query Channels($org: OrganizationId!) {
  channels(input: { organizationId: $org }) { id name service isDisconnected }
}
"""

# Networks that take the short text; the others take the long one.
SHORT_TEXT_SERVICES = {"twitter", "bluesky", "threads", "mastodon"}
# Networks that refuse a post without an image or video.
MEDIA_REQUIRED = {"instagram", "tiktok", "pinterest", "youtube"}


def service_metadata(service: str, has_video: bool) -> dict | None:
    """Per-network settings Buffer requires (Instagram and Facebook need a post type)."""
    if service == "instagram":
        return {"instagram": {"type": "reel" if has_video else "post", "shouldShareToFeed": True}}
    if service == "facebook":
        return {"facebook": {"type": "post"}}
    return None


class BufferError(RuntimeError):
    """Buffer refused a request; the message is Buffer's own."""


def build_post_input(
    text: str,
    channel_id: str,
    mode: str = "draft",
    due_at: str | None = None,
    assets: list[dict] | None = None,
    metadata: dict | None = None,
) -> dict:
    """Build the createPost input. Pure: no network, easy to test.

    "draft" saves a draft that waits for approval in Buffer; anything else
    schedules the post, which Buffer then publishes on its own.
    """
    data: dict = {
        "text": text,
        "channelId": channel_id,
        "schedulingType": "automatic",
        "mode": "customScheduled" if due_at else "addToQueue",
    }
    if due_at:
        data["dueAt"] = due_at
    if mode == "draft":
        data["saveToDraft"] = True
    if assets:
        data["assets"] = assets
    if metadata:
        data["metadata"] = metadata
    return data


def upload_metadata(filename: str, organization_id: str) -> str:
    """Encode the tus Upload-Metadata header Buffer's upload service expects."""
    pairs = {"filename": filename, "organizationId": organization_id}
    return ",".join(
        f"{key} {base64.b64encode(value.encode()).decode()}" for key, value in pairs.items()
    )


def asset_entry(asset: dict) -> dict:
    """Turn an upload response into the createPost assets entry."""
    kind = asset.get("type", "image")
    if kind == "video":
        return {"video": {"id": asset["id"]}}
    return {"image": {"id": asset["id"], "metadata": {"altText": ""}}}


async def list_channels(client: httpx.AsyncClient, api_key: str, organization_id: str) -> list[dict]:
    """The organization's connected channels: [{id, name, service}]."""
    res = await client.post(
        API_URL,
        json={"query": _CHANNELS, "variables": {"org": organization_id}},
        headers={"Authorization": f"Bearer {api_key}"},
    )
    res.raise_for_status()
    body = res.json()
    if body.get("errors"):
        raise BufferError(body["errors"][0].get("message", "Buffer API error"))
    return [c for c in body["data"]["channels"] if not c.get("isDisconnected")]


class BufferPlatform(BasePlatform):
    name = "buffer"
    # LinkedIn allows 3000 characters; Buffer checks each network's own limit.
    char_limit = 3000
    supports_images = True
    supports_video = True

    def __init__(self) -> None:
        self._auth: dict = {}

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._auth['api_key']}"}

    async def _graphql(self, client: httpx.AsyncClient, query: str, variables: dict) -> dict:
        res = await client.post(
            API_URL,
            json={"query": query, "variables": variables},
            headers=self._headers(),
        )
        res.raise_for_status()
        body = res.json()
        if body.get("errors"):
            raise BufferError(body["errors"][0].get("message", "Buffer API error"))
        return body["data"]

    async def authenticate(self, auth_data: dict) -> bool:
        if not auth_data.get("api_key") or not auth_data.get("channel_id"):
            return False
        self._auth = auth_data
        if not auth_data.get("organization_id"):
            return True  # text posts only; the key is checked on the first post
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                data = await self._graphql(client, _CHANNELS, {"org": auth_data["organization_id"]})
            return any(c["id"] == auth_data["channel_id"] for c in data.get("channels", []))
        except Exception:
            return False

    async def _upload(self, client: httpx.AsyncClient, path: Path) -> dict:
        if not self._auth.get("organization_id"):
            raise BufferError("organization_id is required to attach media")
        content = path.read_bytes()
        res = await client.post(
            UPLOAD_URL,
            content=content,
            headers={
                **self._headers(),
                "Tus-Resumable": "1.0.0",
                "Content-Type": "application/offset+octet-stream",
                "Upload-Length": str(len(content)),
                "Upload-Metadata": upload_metadata(path.name, self._auth["organization_id"]),
            },
        )
        if res.status_code >= 400:
            raise BufferError(f"upload refused ({res.status_code}): {res.text[:200]}")
        return res.json()

    async def post(self, payload: PostPayload) -> str:
        media = list(payload.media_paths)
        video = next((p for p in media if str(p).lower().endswith(VIDEO_EXTENSIONS)), None)
        # One video, or up to 4 images, like most networks allow.
        chosen = [video] if video else media[:4]
        async with httpx.AsyncClient(timeout=120) as client:
            assets = [asset_entry(await self._upload(client, Path(p))) for p in chosen]
            data = await self._graphql(client, _CREATE_POST, {
                "input": build_post_input(
                    self.adapt_caption(payload.content),
                    self._auth["channel_id"],
                    mode=self._auth.get("mode", "draft"),
                    due_at=payload.platform_options.get("due_at"),
                    assets=assets or None,
                ),
            })
        result = data["createPost"]
        if "message" in result and "post" not in result:
            raise BufferError(result["message"])
        return result["post"]["id"]


__all__ = ["BufferPlatform", "BufferError", "build_post_input", "upload_metadata", "asset_entry",
           "list_channels", "service_metadata", "SHORT_TEXT_SERVICES", "MEDIA_REQUIRED"]
