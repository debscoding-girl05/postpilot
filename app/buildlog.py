"""Build-log series: turns a week of GitHub commits into posts, then into Buffer drafts.

Runs on its own every week (see .github/workflows/build-log.yml):

    python -m app.buildlog --repos owner/a,owner/b --posts 2            # send drafts to Buffer
    python -m app.buildlog --repos owner/a --dry-run                     # just print them

- Facts come only from the commits of the given public repositories.
- With an AI key (GROQ_API_KEY, or any provider app/ai.py knows), the AI writes the
  posts under strict rules, and any post quoting a number that is not in the commits
  is dropped. Without a key, a plain template post is written instead.
- Every post gets the studio's demo video (refreshed by the studio repository's
  video editor), uploaded to Buffer from its public URL.
- Posts are saved as Buffer DRAFTS for the owner to approve, never published here.

Buffer settings come from the environment: BUFFER_API_KEY and BUFFER_ORGANIZATION_ID
(missing ones mean a dry run); BUFFER_CHANNEL_IDS optionally limits the channels.
Every connected channel gets a draft: LinkedIn, Facebook and Instagram the long text,
X, Bluesky, Threads and Mastodon the short one.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import httpx

from app import ai
from app.platforms import buffer as buf

PARIS = ZoneInfo("Europe/Paris")
GITHUB_API = "https://api.github.com"
UPLOAD_URL_ENDPOINT = "https://uploads.buffer.com/uploads/url"
MEDIA_BASE = "https://raw.githubusercontent.com/debscoding-girl05/3dfloor_proj-aiagent_manager/main/docs/media/"
MEDIA = [
    ("studio-demo.mp4", "Short tour of Deb's Agent Studio, a 3D office where AI agents work on floors by project"),
    ("studio-overview.png", "Deb's Agent Studio: a 3D building with one floor per project"),
    ("studio-floor1.png", "The Roblox floor of the studio, with agent rooms and a rest area"),
    ("studio-floor5.png", "The Build in public floor, where posts and videos are made"),
    ("studio-floor0.png", "The HQ floor of the studio, where project leads coordinate"),
]
SKIP_MESSAGE = re.compile(r"\[skip ci\]|^Merge |^chore\(deps|^build\(deps|^Bump ", re.IGNORECASE)

SYSTEM = (
    "You write LinkedIn posts for a student developer and apprentice who builds in public. "
    "Write in English, first person, friendly, concrete, a little playful, no hype. "
    "Use ONLY facts found in the commit list you are given; never invent numbers, users, "
    "revenue, results or features. Never add a detail a commit does not state, and never "
    "link two facts (one causing or powering the other) unless a commit says so. Explain "
    "changes in plain words a recruiter understands, not commit jargon (no 'CI', 'frame', "
    "'dry run'). Each post tells one story; skip commits that do not fit it. "
    "Say that AI agents did much of the work when that is "
    "true. When the 3D office appears, credit Hivefloor by Valery Melou (MIT) and the "
    "Quaternius characters (CC0). Each post: 80 to 180 words, a hook first line, short "
    "paragraphs, one question to readers, 3 to 5 hashtags at the end. Also give a short "
    "version under 280 characters. Reply with JSON only: a list of objects with keys "
    '"topic", "linkedin", "short".'
)


@dataclass
class Commit:
    repo: str
    sha: str
    message: str
    date: str

    @property
    def subject(self) -> str:
        return self.message.splitlines()[0].strip()


@dataclass
class Draft:
    topic: str
    linkedin: str
    short: str
    due_at: str = ""
    media: tuple[str, str] | None = None
    buffer_ids: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


# ---------- pure helpers (unit-tested) ----------

def keep_commit(message: str, author_login: str | None = None) -> bool:
    """Skip merges, dependency bumps, bot commits and [skip ci] refreshes."""
    if author_login and author_login.endswith("[bot]"):
        return False
    return not SKIP_MESSAGE.search(message)


def next_slots(now: dt.datetime, count: int, weekdays=(0, 2, 4), hour=12, minute=15) -> list[dt.datetime]:
    """The next `count` posting slots (by default Mon, Wed, Fri at 12:15 Paris) after `now`."""
    now = now.astimezone(PARIS)
    slots: list[dt.datetime] = []
    day = now.date()
    while len(slots) < count:
        day += dt.timedelta(days=1)
        if day.weekday() in weekdays:
            slots.append(dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=PARIS))
    return slots


def grounded(text: str, source: str) -> bool:
    """True when every number in `text` (beyond single digits) also appears in `source`."""
    numbers = set(re.findall(r"\d+(?:[.,]\d+)?", text))
    return all(n in source for n in numbers if len(n) > 1)


def parse_posts(raw: str) -> list[dict]:
    """Read the AI's JSON list, tolerating a code fence around it."""
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end < start:
        return []
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return []
    return [d for d in data if isinstance(d, dict) and d.get("linkedin")]


