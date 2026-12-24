# PostPilot

[![Tests](https://github.com/debscoding-girl05/postpilot/actions/workflows/tests.yml/badge.svg)](https://github.com/debscoding-girl05/postpilot/actions/workflows/tests.yml)

A lightweight, single-process social media post automator with a web UI.

Write a post once, pick platforms, schedule it — PostPilot posts automatically.



## Build log on autopilot

Every Thursday the **Build log** workflow reads the week's commits of the studio and PostPilot repositories, writes three posts (with AI when `GROQ_API_KEY` is set, a plain template otherwise), attaches a real studio video or screenshot and saves them as **Buffer drafts** on every channel linked in Buffer (LinkedIn, X, Bluesky, Threads, Instagram…) for Monday, Wednesday and Friday at 12:15 (Paris). Posts quoting numbers that are not in the commits are dropped. Nothing is published without approval in Buffer.

Setup, once: in the repository's Settings → Secrets and variables → Actions, add `BUFFER_API_KEY` (publish.buffer.com → Settings → API) and `GROQ_API_KEY` (free at console.groq.com). Run it by hand from the Actions tab → Build log → Run workflow. Locally: `uv run python -m app.buildlog --repos owner/repo --dry-run`.

## Try it from your phone (no install)

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/debscoding-girl05/postpilot)

Open the link in your phone's browser (Safari or Chrome, signed in to GitHub), tap **Create codespace** and wait about 3 minutes: PostPilot installs and starts by itself. Open the **Ports** tab and tap the globe next to port 8000 (PostPilot). The page is private to your GitHub account. The codespace stops on its own after 30 minutes without use (free plan: about 60 core-hours a month).

## The human approach

- **Free open APIs** (Bluesky, Mastodon) use official SDKs with app passwords / tokens.
- **Buffer** (recommended for LinkedIn, X, Threads, Instagram): one Buffer API key,
  official connections, no browser. Posts are saved as drafts that wait for your
  approval in Buffer (or queued, if you choose). Connect it with
  `POST /api/accounts/connect/buffer` and `{api_key, channel_id, organization_id}`.
- **Locked platforms** (Instagram, Twitter/X, LinkedIn, TikTok) capture a real browser
  session once: a visible browser opens, you log in normally, and the cookies are saved
  for silent headless reuse later.
- No Redis, no Celery, no message queues, no frontend build step. One Python process.

## Run

```bash
uv sync
uv run playwright install chromium
cp .env.example .env   # then edit APP_SECRET
uv run uvicorn main:app --reload
```

Open http://localhost:8000

## Architecture

| File | Role |
|------|------|
| `main.py` | FastAPI app, REST API, scheduler bootstrap |
| `app/database.py` | SQLAlchemy 2.x async models (accounts, posts, post_results) |
| `app/scheduler.py` | APScheduler job store + `execute_post` (posts to every platform) |
| `app/session_capture.py` | Headed-browser login capture → saved session JSON |
| `app/content_processor.py` | Per-platform image resize + caption adaptation |
| `app/platforms/*` | One driver per platform behind a `BasePlatform` interface |
| `app/ai.py` | Optional AI captions via xAI Grok (set `XAI_API_KEY`) |
| `app/image_gen.py` | Optional AI image generation via xAI Grok (`grok-2-image`) |
| `app/video_gen.py` | Local short-video slideshow from images via ffmpeg (no key) |
| `app/music.py` | Original background music composed from a seed, laid under a video (no key, no licence) |
| `app/platforms/buffer.py` | Buffer's official GraphQL API: drafts or queued posts, with image/video upload |
| `app/video_ai.py` | Optional AI text-to-video via fal.ai or Replicate |
| `static/index.html` | Entire frontend (Tailwind CDN + Alpine.js) |

## Media creation

The composer can build the media for a post, not just attach it:

- **AI images** — describe an image; Grok (`grok-2-image`) generates it. Reuses `XAI_API_KEY`.
- **Slideshow video** — turns the post's images into a 1080×1920 MP4 with fades and a gentle Ken Burns zoom. Pure ffmpeg, no API key, ideal for TikTok/Reels.
- **AI text-to-video** — true generative video via fal.ai or Replicate (`FAL_KEY` / `REPLICATE_API_TOKEN` + a model id). Runs as a background job the UI polls.

- **Background music** — `python -m app.music --video in.mp4 --out out.mp4 --seed 7` composes a calm lo-fi track (key, tempo and chords change with the seed) and lays it under the video. Standard library only, so it also runs in CI: Deb's Agent Studio uses it in a GitHub Action that films its 3D office after every change.

All require `ffmpeg` on PATH for the slideshow path (the Dockerfile installs it).

Sessions and credentials never leave the box; `auth_data` is Fernet-encrypted with `APP_SECRET`.
