"""Single-encoder OBS multistream fan-out manager.

Reuses OBS Studio's active primary streaming output encoders
(`obs_frontend_get_streaming_output()` -> video & audio encoder) to push the
EXACT SAME encoded stream simultaneously to additional RTMP/RTMPS targets
(e.g., Twitch, Kick, YouTube) — zero extra CPU/GPU encoding load.

Supported `multistream.mode` values in config.json:
  - "builtin":       Uses native libobs `rtmp_output` + `rtmp_custom` right
                     inside obs_auto_broadcast.py (no extra plugin needed).
  - "multi_rtmp_ws": Calls `sorayuki.multi_rtmp` WebSocket vendor requests
                     (`start_all` / `stop_all`) if you use obs-multi-rtmp.
  - "relay":         OBS pushes one stream to a relay (e.g., Restream / custom
                     NGINX-RTMP) while this tool only updates platform metadata.

IMPORTANT: In OBS Studio, all libobs calls in `MultiStreamManager` must run on
the OBS main thread (e.g., inside `obs_frontend_add_event_callback` handlers or
`obs.timer_add` callbacks).
"""

from __future__ import annotations

from typing import Any, Callable


def get_enabled_targets(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Return validated, enabled multistream targets with non-empty server and key."""
    ms_cfg = cfg.get("multistream", {})
    if not ms_cfg.get("enabled", False):
        return []
    targets: list[dict[str, Any]] = []
    for raw in ms_cfg.get("targets", []):
        if not raw.get("enabled", False):
            continue
        name = str(raw.get("name") or "target").strip()
        server = str(raw.get("server") or "").strip()
        stream_key = str(raw.get("stream_key") or "").strip()
        if not server or not stream_key:
            continue
        targets.append({"name": name, "server": server, "stream_key": stream_key})
    return targets


class MultiStreamManager:
    """Manages secondary libobs RTMP outputs sharing OBS's primary encoders."""

    def __init__(self, log_fn: Callable[[str, bool], None] | None = None) -> None:
        self._active_outputs: dict[str, tuple[Any, Any]] = {}  # name -> (output, service)
        self._log = log_fn or (lambda msg, is_err=False: None)

    @property
    def active_names(self) -> list[str]:
        return list(self._active_outputs.keys())

    def start_secondary_outputs(self, obs: Any, cfg: dict[str, Any]) -> list[str]:
        """Attach and start secondary RTMP outputs sharing OBS's active encoders."""
        ms_cfg = cfg.get("multistream", {})
        if not ms_cfg.get("enabled", False) or ms_cfg.get("mode", "builtin") != "builtin":
            return []

        targets = get_enabled_targets(cfg)
        if not targets:
            self._log("Multistream enabled (builtin), but no targets have both server and stream_key set.", False)
            return []

        if self._active_outputs:
            self._log("Stopping leftover secondary outputs before restarting...", False)
            self.stop_secondary_outputs(obs)

        main_output = obs.obs_frontend_get_streaming_output()
        if main_output is None:
            self._log("Could not obtain OBS primary streaming output; secondary targets not started.", True)
            return []

        try:
            video_enc = obs.obs_output_get_video_encoder(main_output)
            audio_enc = obs.obs_output_get_audio_encoder(main_output, 0)
            if video_enc is None or audio_enc is None:
                self._log("OBS primary encoders are not active yet; secondary targets skipped.", True)
                return []

            started: list[str] = []
            for target in targets:
                name = target["name"]
                server = target["server"]
                stream_key = target["stream_key"]

                service_settings = obs.obs_data_create()
                obs.obs_data_set_string(service_settings, "server", server)
                obs.obs_data_set_string(service_settings, "key", stream_key)
                service = obs.obs_service_create(
                    "rtmp_custom",
                    f"auto_broadcast_{name}_service",
                    service_settings,
                    None,
                )
                obs.obs_data_release(service_settings)

                output_settings = obs.obs_data_create()
                output = obs.obs_output_create(
                    "rtmp_output",
                    f"auto_broadcast_{name}_output",
                    output_settings,
                    None,
                )
                obs.obs_data_release(output_settings)

                if output is None or service is None:
                    if output is not None:
                        obs.obs_output_release(output)
                    if service is not None:
                        obs.obs_service_release(service)
                    self._log(f"Failed to create libobs output/service for target '{name}'.", True)
                    continue

                obs.obs_output_set_service(output, service)
                obs.obs_output_set_video_encoder(output, video_enc)
                obs.obs_output_set_audio_encoder(output, audio_enc, 0)

                ok = obs.obs_output_start(output)
                if ok:
                    self._active_outputs[name] = (output, service)
                    started.append(name)
                    self._log(f"Multistream target started (shared encoder): {name} -> {server}", False)
                else:
                    err = obs.obs_output_get_last_error(output) or "unknown error"
                    obs.obs_output_release(output)
                    obs.obs_service_release(service)
                    self._log(f"Multistream target '{name}' failed to start: {err}", True)

            return started
        finally:
            obs.obs_output_release(main_output)

    def stop_secondary_outputs(self, obs: Any) -> list[str]:
        """Stop and release all secondary RTMP outputs cleanly."""
        stopped: list[str] = []
        for name, (output, service) in list(self._active_outputs.items()):
            try:
                if obs.obs_output_active(output):
                    obs.obs_output_stop(output)
                obs.obs_output_release(output)
                obs.obs_service_release(service)
                stopped.append(name)
                self._log(f"Multistream target stopped: {name}", False)
            except Exception as exc:
                self._log(f"Error stopping multistream target '{name}': {exc}", True)
            finally:
                self._active_outputs.pop(name, None)
        return stopped