def template_posts(commits: list[Commit], count: int) -> list[Draft]:
    """Plain posts from the commit subjects, used when no AI key is set."""
    if not commits:
        return []
    by_repo: dict[str, list[Commit]] = {}
    for c in commits:
        by_repo.setdefault(c.repo, []).append(c)
    drafts = []
    for repo, items in list(by_repo.items())[:count]:
        name = repo.split("/")[-1]
        bullets = "\n".join(f"• {c.subject}" for c in items[:5])
        drafts.append(Draft(
            topic=f"This week in {name}",
            linkedin=(
                f"Build log: what changed in {name} this week.\n\n{bullets}\n\n"
                f"Code: https://github.com/{repo}\n\n"
                "What would you build next? #buildinpublic #webdev #ai"
            ),
            short=f"Build log for {name}: {items[0].subject} and more → https://github.com/{repo} #buildinpublic"[:280],
        ))
    return drafts


def commit_digest(commits: list[Commit]) -> str:
    return "\n".join(f"[{c.repo}] {c.date[:10]} {c.subject}" for c in commits)


# ---------- I/O ----------

async def fetch_commits(repos: list[str], since: dt.datetime, token: str | None = None) -> list[Commit]:
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    out: list[Commit] = []
    async with httpx.AsyncClient(timeout=30, headers=headers) as client:
        for repo in repos:
            res = await client.get(
                f"{GITHUB_API}/repos/{repo}/commits",
                params={"since": since.isoformat(), "per_page": 100},
            )
            res.raise_for_status()
            for item in res.json():
                message = item["commit"]["message"]
                login = (item.get("author") or {}).get("login")
                if keep_commit(message, login):
                    out.append(Commit(repo, item["sha"][:7], message, item["commit"]["author"]["date"]))
    return out


async def write_posts(commits: list[Commit], count: int) -> list[Draft]:
    if not commits:
        return []
    if not ai.is_enabled():
        return template_posts(commits, count)
    digest = commit_digest(commits)
    try:
        raw = await ai._chat(SYSTEM, f"Write {count} different posts from these commits:\n{digest}")
    except Exception as exc:  # noqa: BLE001 - never lose the week's posts over the AI
        print(f"AI writer failed ({str(exc)[:160]}); using template posts", file=sys.stderr)
        return template_posts(commits, count)
    drafts = []
    for post in parse_posts(raw)[:count]:
        text = f"{post.get('linkedin', '')} {post.get('short', '')}"
        if not grounded(text, digest):
            continue  # it quoted a number that is not in the commits
        drafts.append(Draft(str(post.get("topic", "Build log"))[:80], post["linkedin"].strip(),
                            str(post.get("short", ""))[:280].strip()))
    return drafts or template_posts(commits, count)


async def upload_from_url(client: httpx.AsyncClient, api_key: str, org: str, url: str) -> dict:
    res = await client.post(
        UPLOAD_URL_ENDPOINT,
        json={"url": url, "metadata": {"filename": url.rsplit("/", 1)[-1], "organizationId": org}},
        headers={"Authorization": f"Bearer {api_key}", "Prefer": "wait=60"},
    )
    if res.status_code >= 400:
        raise buf.BufferError(f"upload refused ({res.status_code}): {res.text[:200]}")
    return res.json()


