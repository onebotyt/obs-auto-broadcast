# OBS Auto-Broadcast + Antigravity Chat Dock

A clean OBS Studio plugin with a **dockable chat window right inside OBS** — just like Twitch/YouTube chat docks.

Type a message like:
- *"create a stream"*
- *"make live stream for PUBG PC"*

…and the dock calls your **linked Antigravity project** (via local `agy` CLI) to generate a fresh **thumbnail, title, description, category, and tags**, shows you the preview right inside OBS, creates/updates your broadcast metadata (**YouTube, Twitch, Kick**), and starts streaming using your **exact OBS default settings** (never alters your encoder, bitrate, resolution, audio, or stream service).

---

## How It Works

```
OBS Chat Dock (Docks → Custom Browser Docks → http://127.0.0.1:8787)
  • You type: "make live stream for PUBG PC"
  • Calls your local Antigravity CLI (`agy -p ... --output-format json`)
    inside your LINKED Antigravity project folder
  • Antigravity remembers your stream style via .agents/rules/stream-context.md
  • Returns title, description, category, tags & 16:9 thumbnail preview
  • Click "Go Live (OBS Default)":
      ├──► Updates YouTube (new broadcast + thumbnail), Twitch & Kick metadata
      └──► Triggers standard OBS Start Streaming (uses YOUR default OBS settings!)
```

> **Optional multistream:** If you want OBS's single encoder to also push to extra RTMP/RTMPS targets, set `multistream.enabled: true` in `config.json`. It is **OFF by default**, so nothing in your OBS output/encoder setup is changed unless you ask for it.

---

## Windows Setup Guide

### 1. Clone & Install Python Dependencies
Requires **Python 3.11 or 3.12 (64-bit)** with **"Add Python to PATH"** checked.
```powershell
git clone https://github.com/onebotyt/obs-auto-broadcast.git
cd obs-auto-broadcast
pip install -r requirements.txt
Copy-Item config.example.json config.json
```

### 2. Load the Plugin in OBS Studio
1. Open OBS Studio → **Tools → Scripts → Python Settings**
2. Set **Python Install Path (64bit)** to your Python 3.11/3.12 folder (e.g. `C:\Users\<You>\AppData\Local\Programs\Python\Python312`).
3. Switch to the **Scripts** tab → click **`+`** → select `obs_auto_broadcast.py`.
4. The built-in dock server starts automatically at `http://127.0.0.1:8787`.

### 3. Add the Chat Dock Inside OBS
1. In OBS Studio top menu: **Docks → Custom Browser Docks…**
2. Add a new row:
   - **Dock Name:** `Auto-Broadcast`
   - **URL:** `http://127.0.0.1:8787`
3. Click **Apply** and drag/snap the dock anywhere in your OBS layout just like any other dock.

### 4. Link Your Antigravity Project (One-Time)
Inside the new **Auto-Broadcast** dock in OBS:
1. Click the **Project & Setup** tab.
2. Fill in:
   - **Project Name:** e.g., `My Gaming Channel`
   - **Project Folder Path:** your Antigravity project folder (e.g., `D:\Antigravity\MyStreamProject`)
   - **Stream Memory:** describe what kind of streams you make (e.g., *"PUBG PC ranked squads, high-energy commentary, hype titles, bold action thumbnails"*)
3. Click **Save & Link Project**.
   - This automatically writes `.agents/rules/stream-context.md` (`trigger: always_on`) inside that project folder so Antigravity **always remembers** your stream style.
   - Make sure the Antigravity CLI (`agy`) is installed and signed in once interactively in your terminal (`agy --version`). If `agy` is not found yet, the dock falls back smoothly to the local template/Gemini generator.

### 5. Connect Streaming Platforms (Optional — YouTube / Twitch / Kick)
If you want the plugin to automatically create broadcasts and update titles/descriptions/thumbnails on your channels:
1. Open `config.json`, set `"enabled": true` for `youtube`, `twitch`, and/or `kick`, and add each app's `client_id` & `client_secret` (Redirect URI: `http://localhost:8765/callback` — use `localhost`, not `127.0.0.1`, for Kick).
   - Keep `youtube.privacy_status` as `"unlisted"` for your first test, then switch to `"public"`.
2. Run the one-time OAuth setup in PowerShell:
   ```powershell
   python auth_setup.py all
   ```
   *(Tokens are saved locally in `tokens/` and auto-refreshed — never commit `config.json` or `tokens/`.)*

> Even if you haven't set up platform APIs yet, **Go Live (OBS Default)** will still start your OBS stream using your exact OBS default settings!

---

## Connect Any AI via MCP (Recommended!)

This plugin is a **standard zero-dependency Model Context Protocol (MCP) server** — works with **Antigravity, Claude Desktop, Cursor, VS Code, Windsurf**, or any MCP-compatible AI.

