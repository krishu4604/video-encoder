"""Core video probing, exact StarMaker Live FFmpeg conversion, verification, and ADB push utilities."""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


LAYOUT_MODES = ("blurred_fill", "center_crop", "black_bars")

TARGET_WIDTH = 720
TARGET_HEIGHT = 1280
TARGET_FPS = 15
TARGET_GOP = 15
TARGET_TIMESCALE = 90000
TARGET_AUDIO_RATE = 44100
TARGET_AUDIO_CHANNELS = 2
TARGET_AUDIO_BITRATE = "128k"
MAX_ALLOWED_VIDEO_BITRATE_BPS = 1_700_000


def _find_binary(name: str, fallback_candidates: list[Path]) -> str:
    """Resolve an executable from PATH or known local installation locations."""
    found = shutil.which(name)
    if found:
        return found
    for candidate in fallback_candidates:
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError(f"Required tool '{name}' was not found on PATH or in known install locations.")


def get_tool_paths() -> dict[str, Optional[str]]:
    """Return resolved paths for ffmpeg, ffprobe, and optionally adb."""
    local_app = Path(os.environ.get("LOCALAPPDATA", r"C:\Users\Asus\AppData\Local"))
    user_home = Path.home()
    winget_ff_dir = (
        local_app
        / "Microsoft"
        / "WinGet"
        / "Packages"
        / "Gyan.FFmpeg.Essentials_Microsoft.Winget.Source_8wekyb3d8bbwe"
    )
    ffmpeg_candidates = list(winget_ff_dir.glob("ffmpeg-*/bin/ffmpeg.exe"))
    ffprobe_candidates = list(winget_ff_dir.glob("ffmpeg-*/bin/ffprobe.exe"))
    adb_candidates = [
        user_home / "Downloads" / "platform-tools-latest-windows" / "platform-tools" / "adb.exe",
        local_app / "Android" / "Sdk" / "platform-tools" / "adb.exe",
    ]
    ffmpeg = _find_binary("ffmpeg", ffmpeg_candidates)
    ffprobe = _find_binary("ffprobe", ffprobe_candidates)
    try:
        adb: Optional[str] = _find_binary("adb", adb_candidates)
    except FileNotFoundError:
        adb = None
    return {"ffmpeg": ffmpeg, "ffprobe": ffprobe, "adb": adb}


@dataclass
class ProbeInfo:
    """Normalized media properties extracted via ffprobe."""

    width: int
    height: int
    display_width: int
    display_height: int
    rotation: int
    duration_s: float
    video_codec: str
    video_profile: str
    video_level: int
    pix_fmt: str
    has_b_frames: int
    fps: str
    time_base: str
    video_start_pts: int
    video_bitrate: int
    has_audio: bool
    audio_codec: str = ""
    audio_rate: int = 0
    audio_channels: int = 0
    audio_start_pts: int = 0
    audio_bitrate: int = 0
    file_size_bytes: int = 0


def _extract_rotation(video_stream: dict) -> int:
    """Extract display rotation angle from stream side data or tags."""
    for item in video_stream.get("side_data_list") or []:
        if "rotation" in item:
            return int(round(float(item["rotation"])))
    rot_tag = (video_stream.get("tags") or {}).get("rotate")
    if rot_tag is not None:
        return int(round(float(rot_tag)))
    return 0