async def send_to_buffer(drafts: list[Draft], api_key: str, org: str, channel_ids: list[str] | None = None) -> list[dict]:
    """Save each post as a draft on every connected Buffer channel (or only `channel_ids`)."""
    async with httpx.AsyncClient(timeout=120) as client:
        channels = await buf.list_channels(client, api_key, org)
        if channel_ids:
            channels = [c for c in channels if c["id"] in channel_ids]
        driver = buf.BufferPlatform()
        driver._auth = {"api_key": api_key, "organization_id": org, "mode": "draft"}
        for d in drafts:
            assets = None
            if d.media:
                try:
                    asset = await upload_from_url(client, api_key, org, MEDIA_BASE + d.media[0])
                    entry = buf.asset_entry(asset)
                    if "image" in entry:
                        entry["image"]["metadata"]["altText"] = d.media[1]
                    assets = [entry] if asset.get("status", "ready") == "ready" else None
                except Exception as exc:  # post text only
                    d.notes.append(f"media skipped: {exc}")
            has_video = bool(assets and "video" in assets[0])
            for ch in channels:
                service = ch["service"]
                if service in buf.MEDIA_REQUIRED and not assets:
                    d.notes.append(f"{service}: skipped, it needs an image or a video")
                    continue
                text = d.short if service in buf.SHORT_TEXT_SERVICES and d.short else d.linkedin
                try:
                    data = await driver._graphql(client, buf._CREATE_POST, {
                        "input": buf.build_post_input(
                            text, ch["id"], mode="draft", due_at=d.due_at, assets=assets,
                            metadata=buf.service_metadata(service, has_video),
                        ),
                    })
                    result = data["createPost"]
                    if "post" not in result:
                        raise buf.BufferError(result.get("message", "refused"))
                    d.buffer_ids[service] = result["post"]["id"]
                except Exception as exc:
                    d.notes.append(f"{service}: {exc}")
        return channels


def summary(drafts: list[Draft], sent: bool) -> str:
    lines = [f"# Build log: {len(drafts)} post(s) {'sent to Buffer as drafts' if sent else '(dry run)'}", ""]
    for d in drafts:
        media = d.media[0] if d.media else "none"
        lines += [f"## {d.topic}", f"For {d.due_at} · media: {media}" + (f" · Buffer drafts: {', '.join(d.buffer_ids)}" if d.buffer_ids else ""),
                  "", d.linkedin, "", f"Short: {d.short}", *[f"_{n}_" for n in d.notes], ""]
    return "\n".join(lines)


async def check_setup() -> str:
    """Report whether the Buffer key and the AI key work, without creating anything."""
    lines = ["# Setup check", ""]
    key, org = os.getenv("BUFFER_API_KEY", ""), os.getenv("BUFFER_ORGANIZATION_ID", "")
    if not key:
        lines.append("- Buffer: BUFFER_API_KEY is missing")
    else:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                channels = await buf.list_channels(client, key, org)
            names = ", ".join(f"{c['service']} ({c['name']})" for c in channels) or "none linked yet"
            lines.append(f"- Buffer: key works. Channels: {names}")
        except Exception as exc:  # noqa: BLE001 - reported to the owner
            lines.append(f"- Buffer: key refused ({str(exc)[:120]})")
    lines.append(f"- AI writer: {'on (' + str(ai.provider()) + ')' if ai.is_enabled() else 'off: GROQ_API_KEY is missing, template posts'}")
    return "\n".join(lines) + "\n"


async def run(repos: list[str], count: int, days: int, dry_run: bool, weekdays=(0, 2, 4)) -> list[Draft]:
    now = dt.datetime.now(PARIS)
    if dry_run:
        report = await check_setup()
        print(report)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
                fh.write(report + "\n")
    commits = await fetch_commits(repos, now - dt.timedelta(days=days), os.getenv("GITHUB_TOKEN"))
    drafts = await write_posts(commits, count)
    for d, slot in zip(drafts, next_slots(now, len(drafts), weekdays=weekdays)):
        d.due_at = slot.isoformat()
        d.media = MEDIA[0]  # the owner wants the studio video on every post
    key, org = os.getenv("BUFFER_API_KEY", ""), os.getenv("BUFFER_ORGANIZATION_ID", "")
    only = [c for c in os.getenv("BUFFER_CHANNEL_IDS", "").split(",") if c.strip()]
    sent = bool(drafts) and not dry_run and bool(key and org)
    if sent:
        await send_to_buffer(drafts, key, org, only or None)
    text = summary(drafts, sent)
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return drafts


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn a week of commits into Buffer drafts.")
    parser.add_argument("--repos", required=True, help="comma-separated owner/name list")
    parser.add_argument("--posts", type=int, default=3)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--weekdays", default="0,2,4", help="posting days, 0 = Monday (default Mon, Wed, Fri)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    repos = [r.strip() for r in args.repos.split(",") if r.strip()]
    weekdays = tuple(int(d) for d in args.weekdays.split(",") if d.strip())
    asyncio.run(run(repos, args.posts, args.days, args.dry_run, weekdays))
    sys.exit(0)


if __name__ == "__main__":
    main()
