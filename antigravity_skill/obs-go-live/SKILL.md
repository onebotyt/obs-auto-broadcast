---
name: obs-go-live
description: Automatically generate a stream title, SEO description, tags, and 16:9 thumbnail image, create/update broadcasts on YouTube, Twitch, and Kick, and start streaming in OBS Studio whenever the user asks to start streaming or go live.
---

# OBS Go-Live Workflow

When the user asks to **start streaming**, **go live**, or **prepare a stream** (e.g. "start streaming Valorant ranked" or "prepare my stream for coding tonight"):

## 1. Check Topic & Mode
- Extract the **topic / game / activity** from the user's message.
- If the user didn't specify what they're streaming, check their active OBS scene first:
  ```powershell
  python go_live.py --status --json
  ```
- Determine mode:
  - **"start streaming" / "go live"** -> create/update broadcasts **and** start OBS (`--start-obs`).
  - **"prepare stream" / "stage stream"** -> save metadata without going live yet (`--stage-only`).
  - **"test" / "dry run"** -> preview only (`--dry-run`).

## 2. Generate Fresh Metadata
Craft engaging, platform-friendly metadata tailored to the user's topic:
- **Title**: punchy, curiosity-driven, under 90 characters (fits YouTube's 100-char and Twitch/Kick's 140-char limits).
- **Description**: 3–5 concise sentences with a clear hook, what viewers can expect, a short call to action, and 3–5 relevant hashtags.
- **Category**: exact game or stream category name (e.g., `Valorant`, `Elden Ring`, `Just Chatting`, `Science & Technology`).
- **Tags**: 5–8 short alphanumeric tags with no spaces or `#` (e.g., `valorant,ranked,fps,live,gaming`).

## 3. Generate a 16:9 Thumbnail
- Create a bold, high-contrast **16:9** thumbnail image (`1280x720`) matching the stream title and topic using your image generation tool (save it into `output/thumbnails/live_<timestamp>.png` or `.jpg`).
- If image generation isn't available, omit `--thumbnail` and pass `--auto-metadata --capture-scene` so `go_live.py` renders a styled 1280x720 JPEG thumbnail from the active OBS scene screenshot automatically.

## 4. Create Broadcasts & Trigger OBS
Run `go_live.py` from the `obs-auto-broadcast` project directory:

```powershell
python go_live.py `
  --title "<TITLE>" `
  --description "<DESCRIPTION>" `
  --category "<CATEGORY>" `
  --tags "<TAG1,TAG2,...>" `
  --thumbnail "<THUMBNAIL_PATH>" `
  --start-obs `
  --json
```

For staging without going live immediately, replace `--start-obs` with `--stage-only`.

## 5. Report Results Clearly
Parse the JSON output and reply concisely with:
- Title, category, and thumbnail file path used
- Direct live/studio link for each updated platform (`youtube`, `twitch`, `kick`)
- Any warnings or per-platform errors (never hide failed platforms)
- Multistream mode/targets active (`multistream.mode` & `multistream.targets`) and confirmation of whether OBS started streaming
