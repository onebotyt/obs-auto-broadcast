"""Automated tests for OBS Auto-Broadcast core pipeline, platforms, and CLI."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import go_live
import obs_auto_broadcast
from core.config import save_token
from core.metadata_gen import render_styled_thumbnail
from core.orchestrator import (
    check_recent_antigravity_broadcast,
    create_and_update_broadcasts,
    get_staged_broadcast,
    mark_broadcast_consumed,
)
from core.platforms import kick, twitch, youtube


def _mock_response(status_code: int = 200, json_data: dict | None = None, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.ok = 200 <= status_code < 300
    resp.status_code = status_code
    resp.json.return_value = json_data or {}
    resp.text = text or json.dumps(json_data or {})
    return resp


class TestThumbnailAndMetadata(unittest.TestCase):
    def test_render_styled_thumbnail_1280x720_under_2mb(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "thumb.jpg"
            result = render_styled_thumbnail(
                title="INSANE Ranked Climb to Radiant Tonight!",
                output_path=out,
                category="Valorant",
            )
            self.assertTrue(result.exists())
            self.assertLessEqual(result.stat().st_size, 2 * 1024 * 1024)
            with Image.open(result) as img:
                self.assertEqual(img.size, (1280, 720))

    def test_youtube_prepare_thumbnail_resizes_webp_or_tall_image(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.webp"
            Image.new("RGB", (1000, 1400), (120, 45, 200)).save(src, format="WEBP")
            raw, mime = youtube.prepare_thumbnail_bytes(src)
            self.assertEqual(mime, "image/jpeg")
            self.assertLessEqual(len(raw), 2 * 1024 * 1024)

    def test_twitch_tag_sanitization(self) -> None:
        tags = ["Live Gaming", "valorant!", "VALORANT", "no-space_tag", "a" * 40] + [f"tag{i}" for i in range(12)]
        cleaned = twitch.sanitize_twitch_tags(tags)
        self.assertEqual(len(cleaned), 10)
        self.assertEqual(cleaned[0], "LiveGaming")
        self.assertEqual(cleaned[1], "valorant")
        self.assertEqual(cleaned[2], "nospacetag")
        self.assertEqual(len(cleaned[3]), 25)


class TestPlatformClients(unittest.TestCase):
    @patch("core.platforms.youtube.requests.post")
    @patch("core.platforms.youtube.requests.get")
    @patch("core.platforms.youtube.requests.put")
    def test_youtube_create_broadcast_with_token_refresh(
        self, mock_put: MagicMock, mock_get: MagicMock, mock_post: MagicMock
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "tokens"
            thumb = Path(tmp) / "thumb.jpg"
            render_styled_thumbnail("Test Stream", thumb, category="Gaming")
            # Expired token triggers refresh
            save_token(
                "youtube",
                {"access_token": "old", "refresh_token": "ref123", "expires_at": time.time() - 10},
                tokens_dir=tdir,
            )

            mock_post.side_effect = [
                _mock_response(200, {"access_token": "new_yt_tok", "expires_in": 3600}),  # refresh
                _mock_response(200, {"id": "bc_999"}),  # liveBroadcasts.insert
                _mock_response(200, {"id": "bc_999"}),  # liveBroadcasts.bind
                _mock_response(200, {"items": []}),  # thumbnails.set
            ]
            mock_get.return_value = _mock_response(
                200,
                {"items": [{"id": "stream_default", "snippet": {"isDefaultStream": True}}]},
            )
            mock_put.return_value = _mock_response(200, {"id": "bc_999"})

            res = youtube.create_broadcast(
                cfg={"client_id": "cid", "client_secret": "csec", "privacy_status": "unlisted", "category_id": "20"},
                title="Live Boss Fight!",
                description="Come hang out!",
                thumbnail_path=thumb,
                tags=["gaming", "live"],
                tokens_dir=tdir,
            )

            self.assertTrue(res["ok"])
            self.assertEqual(res["broadcast_id"], "bc_999")
            self.assertEqual(res["stream_id"], "stream_default")
            self.assertTrue(res["thumbnail_uploaded"])
            self.assertEqual(res["url"], "https://www.youtube.com/watch?v=bc_999")
            # Confirm refresh_token preserved
            saved = json.loads((tdir / "youtube.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["refresh_token"], "ref123")
            self.assertEqual(saved["access_token"], "new_yt_tok")

    @patch("core.platforms.twitch.requests.patch")
    @patch("core.platforms.twitch.requests.get")
    def test_twitch_update_channel(self, mock_get: MagicMock, mock_patch: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "tokens"
            save_token(
                "twitch",
                {"access_token": "tw_tok", "refresh_token": "tw_ref", "expires_at": time.time() + 3600},
                tokens_dir=tdir,
            )
            mock_get.side_effect = [
                _mock_response(200, {"data": [{"id": "42", "login": "coolstreamer"}]}),
                _mock_response(200, {"data": [{"id": "516575", "name": "VALORANT"}]}),
            ]
            mock_patch.return_value = _mock_response(204)

            res = twitch.update_channel(
                cfg={"client_id": "cid", "client_secret": "csec"},
                title="Radiant Grind!",
                category="Valorant",
                tags=["fps game", "ranked"],
                language="en",
                tokens_dir=tdir,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["category"], "VALORANT")
            self.assertEqual(res["url"], "https://www.twitch.tv/coolstreamer")
            patch_body = mock_patch.call_args.kwargs["json"]
            self.assertEqual(patch_body["game_id"], "516575")
            self.assertEqual(patch_body["tags"], ["fpsgame", "ranked"])

    @patch("core.platforms.kick.requests.patch")
    @patch("core.platforms.kick.requests.get")
    def test_kick_update_channel_uses_v2_categories(self, mock_get: MagicMock, mock_patch: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / "tokens"
            save_token(
                "kick",
                {"access_token": "kk_tok", "refresh_token": "kk_ref", "expires_at": time.time() + 3600},
                tokens_dir=tdir,
            )
            mock_get.side_effect = [
                _mock_response(200, {"data": [{"id": 101, "name": "Rust"}]}),
                _mock_response(200, {"data": [{"slug": "coolstreamer"}]}),
            ]
            mock_patch.return_value = _mock_response(204)

            res = kick.update_channel(
                cfg={"client_id": "cid", "client_secret": "csec"},
                title="Wipe Day Survival!",
                category="Rust",
                tags=["survival", "multiplayer"],
                tokens_dir=tdir,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["url"], "https://kick.com/coolstreamer")
            self.assertIn("/public/v2/categories", mock_get.call_args_list[0].args[0])
            self.assertIn("/public/v1/channels", mock_patch.call_args.args[0])
            self.assertEqual(mock_patch.call_args.kwargs["json"]["category_id"], 101)


class TestOrchestratorAndDedup(unittest.TestCase):
    @patch("core.orchestrator.kick.update_channel")
    @patch("core.orchestrator.twitch.update_channel")
    @patch("core.orchestrator.youtube.create_broadcast")
    def test_partial_failure_isolation_and_dedup(
        self, mock_yt: MagicMock, mock_tw: MagicMock, mock_kk: MagicMock
    ) -> None:
        mock_yt.return_value = {"platform": "youtube", "ok": True, "url": "https://youtube.com/watch?v=1"}
        mock_tw.return_value = {"platform": "twitch", "ok": True, "url": "https://twitch.tv/test"}
        mock_kk.side_effect = RuntimeError("Kick 500 error")

        cfg = {
            "defaults": {"category": "Rust", "tags": ["live"], "language": "en"},
            "youtube": {"enabled": True},
            "twitch": {"enabled": True},
            "kick": {"enabled": True},
        }
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "active_broadcast.json"
            res = create_and_update_broadcasts(
                cfg=cfg,
                title="Test Multi-Stream",
                description="Going live everywhere!",
                source="antigravity",
                state_file=state_file,
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res["platforms"]["youtube"]["ok"])
            self.assertTrue(res["platforms"]["twitch"]["ok"])
            self.assertFalse(res["platforms"]["kick"]["ok"])
            self.assertIn("kick", res["errors"])

            # Verify deduplication sees fresh unconsumed Antigravity broadcast
            recent = check_recent_antigravity_broadcast(window_seconds=180, state_file=state_file)
            self.assertIsNotNone(recent)
            assert recent is not None
            mark_broadcast_consumed(recent, state_file=state_file)
            self.assertIsNone(check_recent_antigravity_broadcast(window_seconds=180, state_file=state_file))

    def test_staged_payload_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "active_broadcast.json"
            state_file.write_text(
                json.dumps({"source": "staged", "consumed": False, "title": "Staged Stream"}),
                encoding="utf-8",
            )
            staged = get_staged_broadcast(state_file=state_file)
            self.assertIsNotNone(staged)
            assert staged is not None
            self.assertEqual(staged["title"], "Staged Stream")
            mark_broadcast_consumed(staged, state_file=state_file)
            self.assertIsNone(get_staged_broadcast(state_file=state_file))

    def test_obs_script_exposes_hooks(self) -> None:
        for hook in (
            "script_description",
            "script_defaults",
            "script_properties",
            "script_update",
            "script_load",
            "script_unload",
        ):
            self.assertTrue(callable(getattr(obs_auto_broadcast, hook)))
        self.assertIn("OBS Auto-Broadcast", obs_auto_broadcast.script_description())

    def test_go_live_cli_dry_run(self) -> None:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = go_live.main(
                [
                    "--topic",
                    "Elden Ring Night",
                    "--auto-metadata",
                    "--platforms",
                    "youtube,twitch,kick",
                    "--dry-run",
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertTrue(data["dry_run"])
        self.assertEqual(set(data["platforms"].keys()), {"youtube", "twitch", "kick"})
        self.assertTrue(Path(data["thumbnail_path"]).exists())
        self.assertIn("multistream", data)


class TestMultiStream(unittest.TestCase):
    def test_builtin_shared_encoder_start_stop_and_release(self) -> None:
        from core.obs_multistream import MultiStreamManager

        fake_obs = MagicMock()
        main_out = object()
        video_enc = object()
        audio_enc = object()
        fake_obs.obs_frontend_get_streaming_output.return_value = main_out
        fake_obs.obs_output_get_video_encoder.return_value = video_enc
        fake_obs.obs_output_get_audio_encoder.return_value = audio_enc
        fake_obs.obs_service_create.side_effect = ["svc_tw", "svc_kk"]
        fake_obs.obs_output_create.side_effect = ["out_tw", "out_kk"]
        fake_obs.obs_output_start.side_effect = [True, False]  # twitch ok, kick fails
        fake_obs.obs_output_get_last_error.return_value = "connect failed"
        fake_obs.obs_output_active.return_value = True

        cfg = {
            "multistream": {
                "enabled": True,
                "mode": "builtin",
                "targets": [
                    {"name": "twitch", "enabled": True, "server": "rtmp://live.twitch.tv/app", "stream_key": "live_123"},
                    {"name": "kick", "enabled": True, "server": "rtmps://kick.example/app", "stream_key": "kk_456"},
                    {"name": "skip_empty", "enabled": True, "server": "", "stream_key": ""},
                    {"name": "skip_disabled", "enabled": False, "server": "rtmp://x", "stream_key": "y"},
                ],
            }
        }

        logs: list[tuple[str, bool]] = []
        mgr = MultiStreamManager(log_fn=lambda msg, err=False: logs.append((msg, err)))
        started = mgr.start_secondary_outputs(fake_obs, cfg)

        self.assertEqual(started, ["twitch"])
        self.assertEqual(mgr.active_names, ["twitch"])
        # Shared primary encoders bound to secondary outputs
        fake_obs.obs_output_set_video_encoder.assert_any_call("out_tw", video_enc)
        fake_obs.obs_output_set_audio_encoder.assert_any_call("out_tw", audio_enc, 0)
        # Main output ref released + failed kick output/service released immediately
        fake_obs.obs_output_release.assert_any_call(main_out)
        fake_obs.obs_output_release.assert_any_call("out_kk")
        fake_obs.obs_service_release.assert_any_call("svc_kk")
        # Both obs_data objects released for each attempted target (2 targets * 2 data objs)
        self.assertEqual(fake_obs.obs_data_release.call_count, 4)

        stopped = mgr.stop_secondary_outputs(fake_obs)
        self.assertEqual(stopped, ["twitch"])
        self.assertEqual(mgr.active_names, [])
        fake_obs.obs_output_stop.assert_called_once_with("out_tw")
        fake_obs.obs_output_release.assert_any_call("out_tw")
        fake_obs.obs_service_release.assert_any_call("svc_tw")

    @patch("core.obs_control._connect")
    def test_multi_rtmp_websocket_vendor_calls(self, mock_connect: MagicMock) -> None:
        from core.obs_control import multi_rtmp_start_all, multi_rtmp_stop_all

        client = MagicMock()
        client.call_vendor_request.return_value = MagicMock(response_data={"status": "ok"})
        mock_connect.return_value = client

        res_start = multi_rtmp_start_all({"host": "127.0.0.1", "port": 4455, "password": "pw"})
        res_stop = multi_rtmp_stop_all({"host": "127.0.0.1", "port": 4455, "password": "pw"})

        self.assertEqual(res_start["action"], "start_all")
        self.assertEqual(res_stop["action"], "stop_all")
        client.call_vendor_request.assert_any_call(
            vendor_name="sorayuki.multi_rtmp", request_type="start_all", request_data={}
        )
        client.call_vendor_request.assert_any_call(
            vendor_name="sorayuki.multi_rtmp", request_type="stop_all", request_data={}
        )


if __name__ == "__main__":
    unittest.main()