### Option 1: Local stdio (`mcp_server.py` — Universal)
Copy from [mcp_config.example.json](mcp_config.example.json) into your AI client's MCP config (for **Antigravity**: `%USERPROFILE%\.gemini\config\mcp_config.json`):

```json
{
  "mcpServers": {
    "obs-auto-broadcast": {
      "command": "python",
      "args": ["C:\\path\\to\\obs-auto-broadcast\\mcp_server.py"]
    }
  }
}
```
Or in **Antigravity CLI**:
```powershell
agy mcp add obs-auto-broadcast python C:\path\to\obs-auto-broadcast\mcp_server.py
```

### Option 2: Streamable HTTP (`/mcp` — Live OBS Plugin Endpoint)
Whenever `obs_auto_broadcast.py` is loaded in OBS, it automatically serves MCP over HTTP at:
```
http://127.0.0.1:8787/mcp
```
*(When running via `mcp_server.py` stdio, it also automatically proxies to `http://127.0.0.1:8787` when OBS is open so the OBS dock UI stays in sync and uses OBS's exact default settings!)*

### Available MCP Tools
| Tool | What It Does |
| --- | --- |
| `get_stream_status` | Live OBS status, active scene, enabled platforms, and linked project info |
| `get_stream_project_context` | Reads your saved stream memory/style so any AI remembers your channel |
| `set_stream_project_context` | Saves/updates project name, folder path, and stream memory (`stream-context.md`) |
| `capture_obs_scene` | Captures a 1280×720 screenshot of your current OBS scene |
| `render_thumbnail` | Renders a bold 1280×720 JPEG thumbnail (`< 2 MB` for YouTube) |
| `stage_stream` | Saves title, description, category, tags & thumbnail into the OBS dock draft |
| `go_live` | Updates YouTube/Twitch/Kick broadcasts & starts OBS using your **exact default settings** |
| `stop_stream` | Stops the active OBS stream cleanly |

It also exposes **resources** (`obs://stream/context`, `obs://stream/status`) and a reusable **prompt** (`create_stream`).

---

## How to Use the Dock

### Chat Tab (Daily Workflow)
1. Type anything in the chat box, for example:
   - `create a stream` *(uses your linked Antigravity project memory!)*
   - `make live stream for PUBG PC`
   - `make the title more hype and add squad tags` *(follow-up tweak in same conversation!)*
2. Preview the generated **16:9 thumbnail**, **Title**, **Category**, **Tags**, and **Description**. Edit any field directly if you want.
3. Click:
   - **Go Live (OBS Default)** → creates/updates broadcasts on enabled platforms and starts OBS with your exact default OBS settings.
   - **Stage** → saves it so clicking **Start Streaming** manually in OBS publishes it automatically.
   - **Stop** *(shown while live)* → stops OBS cleanly.

### Optional: Auto-Start From Chat
In **Project & Setup**, check **Auto-start OBS when I explicitly ask to "go live" or "start stream"**. Leave it unchecked if you always want to preview first.

### Optional: CLI / Standalone Dock Mode
You can also run the dock server outside OBS or trigger broadcasts directly:
```powershell
# Run the dock UI standalone
python -m core.dock_server

# Preview metadata without going live
python go_live.py --topic "PUBG PC Ranked Squads" --auto-metadata --dry-run --json

# Check OBS status
python go_live.py --status --json
```

---

## Optional: One-Stream Multistreaming
If you want OBS's **single** encoded stream to also go live on extra platforms (without changing OBS's main encoder):
- **`"builtin"`:** Keep your primary platform in OBS **Settings → Stream**, set `multistream.enabled: true` and fill in `multistream.targets` (Twitch / Kick / YouTube RTMP URL + stream key) in `config.json`, and check **Optional: enable multistream.targets fan-out** in OBS **Tools → Scripts**.
- **`"multi_rtmp_ws"`:** Triggers `obs-multi-rtmp` `start_all` / `stop_all` via WebSocket.
- **`"relay"`:** Point OBS **Settings → Stream** at a single relay ingest (e.g., Restream / NGINX-RTMP) for 1× upload bandwidth.

---

## Troubleshooting
- **Dock shows `DISCONNECTED`:** Confirm `obs_auto_broadcast.py` is loaded in **Tools → Scripts** and **Script Log** shows `Dock server running at http://127.0.0.1:8787`.
- **`AGY CLI: Not in PATH`:** Install/sign in to Antigravity CLI (`agy`) or enter its full path (e.g. `C:\...\agy.exe`) in **Project & Setup → AGY CLI Path**.
- **YouTube thumbnail 403 error:** Custom thumbnails require a phone-verified YouTube account.
- **Kick OAuth redirect error:** Use `http://localhost:8765/callback` (never `127.0.0.1`).
- **`ModuleNotFoundError` in OBS Script Log:** Ensure OBS **Python Settings** points to the same Python 3.11/3.12 where you ran `pip install -r requirements.txt`.
