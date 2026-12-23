"""Simple one-step setup helper for OBS Auto-Broadcast (Windows / macOS / Linux).

Called by `setup_windows.bat` or directly via:
  python setup_obs.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _run_pip_install() -> None:
    req = ROOT / "requirements.txt"
    print("\n[1/4] Installing Python packages...")
    cmd = [sys.executable, "-m", "pip", "install", "-r", str(req)]
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        print("WARNING: pip install returned a non-zero exit code. Check Python/internet and retry.")


def _ensure_config() -> Path:
    print("\n[2/4] Preparing config.json...")
    cfg_path = ROOT / "config.json"
    example_path = ROOT / "config.example.json"
    if not cfg_path.exists() and example_path.exists():
        cfg = json.loads(example_path.read_text(encoding="utf-8"))
        default_proj = (ROOT / "stream_project").resolve()
        cfg.setdefault("antigravity", {})["project_path"] = str(default_proj)
        cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Created {cfg_path}")
    else:
        print(f"Keeping existing {cfg_path}")
    return cfg_path


def _ensure_stream_project() -> Path:
    print("\n[3/4] Creating default stream memory project folder...")
    proj_dir = (ROOT / "stream_project").resolve()
    proj_dir.mkdir(parents=True, exist_ok=True)
    rule_file = proj_dir / ".agents" / "rules" / "stream-context.md"
    if not rule_file.exists():
        rule_file.parent.mkdir(parents=True, exist_ok=True)
        rule_file.write_text(
            "---\n"
            "trigger: always_on\n"
            "---\n\n"
            "# Stream Memory\n\n"
            "Edit this file (or update it from the OBS Dock -> Project & MCP tab, or via MCP) "
            "with your games, language, tone, title style, description, and default tags.\n",
            encoding="utf-8",
        )
    print(f"Ready: {proj_dir}")
    return proj_dir


def _print_obs_and_mcp_guide() -> None:
    obs_script = (ROOT / "obs_auto_broadcast.py").resolve()
    mcp_script = (ROOT / "mcp_server.py").resolve()
    py_dir = Path(sys.executable).resolve().parent
    mcp_json = json.dumps(
        {
            "mcpServers": {
                "obs-auto-broadcast": {
                    "command": str(Path(sys.executable).resolve()),
                    "args": [str(mcp_script)],
                }
            }
        },
        indent=2,
    )

    print("\n[4/4] Setup complete! Do these 3 quick steps once in OBS Studio:")
    print("=" * 68)
    print(f"1) OBS -> Tools -> Scripts -> Python Settings")
    print(f"   Set Python Install Path to:  {py_dir}")
    print(f"2) OBS -> Tools -> Scripts -> '+' -> select:")
    print(f"   {obs_script}")
    print("3) OBS -> Docks -> Custom Browser Docks...")
    print("   Dock Name:  Auto-Broadcast")
    print("   URL:        http://127.0.0.1:8787")
    print("   Click Apply, then open the dock -> 'Project & MCP' tab to copy MCP!")
    print("=" * 68)
    print("\nMCP JSON (paste into Antigravity / Claude Desktop / Cursor / any AI):")
    print(mcp_json)
    print("\nOr in Antigravity CLI:")
    print(f'agy mcp add obs-auto-broadcast "{Path(sys.executable).resolve()}" "{mcp_script}"')
    print("\nStarter prompt for your AI after connecting MCP:")
    print(
        '  "This MCP is for my live streams in OBS. Create or link a project to save '
        "my stream memory so next time I start a stream from the OBS dock chat I don't "
        'have to say much."'
    )


def main() -> int:
    print("OBS Auto-Broadcast + MCP Easy Setup")
    _run_pip_install()
    _ensure_config()
    _ensure_stream_project()
    _print_obs_and_mcp_guide()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
