# OBS Auto-Broadcast (Windows + Antigravity + Multi-Platform)

Automatically generate a **thumbnail, title, and description**, create/update your livestream broadcasts on **YouTube, Twitch, and Kick**, and start streaming in **OBS Studio** — either by **telling Antigravity "start streaming <topic>"** or by **clicking Start Streaming manually in OBS**.

---

## Architecture Overview

```
You say: "Start streaming Elden Ring boss rush"
        │
        ▼
  Antigravity (with obs-go-live skill)
   • Writes catchy title, description, category & tags
   • Generates a fresh 16:9 thumbnail
   • Calls go_live.py --start-obs --json
        │
        ├──► YouTube Data API v3  (insert broadcast → bind stream key → upload thumbnail)
        ├──► Twitch Helix API     (resolve category → PATCH title, game, tags, language)
        ├──► Kick Public API v1/2 (resolve category → PATCH title, category, tags)
        ├──► Saves state/active_broadcast.json (deduplication lock)
        └──► OBS WebSocket v5     (triggers StartStream)
                 │
                 ▼
       OBS Studio (obs_auto_broadcast.py)
        • Encodes ONE single stream!
        • Sees fresh Antigravity broadcast → skips duplicate metadata call
        • Automatically fans out that SAME active encoder to your extra
          RTMP/RTMPS targets (Twitch, Kick, etc.) when multistream.mode="builtin"
        • On manual Start Streaming: publishes staged metadata or fallback
```

### One OBS Stream → Multiple Platforms (`multistream` Modes)

OBS Studio's built-in "Manage Broadcast" button is YouTube-only and not exposed to scripts, so this plugin creates the single OBS stream and fans it out using whichever mode you prefer in `config.json`:

| Mode | How It Works | Encoding Load | Upload Bandwidth |
| --- | --- | --- | --- |
| **`"builtin"`** *(default)* | Keep your primary platform (e.g., **YouTube**) in OBS **Settings → Stream**, and list extra targets (**Twitch**, **Kick**) in `multistream.targets`. `obs_auto_broadcast.py` attaches `rtmp_output` targets to OBS's **already-running encoder** automatically when you go live (no extra plugin needed!). | **1× encode** | N× upload |
| **`"multi_rtmp_ws"`** | If you use the WebSocket-enabled build of `obs-multi-rtmp`, `go_live.py` triggers `sorayuki.multi_rtmp` `start_all` / `stop_all` alongside OBS. | **1× encode** | N× upload |
| **`"relay"`** | Point OBS **Settings → Stream** at a single relay ingest (e.g., Restream / self-hosted NGINX-RTMP). OBS pushes **one** stream to the relay while `go_live.py` updates title, description, category, tags, and thumbnail on every platform. | **1× encode** | **1× upload** |

**Recommended shared OBS encoder settings (works across YouTube, Twitch & Kick):**
- **Codec:** H.264 (NVENC / AMD / x264) — *Kick requires H.264*
- **Rate Control:** CBR — *Kick & Twitch require CBR*
- **Bitrate:** `6000 kbps` (1080p60) or `4500–6000 kbps` (1080p30) — *Kick max is 8000 kbps*
- **Keyframe Interval:** `2 s`
- **Audio:** Stereo, `48 kHz`

> **Platform API reality check:**
> - **YouTube** supports creating a brand-new live broadcast, binding it to your reusable stream key (`enableAutoStart: true`), setting title, description, tags, and uploading a custom 16:9 thumbnail (`<= 2 MB`).
> - **Twitch** and **Kick** do not have separate "create broadcast" or custom live-thumbnail upload APIs — both update your channel's live title, category, and tags right before OBS goes live.

---

## Windows Setup Guide

