# OBS Auto-Broadcast + MCP Chat Dock

A simple OBS Studio plugin that gives you:
1. A **chat dock right inside OBS** (type what you want to stream — e.g., *"make live stream for PUBG PC"*).
2. One-click **Copy MCP Connection** inside the dock to paste into **Antigravity, Claude Desktop, Cursor, VS Code**, or any MCP AI.
3. Automatic **stream memory** stored in a project folder so next time you start a stream from the dock chat, you don't have to say much.
4. **Uses your exact OBS default stream settings** — never changes your encoder, bitrate, resolution, audio, or stream service.

---

## Simple 3-Step Setup (Windows)

### Step 1 — Run One-Click Setup
Requires **Python 3.11 or 3.12 (64-bit)** with **"Add Python to PATH"** checked.

```powershell
git clone https://github.com/onebotyt/obs-auto-broadcast.git
cd obs-auto-broadcast
```
Double-click **`setup_windows.bat`** (or run `python setup_obs.py`). It installs dependencies, creates `config.json`, creates your `stream_project/` memory folder, and prints the exact paths for Step 2.

### Step 2 — Add Plugin & Dock in OBS
1. **Tools → Scripts → Python Settings** → set **Python Install Path (64bit)** to the path printed by setup.
2. **Tools → Scripts → `+`** → pick `obs_auto_broadcast.py`.
3. **Docks → Custom Browser Docks…**
   - **Dock Name:** `Auto-Broadcast`
   - **URL:** `http://127.0.0.1:8787`
   - Click **Apply** and place the dock anywhere in OBS.

### Step 3 — Copy MCP Into Any AI
1. Open the **Auto-Broadcast** dock inside OBS → click **Project & MCP** (or the **Copy MCP** button in Chat).
2. Click **Copy MCP JSON** (or **Copy HTTP URL** / **Copy agy cmd**) and paste it into your AI client:
   - **Antigravity:** `%USERPROFILE%\.gemini\config\mcp_config.json` (or run the copied `agy mcp add` command)
   - **Claude Desktop / Cursor / VS Code / any MCP AI:** paste the copied JSON (template: [mcp_config.example.json](mcp_config.example.json))
3. Click **Copy AI Setup Prompt** and paste it into your AI once.
   - The MCP server automatically instructs the AI to **create or link a project folder and save your stream memory** (`games`, `language`, `style`, `title format`, `description`, `tags` + recent stream history).

---

## Daily Use (No Repeating Yourself)

Open the **Chat** tab inside OBS and just write:
- `create a stream` *(uses your saved project memory automatically!)*
- `make live stream for PUBG PC`
- `make the title more hype`

Review the generated **16:9 thumbnail, title, category, tags & description**, then click:
- **Go Live (OBS Default)** → updates enabled platforms (YouTube, Twitch, Kick) and starts OBS using your exact default settings.
- **Stage** → saves the draft so clicking **Start Streaming** manually in OBS publishes it.
- **Stop** *(when live)* → stops OBS cleanly.

---

## Optional: Auto-Update YouTube, Twitch & Kick
To automatically create YouTube broadcasts (with thumbnail) and update Twitch/Kick titles, categories & tags:
1. Edit `config.json`, set `"enabled": true` for `youtube` / `twitch` / `kick`, and add your app `client_id` & `client_secret` (Redirect URI: `http://localhost:8765/callback` — use `localhost`, not `127.0.0.1`, for Kick).
   - Tip: keep `youtube.privacy_status` as `"unlisted"` while testing, then change to `"public"`.
2. Run once in PowerShell:
   ```powershell
   python auth_setup.py all
   ```
*(Even without platform API keys, **Go Live (OBS Default)** still starts OBS using your exact default settings.)*

---

## MCP Tools Exposed

| Tool | Purpose |
| --- | --- |
| `get_stream_status` | Live OBS state, enabled platforms, linked project, and current draft |
| `get_stream_project_context` | Reads saved stream memory, `stream-context.md`, and recent stream history |
| `set_stream_project_context` | Creates/links a project folder and saves persistent stream memory |
| `render_thumbnail` | Renders a bold 1280×720 JPEG thumbnail (`< 2 MB` for YouTube) |
| `stage_stream` | Saves title, description, category, tags & thumbnail into the OBS dock draft |
| `go_live` | Updates enabled platforms and starts OBS using your **exact default settings** |
| `stop_stream` | Stops OBS cleanly |

Resources: `obs://stream/context`, `obs://stream/status`  
Prompts: `setup_stream_memory`, `create_stream`  
Live HTTP MCP endpoint: `http://127.0.0.1:8787/mcp`  
Stdio MCP server: `python mcp_server.py`

---

## Troubleshooting
- **Dock says `DISCONNECTED`:** Check **Tools → Scripts → Script Log** for `Dock server running at http://127.0.0.1:8787`.
- **`AGY CLI: Not in PATH`:** Sign in to `agy` or paste the full path to `agy.exe` in **Project & MCP → AGY CLI Path**.
- **YouTube thumbnail 403 error:** Custom thumbnails require a phone-verified YouTube account.
- **Kick OAuth redirect error:** Use `http://localhost:8765/callback` (not `127.0.0.1`).
- **`ModuleNotFoundError` in OBS Script Log:** Ensure OBS **Python Settings** points to the Python folder printed by `setup_windows.bat`.
