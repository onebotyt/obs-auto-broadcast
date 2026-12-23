"""One-time interactive OAuth setup helper for YouTube, Twitch, and Kick.

Usage (on Windows/macOS/Linux):
  python auth_setup.py youtube
  python auth_setup.py twitch
  python auth_setup.py kick
  python auth_setup.py all

Make sure your app's redirect URI matches config.json (default: http://localhost:8765/callback).
Note: Use `localhost` (not `127.0.0.1`) especially for Kick OAuth 2.1 + PKCE!
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import secrets
import sys
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import requests

from core.config import load_config, save_token


def _wait_for_oauth_code(redirect_uri: str, expected_state: str, timeout: int = 180) -> str:
    parsed = urllib.parse.urlparse(redirect_uri)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8765
    expected_path = parsed.path or "/callback"

    captured: dict[str, str | None] = {"code": None, "error": None, "state": None}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            req = urllib.parse.urlparse(self.path)
            if req.path != expected_path:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(req.query)
            captured["code"] = qs.get("code", [None])[0]
            captured["error"] = qs.get("error", [None])[0]
            captured["state"] = qs.get("state", [None])[0]

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if captured["code"]:
                html = "<h2>Authorization complete!</h2><p>You can close this tab and return to your terminal.</p>"
            else:
                html = f"<h2>Authorization failed</h2><p>{captured['error'] or 'Unknown error'}</p>"
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = HTTPServer((host, port), CallbackHandler)
    server.timeout = timeout
    print(f"Waiting for browser callback on {redirect_uri} ...")
    server.handle_request()
    server.server_close()

    if captured["error"]:
        raise RuntimeError(f"OAuth error: {captured['error']}")
    if not captured["code"]:
        raise RuntimeError("No authorization code received (timed out or cancelled).")
    if captured["state"] != expected_state:
        raise RuntimeError("OAuth state mismatch — aborting for safety.")
    return captured["code"]


def _generate_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return verifier, challenge


def auth_youtube(cfg: dict[str, Any]) -> None:
    yc = cfg["youtube"]
    if not yc.get("client_id") or not yc.get("client_secret"):
        raise RuntimeError("Set youtube.client_id and youtube.client_secret in config.json first.")
    redirect_uri = yc.get("redirect_uri", "http://localhost:8765/callback")
    state = secrets.token_urlsafe(16)
    params = {
        "client_id": yc["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "https://www.googleapis.com/auth/youtube https://www.googleapis.com/auth/youtube.force-ssl",
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    url = f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}"
    print("\nOpening YouTube authorization URL:\n", url)
    webbrowser.open(url)
    code = _wait_for_oauth_code(redirect_uri, state)

    resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": code,
            "client_id": yc["client_id"],
            "client_secret": yc["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"YouTube token exchange failed ({resp.status_code}): {resp.text}")
    path = save_token("youtube", resp.json())
    print(f"YouTube token saved to {path}")


def auth_twitch(cfg: dict[str, Any]) -> None:
    tc = cfg["twitch"]
    if not tc.get("client_id") or not tc.get("client_secret"):
        raise RuntimeError("Set twitch.client_id and twitch.client_secret in config.json first.")
    redirect_uri = tc.get("redirect_uri", "http://localhost:8765/callback")
    state = secrets.token_urlsafe(16)
    params = {
        "client_id": tc["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "channel:manage:broadcast",
        "state": state,
    }
    url = f"https://id.twitch.tv/oauth2/authorize?{urllib.parse.urlencode(params)}"
    print("\nOpening Twitch authorization URL:\n", url)
    webbrowser.open(url)
    code = _wait_for_oauth_code(redirect_uri, state)

    resp = requests.post(
        "https://id.twitch.tv/oauth2/token",
        data={
            "client_id": tc["client_id"],
            "client_secret": tc["client_secret"],
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"Twitch token exchange failed ({resp.status_code}): {resp.text}")
    path = save_token("twitch", resp.json())
    print(f"Twitch token saved to {path}")


def auth_kick(cfg: dict[str, Any]) -> None:
    kc = cfg["kick"]
    if not kc.get("client_id") or not kc.get("client_secret"):
        raise RuntimeError("Set kick.client_id and kick.client_secret in config.json first.")
    redirect_uri = kc.get("redirect_uri", "http://localhost:8765/callback")
    if "127.0.0.1" in redirect_uri:
        print("WARNING: Kick OAuth can fail with 127.0.0.1 redirect URIs. Use http://localhost:8765/callback instead.")
    state = secrets.token_urlsafe(16)
    verifier, challenge = _generate_pkce()
    params = {
        "response_type": "code",
        "client_id": kc["client_id"],
        "redirect_uri": redirect_uri,
        "scope": "user:read channel:read channel:write",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    url = f"https://id.kick.com/oauth/authorize?{urllib.parse.urlencode(params)}"
    print("\nOpening Kick authorization URL:\n", url)
    webbrowser.open(url)
    code = _wait_for_oauth_code(redirect_uri, state)

    resp = requests.post(
        "https://id.kick.com/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "authorization_code",
            "client_id": kc["client_id"],
            "client_secret": kc["client_secret"],
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            "code": code,
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"Kick token exchange failed ({resp.status_code}): {resp.text}")
    path = save_token("kick", resp.json())
    print(f"Kick token saved to {path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Authorize YouTube, Twitch, and/or Kick OAuth tokens.")
    parser.add_argument("platform", choices=["youtube", "twitch", "kick", "all"], help="Platform to authorize")
    parser.add_argument("--config", help="Path to config.json")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    targets = ["youtube", "twitch", "kick"] if args.platform == "all" else [args.platform]
    handlers = {"youtube": auth_youtube, "twitch": auth_twitch, "kick": auth_kick}

    for name in targets:
        if args.platform == "all" and not cfg.get(name, {}).get("enabled", False):
            print(f"Skipping {name} (enabled=false in config.json)")
            continue
        try:
            handlers[name](cfg)
        except Exception as exc:
            print(f"ERROR authorizing {name}: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
