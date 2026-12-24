import datetime as dt

import pytest

from app import buildlog as bl


def test_keep_commit_skips_noise():
    assert bl.keep_commit("feat(web): rest area with beds")
    assert not bl.keep_commit("docs: refresh studio tour and screenshots [skip ci]")
    assert not bl.keep_commit("Merge pull request #3")
    assert not bl.keep_commit("chore(deps): Bump vitest")
    assert not bl.keep_commit("feat: x", author_login="github-actions[bot]")


def test_next_slots_are_mon_wed_fri_at_lunch():
    thursday = dt.datetime(2026, 12, 24, 11, 0, tzinfo=bl.PARIS)
    slots = bl.next_slots(thursday, 3)
    assert [s.strftime("%a %H:%M") for s in slots] == ["Fri 12:15", "Mon 12:15", "Wed 12:15"]
    assert slots[1].date() == dt.date(2026, 12, 28)


def test_grounded_rejects_invented_numbers():
    source = "[a] 2026-12-23 feat: six floors and 14 agents"
    assert bl.grounded("My studio has 14 agents on 6 floors", source)
    assert not bl.grounded("Already 500 users love it", source)


def test_parse_posts_handles_fences_and_junk():
    raw = '```json\n[{"topic":"T","linkedin":"Hello","short":"Hi"}, {"topic":"x"}]\n```'
    assert bl.parse_posts(raw) == [{"topic": "T", "linkedin": "Hello", "short": "Hi"}]
    assert bl.parse_posts("no json here") == []


def test_template_posts_use_commit_subjects():
    commits = [bl.Commit("me/studio", "abc1234", "feat(web): beds\n\nbody", "2026-12-23T10:00:00Z")]
    [draft] = bl.template_posts(commits, 2)
    assert "feat(web): beds" in draft.linkedin
    assert "https://github.com/me/studio" in draft.linkedin
    assert len(draft.short) <= 280


@pytest.mark.asyncio
async def test_write_posts_falls_back_without_ai(monkeypatch):
    monkeypatch.setattr(bl.ai, "is_enabled", lambda: False)
    commits = [bl.Commit("me/a", "1", "feat: one", "2026-12-23"), bl.Commit("me/b", "2", "fix: two", "2026-12-23")]
    drafts = await bl.write_posts(commits, 2)
    assert [d.topic for d in drafts] == ["This week in a", "This week in b"]


@pytest.mark.asyncio
async def test_write_posts_drops_ungrounded_ai_posts(monkeypatch):
    monkeypatch.setattr(bl.ai, "is_enabled", lambda: True)

    async def fake_chat(system, prompt):
        return '[{"topic":"good","linkedin":"Added beds today","short":"beds"},' \
               '{"topic":"bad","linkedin":"We reached 10000 users","short":"wow"}]'

    monkeypatch.setattr(bl.ai, "_chat", fake_chat)
    drafts = await bl.write_posts([bl.Commit("me/a", "1", "feat: beds", "2026-12-23")], 2)
    assert [d.topic for d in drafts] == ["good"]


@pytest.mark.asyncio
async def test_send_to_buffer_drafts_every_channel_with_its_own_text(monkeypatch):
    import httpx
    import json

    sent = []

    def handler(request):
        if request.url.host == "uploads.buffer.com":
            return httpx.Response(200, json={"id": "v1", "type": "video", "status": "ready"})
        body = json.loads(request.content)
        if "channels" in body["query"]:
            return httpx.Response(200, json={"data": {"channels": [
                {"id": "li", "name": "me", "service": "linkedin"},
                {"id": "bs", "name": "me", "service": "bluesky"},
                {"id": "ig", "name": "me", "service": "instagram"},
            ]}})
        sent.append(body["variables"]["input"])
        return httpx.Response(200, json={"data": {"createPost": {"post": {"id": "p", "status": "draft"}}}})

    real = httpx.AsyncClient
    monkeypatch.setattr(bl.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(bl.buf.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    draft = bl.Draft("T", "long text", "short text", due_at="2026-12-28T12:15:00+01:00", media=bl.MEDIA[0])
    await bl.send_to_buffer([draft], "key", "org")
    assert [i["channelId"] for i in sent] == ["li", "bs", "ig"]
    assert [i["text"] for i in sent] == ["long text", "short text", "long text"]
    assert all(i["saveToDraft"] is True for i in sent)
    assert sent[2]["metadata"]["instagram"]["type"] == "reel"
    assert set(draft.buffer_ids) == {"linkedin", "bluesky", "instagram"}


@pytest.mark.asyncio
async def test_write_posts_survives_an_ai_error(monkeypatch):
    monkeypatch.setattr(bl.ai, "is_enabled", lambda: True)

    async def broken(system, prompt):
        raise RuntimeError("404 model not found")

    monkeypatch.setattr(bl.ai, "_chat", broken)
    drafts = await bl.write_posts([bl.Commit("me/a", "1", "feat: beds", "2026-12-23")], 2)
    assert drafts and drafts[0].topic == "This week in a"
