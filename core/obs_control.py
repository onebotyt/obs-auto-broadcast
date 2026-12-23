"""OBS WebSocket v5 controller (built into OBS Studio 28+)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _connect(obs_cfg: dict[str, Any]) -> Any:
    import obsws_python as obs

    return obs.ReqClient(
        host=obs_cfg.get("host", "127.0.0.1"),
        port=int(obs_cfg.get("port", 4455)),
        password=obs_cfg.get("password", ""),
        timeout=8,
    )


def get_stream_status(obs_cfg: dict[str, Any]) -> dict[str, Any]:
    """Return current OBS stream status and active scene name."""
    client = _connect(obs_cfg)
    status = client.get_stream_status()
    scene = client.get_current_program_scene()
    return {
        "streaming": bool(status.output_active),
        "reconnecting": bool(status.output_reconnecting),
        "timecode": status.output_timecode,
        "current_scene": scene.current_program_scene_name,
    }


def save_scene_screenshot(obs_cfg: dict[str, Any], output_path: str | Path) -> Path:
    """Capture the current OBS program scene as a 1280x720 JPEG."""
    client = _connect(obs_cfg)
    scene = client.get_current_program_scene().current_program_scene_name
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    client.save_source_screenshot(
        name=scene,
        img_format="jpg",
        file_path=str(out),
        width=1280,
        height=720,
        quality=88,
    )
    return out


def start_stream(obs_cfg: dict[str, Any]) -> dict[str, Any]:
    """Trigger Start Streaming in OBS if not already streaming."""
    client = _connect(obs_cfg)
    status = client.get_stream_status()
    if status.output_active:
        return {"started": False, "already_streaming": True}
    client.start_stream()
    return {"started": True, "already_streaming": False}


def stop_stream(obs_cfg: dict[str, Any]) -> dict[str, Any]:
    """Trigger Stop Streaming in OBS if currently streaming."""
    client = _connect(obs_cfg)
    status = client.get_stream_status()
    if not status.output_active:
        return {"stopped": False, "already_stopped": True}
    client.stop_stream()
    return {"stopped": True, "already_stopped": False}


def multi_rtmp_start_all(obs_cfg: dict[str, Any], vendor_name: str = "sorayuki.multi_rtmp") -> dict[str, Any]:
    """Start all configured targets in obs-multi-rtmp (WebSocket-enabled build)."""
    client = _connect(obs_cfg)
    resp = client.call_vendor_request(vendor_name=vendor_name, request_type="start_all", request_data={})
    return {"vendor": vendor_name, "action": "start_all", "response": getattr(resp, "response_data", None)}


def multi_rtmp_stop_all(obs_cfg: dict[str, Any], vendor_name: str = "sorayuki.multi_rtmp") -> dict[str, Any]:
    """Stop all active targets in obs-multi-rtmp (WebSocket-enabled build)."""
    client = _connect(obs_cfg)
    resp = client.call_vendor_request(vendor_name=vendor_name, request_type="stop_all", request_data={})
    return {"vendor": vendor_name, "action": "stop_all", "response": getattr(resp, "response_data", None)}