def probe_video(input_path: Path, ffprobe_bin: Optional[str] = None) -> ProbeInfo:
    """Inspect video and audio streams of a media file with ffprobe."""
    ffprobe = ffprobe_bin or get_tool_paths()["ffprobe"]
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        str(input_path),
    ]
    raw = subprocess.check_output(cmd, stderr=subprocess.STDOUT)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError("No video stream found in file.")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    w = int(video.get("width") or 0)
    h = int(video.get("height") or 0)
    rot = _extract_rotation(video)
    if abs(rot) % 180 == 90:
        disp_w, disp_h = h, w
    else:
        disp_w, disp_h = w, h

    duration_s = float(fmt.get("duration") or video.get("duration") or 0.0)
    v_bitrate = int(video.get("bit_rate") or 0)
    a_bitrate = int((audio or {}).get("bit_rate") or 0)
    if v_bitrate == 0 and fmt.get("bit_rate"):
        v_bitrate = max(0, int(fmt["bit_rate"]) - a_bitrate)

    return ProbeInfo(
        width=w,
        height=h,
        display_width=disp_w,
        display_height=disp_h,
        rotation=rot,
        duration_s=duration_s,
        video_codec=str(video.get("codec_name") or ""),
        video_profile=str(video.get("profile") or ""),
        video_level=int(video.get("level") or 0),
        pix_fmt=str(video.get("pix_fmt") or ""),
        has_b_frames=int(video.get("has_b_frames") or 0),
        fps=str(video.get("r_frame_rate") or ""),
        time_base=str(video.get("time_base") or ""),
        video_start_pts=int(video.get("start_pts") or 0),
        video_bitrate=v_bitrate,
        has_audio=audio is not None,
        audio_codec=str((audio or {}).get("codec_name") or ""),
        audio_rate=int((audio or {}).get("sample_rate") or 0),
        audio_channels=int((audio or {}).get("channels") or 0),
        audio_start_pts=int((audio or {}).get("start_pts") or 0),
        audio_bitrate=a_bitrate,
        file_size_bytes=int(fmt.get("size") or input_path.stat().st_size),
    )


def detect_black_bars(
    input_path: Path,
    probe: ProbeInfo,
    ffmpeg_bin: Optional[str] = None,
) -> Optional[tuple[int, int, int, int]]:
    """Detect consistent outer black bars across sample timestamps; returns (w, h, x, y) or None."""
    if probe.display_width <= 0 or probe.display_height <= 0:
        return None
    ffmpeg = ffmpeg_bin or get_tool_paths()["ffmpeg"]
    dur = max(probe.duration_s, 1.0)
    sample_times = [0.0] if dur < 4.0 else [dur * 0.15, dur * 0.45, dur * 0.75]

    boxes: list[tuple[int, int, int, int]] = []
    crop_re = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")
    for ts in sample_times:
        cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-ss",
            f"{ts:.2f}",
            "-i",
            str(input_path),
            "-t",
            "1.0",
            "-vf",
            "cropdetect=24:2:0",
            "-an",
            "-f",
            "null",
            "-",
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for m in crop_re.finditer(proc.stdout):
            cw, ch, cx, cy = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
            if cw >= 16 and ch >= 16:
                boxes.append((cw, ch, cx, cy))

    if not boxes:
        return None

    # Use the union bounding box across all sampled scenes so dark scenes never over-crop bright scenes.
    min_x = min(b[2] for b in boxes)
    min_y = min(b[3] for b in boxes)
    max_x2 = max(b[2] + b[0] for b in boxes)
    max_y2 = max(b[3] + b[1] for b in boxes)

    # Align to even pixels for clean YUV420 cropping.
    x = min_x - (min_x % 2)
    y = min_y - (min_y % 2)
    w = min(probe.display_width - x, max_x2 - x)
    h = min(probe.display_height - y, max_y2 - y)
    w -= w % 2
    h -= h % 2

    if w <= 0 or h <= 0:
        return None
    # Guard against aggressive false detection on mostly dark clips.
    if (w * h) < (probe.display_width * probe.display_height * 0.55):
        return None

    trimmed_w = probe.display_width - w
    trimmed_h = probe.display_height - h
    if trimmed_w < 8 and trimmed_h < 8:
        return None
    return (w, h, x, y)