### 1. Install Python 3.11 or 3.12 (for OBS + CLI)
1. Download Python 3.11 or 3.12 (64-bit) from [python.org](https://www.python.org/downloads/windows/) and check **"Add Python to PATH"**.
2. Open PowerShell in this `obs-auto-broadcast` folder and install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
3. Point OBS to that same Python installation:
   - Open OBS Studio → **Tools → Scripts → Python Settings**
   - Set **Python Install Path (64bit)** to your Python folder (e.g., `C:\Users\<You>\AppData\Local\Programs\Python\Python312`).

### 2. Enable OBS WebSocket Server
Built into OBS Studio 28+:
1. In OBS → **Tools → WebSocket Server Settings**
2. Check **Enable WebSocket server** (default port `4455`).
3. Copy the **Server Password** (you'll paste it into `config.json`).

### 3. Configure `config.json`
Copy `config.example.json` to `config.json`:
```powershell
Copy-Item config.example.json config.json
```
Fill in:
- `obs_websocket.password`: your OBS WebSocket password.
- Set `"enabled": true` for each platform you want (`youtube`, `twitch`, `kick`) and add each app's `client_id` & `client_secret`:
  - **YouTube**: Google Cloud Console → enable **YouTube Data API v3** → OAuth Client ID (Desktop or Web) → Redirect URI: `http://localhost:8765/callback`. Keep `"privacy_status": "unlisted"` while testing, then switch to `"public"`.
  - **Twitch**: [dev.twitch.tv/console](https://dev.twitch.tv/console) → Register App → OAuth Redirect URL: `http://localhost:8765/callback`.
  - **Kick**: Kick Developer Portal → Create App → Redirect URI: `http://localhost:8765/callback` *(always use `localhost`, not `127.0.0.1`, to avoid Kick's redirect quirk)*.
- **To stream to multiple platforms from one OBS stream (`multistream.mode: "builtin"`)**: keep your primary platform (e.g. YouTube) in OBS **Settings → Stream**, then enable your *other* platforms inside `multistream`:
  ```json
  "multistream": {
    "enabled": true,
    "mode": "builtin",
    "targets": [
      {
        "name": "twitch",
        "enabled": true,
        "server": "rtmp://live.twitch.tv/app",
        "stream_key": "YOUR_TWITCH_STREAM_KEY"
      },
      {
        "name": "kick",
        "enabled": true,
        "server": "YOUR_KICK_RTMPS_URL_FROM_DASHBOARD",
        "stream_key": "YOUR_KICK_STREAM_KEY"
      }
    ]
  }
  ```
- *(Optional)* `ai.gemini_api_key` + `manual_stream_fallback.use_gemini: true` if you want AI-generated titles/descriptions even when clicking **Start Streaming** manually without Antigravity.

### 4. Authorize Your Accounts (One-Time)
```powershell
python auth_setup.py youtube
python auth_setup.py twitch
python auth_setup.py kick
# Or authorize all enabled platforms at once:
python auth_setup.py all
```
Tokens are saved locally in `tokens/<platform>.json` and refreshed automatically. (Never commit `config.json` or `tokens/`.)

### 5. Load the OBS Plugin Script
1. Open OBS Studio → **Tools → Scripts**
2. Click **`+`** and choose `obs_auto_broadcast.py`
3. Verify `config.json Path` points to your `config.json`
4. Leave **Single-encoder multistream fan-out** checked if using `multistream.mode: "builtin"`
5. Click **Check Config / Status** and **Test Dry-Run (No Live Broadcast)** — inspect **Script Log** to verify everything reports OK!

### 6. Install the Antigravity Skill
Copy `antigravity_skill\obs-go-live` into your Antigravity global skills directory:
```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.gemini\config\skills" | Out-Null
Copy-Item -Recurse -Force "antigravity_skill\obs-go-live" "$env:USERPROFILE\.gemini\config\skills\obs-go-live"
```

---

## How to Use It (Daily Workflow)

### Option A: Tell Antigravity to Go Live (Recommended)
Just talk to Antigravity:
- **Go live immediately:** *"Start streaming Valorant ranked"*
  → Antigravity generates a fresh title, description, tags, and 16:9 thumbnail, creates/updates YouTube + Twitch + Kick, starts OBS, and automatically fans out your single stream to every enabled target.
- **Stage for later:** *"Prepare my stream for Elden Ring"*
  → Saves the generated metadata & thumbnail so the next time you click **Start Streaming** in OBS, it publishes automatically.
- **Check status / stop:** *"Is my stream live?"* or *"Stop my stream."*

### Option B: Click "Start Streaming" Manually in OBS
1. *(Optional)* Enter a quick topic in **Tools → Scripts → obs_auto_broadcast.py → Manual Topic Override**.
2. Click **Start Streaming** in OBS.
3. The script publishes any staged Antigravity metadata — or generates a fresh title, description, and 1280×720 thumbnail automatically (using Gemini if enabled, or template + OBS scene screenshot).
4. Once streaming starts, the script attaches your `multistream.targets` to the **same single encoder** so all platforms go live simultaneously.
5. When you click **Stop Streaming**, all secondary outputs stop and clean up automatically.

### Option C: Direct CLI Commands

```powershell
# Safe dry-run (no API calls, no OBS start)
python go_live.py --topic "Minecraft Hardcore Day 1" --auto-metadata --dry-run --json

# Go live with custom title/description/thumbnail and start OBS
python go_live.py --title "Elden Ring Boss Rush" --description "Taking down every boss tonight!" --category "Elden Ring" --tags "eldenring,live,gaming" --thumbnail "output/thumbnails/elden.jpg" --start-obs --json

# Stage metadata for next manual OBS click
python go_live.py --title "Chill Coding" --description "Building OBS tools!" --stage-only

# Check OBS stream status + multistream targets + last broadcast state
python go_live.py --status --json

# Stop OBS stream (and obs-multi-rtmp targets if using multi_rtmp_ws mode)
python go_live.py --stop-obs --json
```

---

## Running Tests

```powershell
python -m unittest discover -s tests -v
```

---

## Troubleshooting
- **YouTube thumbnail 403 error:** Custom thumbnails require a phone-verified YouTube account.
- **YouTube "No reusable liveStream found":** Open YouTube Studio → Go Live once to initialize your default stream key, or set `youtube.stream_id` in `config.json`.
- **Kick OAuth redirect error:** Use `http://localhost:8765/callback` (never `127.0.0.1`).
- **Kick stream won't connect / black screen:** Confirm OBS encoder settings are **H.264, CBR, ≤ 8000 kbps, 2 s keyframe interval, 48 kHz stereo**.
- **OBS Script Log shows `ModuleNotFoundError`:** Ensure OBS Python Settings points to the same Python where you ran `pip install -r requirements.txt`.
- **Duplicate YouTube broadcasts:** Only happens if `state/active_broadcast.json` was deleted or more than `dedup_window_seconds` (default 180s) elapsed between `go_live.py` and OBS starting.