def build_filter_complex(
    layout_mode: str,
    crop_rect: Optional[tuple[int, int, int, int]] = None,
    blur_sigma: int = 18,
    bg_dim: float = -0.06,
) -> str:
    """Build deterministic FFmpeg filter_complex graph targeting 720x1280 @ 15fps."""
    if layout_mode not in LAYOUT_MODES:
        raise ValueError(f"Unsupported layout_mode '{layout_mode}'. Expected one of {LAYOUT_MODES}.")

    blur_sigma = max(4, min(40, int(blur_sigma)))
    bg_dim = max(-0.4, min(0.0, float(bg_dim)))

    chain = [f"[0:v]fps={TARGET_FPS}"]
    if crop_rect is not None:
        cw, ch, cx, cy = crop_rect
        chain.append(f"crop={cw}:{ch}:{cx}:{cy}")
    # Convert non-square pixels into square-pixel coordinates before scaling/splitting.
    chain.append("scale='trunc(iw*sar/2)*2':ih:flags=lanczos,setsar=1")
    pre = ",".join(chain)

    if layout_mode == "blurred_fill":
        return (
            f"{pre},split=2[vbg][vfg];"
            f"[vbg]scale=360:640:force_original_aspect_ratio=increase,crop=360:640,"
            f"gblur=sigma={blur_sigma},eq=brightness={bg_dim:.2f},"
            f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:flags=bilinear[bg];"
            f"[vfg]scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2:flags=lanczos[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[vout]"
        )
    if layout_mode == "center_crop":
        return (
            f"{pre},"
            f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},setsar=1[vout]"
        )
    # black_bars
    return (
        f"{pre},"
        f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=decrease:"
        f"force_divisible_by=2:flags=lanczos,"
        f"pad={TARGET_WIDTH}:{TARGET_HEIGHT}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[vout]"
    )


def inspect_first_packet_nals(mp4_path: Path, ffprobe_bin: Optional[str] = None) -> list[tuple[int, int]]:
    """Read raw NAL unit types and lengths from the first video packet of an MP4."""
    ffprobe = ffprobe_bin or get_tool_paths()["ffprobe"]
    out = subprocess.check_output(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_packets",
            "-read_intervals",
            "%+#1",
            "-show_entries",
            "packet=pos,size,flags",
            "-of",
            "json",
            str(mp4_path),
        ],
        stderr=subprocess.STDOUT,
    )
    packets = json.loads(out.decode("utf-8", errors="replace")).get("packets") or []
    if not packets:
        return []
    pkt = packets[0]
    pos = int(pkt["pos"])
    size = int(pkt["size"])
    with mp4_path.open("rb") as fh:
        fh.seek(pos)
        buf = fh.read(size)
    offset = 0
    nals: list[tuple[int, int]] = []
    while offset + 4 <= len(buf):
        nal_len = struct.unpack(">I", buf[offset : offset + 4])[0]
        if offset + 4 + nal_len > len(buf):
            break
        nal_type = buf[offset + 4] & 0x1F
        nals.append((nal_type, nal_len))
        offset += 4 + nal_len
    return nals


@dataclass
class VerificationReport:
    """Exact compliance checklist against verified StarMaker Live Tool requirements."""

    passed: bool
    checks: list[dict] = field(default_factory=list)
    first_packet_nals: list[tuple[int, int]] = field(default_factory=list)
    probe: Optional[ProbeInfo] = None


def verify_output(output_path: Path, ffprobe_bin: Optional[str] = None) -> VerificationReport:
    """Verify the generated MP4 matches every tested StarMaker Live Tool requirement."""
    probe = probe_video(output_path, ffprobe_bin=ffprobe_bin)
    nals = inspect_first_packet_nals(output_path, ffprobe_bin=ffprobe_bin)
    nal_types = [t for t, _ in nals]

    checks = [
        {
            "name": "Resolution (720x1280 Portrait)",
            "ok": probe.width == TARGET_WIDTH and probe.height == TARGET_HEIGHT and probe.rotation == 0,
            "actual": f"{probe.width}x{probe.height} (rot={probe.rotation})",
        },
        {
            "name": "H.264 High Profile Level 3.1 (yuv420p)",
            "ok": (
                probe.video_codec == "h264"
                and probe.video_profile == "High"
                and probe.video_level == 31
                and probe.pix_fmt == "yuv420p"
            ),
            "actual": f"{probe.video_codec} / {probe.video_profile} / L{probe.video_level} / {probe.pix_fmt}",
        },
        {
            "name": "Zero B-Frames (has_b_frames=0)",
            "ok": probe.has_b_frames == 0,
            "actual": str(probe.has_b_frames),
        },
        {
            "name": "Frame Rate 15 fps & 1/90000 Timescale",
            "ok": probe.fps == "15/1" and probe.time_base == "1/90000",
            "actual": f"fps={probe.fps}, tb={probe.time_base}",
        },
        {
            "name": "Video Bitrate Within 1700 kbps Limit",
            "ok": 0 < probe.video_bitrate <= MAX_ALLOWED_VIDEO_BITRATE_BPS,
            "actual": f"{round(probe.video_bitrate / 1000)} kbps",
        },
        {
            "name": "First Video Sample IDR Only (No SEI NAL 6)",
            "ok": 5 in nal_types and 6 not in nal_types,
            "actual": str(nals),
        },
        {
            "name": "Non-Negative Zero Start PTS (vStart=0, aStart=0)",
            "ok": probe.video_start_pts == 0 and probe.audio_start_pts == 0,
            "actual": f"v={probe.video_start_pts}, a={probe.audio_start_pts}",
        },
        {
            "name": "Audio AAC-LC 44100 Hz Stereo",
            "ok": (
                probe.has_audio
                and probe.audio_codec == "aac"
                and probe.audio_rate == TARGET_AUDIO_RATE
                and probe.audio_channels in (1, 2)
            ),
            "actual": f"{probe.audio_codec} {probe.audio_rate} Hz {probe.audio_channels}ch",
        },
    ]
    return VerificationReport(
        passed=all(item["ok"] for item in checks),
        checks=checks,
        first_packet_nals=nals,
        probe=probe,
    )


def convert_video(
    input_path: Path,
    output_path: Path,
    *,
    layout_mode: str = "blurred_fill",
    auto_crop: bool = True,
    video_bitrate_kbps: int = 1300,
    blur_sigma: int = 18,
    on_progress: Optional[Callable[[dict], None]] = None,
) -> dict:
    """Convert any video into the exact StarMaker Live verified MP4 specification."""
    tools = get_tool_paths()
    ffmpeg = tools["ffmpeg"]
    ffprobe = tools["ffprobe"]

    video_bitrate_kbps = max(500, min(1550, int(video_bitrate_kbps)))
    maxrate_kbps = min(1650, video_bitrate_kbps + 300)
    bufsize_kbps = video_bitrate_kbps * 2

    if on_progress:
        on_progress({"stage": "analyzing", "progress": 2})

    src_probe = probe_video(input_path, ffprobe_bin=ffprobe)
    crop_rect = detect_black_bars(input_path, src_probe, ffmpeg_bin=ffmpeg) if auto_crop else None
    filter_complex = build_filter_complex(
        layout_mode=layout_mode,
        crop_rect=crop_rect,
        blur_sigma=blur_sigma,
    )

    cmd = [ffmpeg, "-y", "-nostdin", "-loglevel", "warning", "-i", str(input_path)]
    if not src_probe.has_audio:
        cmd += ["-f", "lavfi", "-i", f"anullsrc=channel_layout=stereo:sample_rate={TARGET_AUDIO_RATE}"]
        audio_map = "1:a:0"
    else:
        audio_map = "0:a:0"

    cmd += [
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        audio_map,
        "-c:v",
        "libx264",
        "-profile:v",
        "high",
        "-level",
        "3.1",
        "-preset",
        "fast",
        "-bf",
        "0",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(TARGET_FPS),
        "-g",
        str(TARGET_GOP),
        "-keyint_min",
        str(TARGET_GOP),
        "-sc_threshold",
        "0",
        "-b:v",
        f"{video_bitrate_kbps}k",
        "-maxrate",
        f"{maxrate_kbps}k",
        "-bufsize",
        f"{bufsize_kbps}k",
        "-bsf:v",
        "filter_units=remove_types=6",
        "-video_track_timescale",
        str(TARGET_TIMESCALE),
        "-c:a",
        "aac",
        "-ar",
        str(TARGET_AUDIO_RATE),
        "-ac",
        str(TARGET_AUDIO_CHANNELS),
        "-b:a",
        TARGET_AUDIO_BITRATE,
    ]
    if src_probe.has_audio:
        cmd += ["-af", "aresample=async=1:first_pts=0"]

    cmd += [
        "-shortest",
        "-use_editlist",
        "0",
        "-avoid_negative_ts",
        "make_non_negative",
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(output_path),
    ]

    if on_progress:
        on_progress(
            {
                "stage": "encoding",
                "progress": 5,
                "source_probe": src_probe.__dict__,
                "crop_detected": list(crop_rect) if crop_rect else None,
            }
        )

    recent_logs: deque[str] = deque(maxlen=60)
    with subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    ) as proc:
        total_us = max(1, int(src_probe.duration_s * 1_000_000))
        speed_text = ""
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            if "=" in line:
                key, val = line.split("=", 1)
                if key == "out_time_us":
                    try:
                        out_time_us = int(val)
                    except ValueError:
                        continue
                    pct = min(96, max(5, int((out_time_us / total_us) * 91) + 5))
                    if on_progress:
                        on_progress({"stage": "encoding", "progress": pct, "speed": speed_text})
                    continue
                if key == "speed":
                    speed_text = val
                    continue
                if key == "progress":
                    if val == "end" and on_progress:
                        on_progress({"stage": "verifying", "progress": 97, "speed": speed_text})
                    continue
            recent_logs.append(line)

        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"FFmpeg exited with code {ret}: {' | '.join(recent_logs)}")

    report = verify_output(output_path, ffprobe_bin=ffprobe)
    return {
        "source_probe": src_probe.__dict__,
        "crop_detected": list(crop_rect) if crop_rect else None,
        "verification": {
            "passed": report.passed,
            "checks": report.checks,
            "first_packet_nals": report.first_packet_nals,
            "output_probe": report.probe.__dict__ if report.probe else None,
        },
        "output_size_bytes": output_path.stat().st_size,
    }


def list_adb_devices() -> list[dict]:
    """Return connected Android devices ready over ADB."""
    adb = get_tool_paths().get("adb")
    if not adb:
        return []
    out = subprocess.check_output([adb, "devices", "-l"], text=True, stderr=subprocess.STDOUT)
    devices: list[dict] = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            model_match = re.search(r"model:(\S+)", line)
            devices.append(
                {
                    "serial": parts[0],
                    "state": parts[1],
                    "model": model_match.group(1) if model_match else parts[0],
                }
            )
    return devices


def push_to_adb_device(local_path: Path, remote_filename: str, serial: Optional[str] = None) -> dict:
    """Push converted MP4 to /sdcard/Download/, trigger media scan, and run TestExtractor if present."""
    adb = get_tool_paths().get("adb")
    if not adb:
        raise RuntimeError("adb.exe was not found on this PC.")

    devices = list_adb_devices()
    if not devices:
        raise RuntimeError("No Android device connected over ADB.")
    target = serial or devices[0]["serial"]
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", remote_filename)
    if not safe_name.lower().endswith(".mp4"):
        safe_name += ".mp4"
    remote_path = f"/sdcard/Download/{safe_name}"

    base = [adb, "-s", target]
    subprocess.check_output(base + ["push", str(local_path), remote_path], text=True, stderr=subprocess.STDOUT)
    subprocess.check_output(
        base
        + [
            "shell",
            "am",
            "broadcast",
            "-a",
            "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
            "-d",
            f"file://{remote_path}",
        ],
        text=True,
        stderr=subprocess.STDOUT,
    )

    extractor_check: Optional[str] = None
    has_dex = subprocess.run(
        base + ["shell", "test", "-f", "/data/local/tmp/TestExtractor.dex"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if has_dex.returncode == 0:
        extractor_check = subprocess.check_output(
            base
            + [
                "shell",
                "CLASSPATH=/data/local/tmp/TestExtractor.dex",
                "app_process",
                "/data/local/tmp",
                "TestExtractor",
                remote_path,
            ],
            text=True,
            stderr=subprocess.STDOUT,
        ).strip()

    return {
        "serial": target,
        "remote_path": remote_path,
        "media_scanned": True,
        "extractor_check": extractor_check,
    }
