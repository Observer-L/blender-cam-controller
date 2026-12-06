"""Zero-cost iPhone Safari Virtual Camera Controller + Live Viewfinder for Blender 5.3+.

Features:
- Self-signed HTTPS server (required for iOS Safari DeviceOrientation / Gyroscope permission)
- Zero external Python/pip dependencies (uses Blender's built-in numpy + zlib + macOS openssl)
- Live 3D Viewport camera preview streamed to iPhone Safari as a cinema viewfinder background
- Dual virtual thumbsticks (dolly/truck + touch pan/tilt), vertical pedestal, focal length zoom
- iOS Gyroscope 3DoF orientation streaming with Z-up quaternion alignment & recenter
- One-tap keyframe recording directly into Blender's active camera timeline
- Blender 3D Viewport N-Panel ("iPhone 运镜") + auto-start when launched with `--python`

Usage:
    /Applications/Blender.app/Contents/MacOS/Blender scene/japanese_kitchen_whitebox.blend --python iphone_vcam_controller.py
"""

bl_info = {
    "name": "iPhone Safari Virtual Camera",
    "author": "Antigravity",
    "version": (1, 1, 0),
    "blender": (5, 0, 0),
    "location": "View3D > Sidebar (N) > iPhone 运镜",
    "description": "Use iPhone Safari gyroscope, virtual joysticks & live viewfinder over Wi-Fi to control Blender cameras for free",
    "category": "Camera",
}

import http.server
import json
import math
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path

import bpy
import gpu
import numpy as np
from mathutils import Euler, Quaternion, Vector


ADDON_DIR = Path(__file__).resolve().parent
CERT_DIR = ADDON_DIR / "certs"
DEFAULT_PORT = 8443

PREVIEW_QUALITIES = {
    "LOW": (384, 216),
    "MED": (512, 288),
    "HIGH": (640, 360),
}


# ---------------------------------------------------------------------------
# Thread-safe shared bridge state (written by HTTP thread, consumed by timer)
# ---------------------------------------------------------------------------
_STATE_LOCK = threading.Lock()
_SHARED = {
    "server": None,
    "thread": None,
    "encoder_thread": None,
    "running": False,
    "port": DEFAULT_PORT,
    "lan_ip": "127.0.0.1",
    "last_client_ts": 0.0,
    "last_frame_req_ts": 0.0,
    # Encoded live preview frame
    "latest_png": b"",
    "latest_png_seq": 0,
    # Control inputs from iPhone Safari
    "move_x": 0.0,       # -1..1 (truck left/right)
    "move_y": 0.0,       # -1..1 (dolly back/forward)
    "move_z": 0.0,       # -1..1 (pedestal down/up)
    "look_x": 0.0,       # -1..1 (touch yaw)
    "look_y": 0.0,       # -1..1 (touch pitch)
    "gyro_enabled": False,
    "gyro_quat": None,   # [w, x, y, z] in W3C Z-up Earth frame
    "target_lens": None,
    "pending_actions": [],
    # Snapshot updated by main thread for /api/info & /api/state
    "snapshot": {
        "cameras": [],
        "activeCamera": "",
        "lens": 21.5,
        "recording": False,
        "frame": 1,
        "previewEnabled": True,
        "previewQuality": "MED",
    },
}

_RUNTIME = {
    "timer_registered": False,
    "last_tick_ts": None,
    "last_key_ts": 0.0,
    "last_frame": None,
    "recording": False,
    "cam_name": "",
    "base_transforms": {},  # cam_name -> (location.copy(), rotation_euler.copy(), lens)
    "live_loc": None,
    "live_lens": None,
    "gyro_phone_zero": None,
    "gyro_cam_base": None,
    "gyro_align_z": Quaternion((1.0, 0.0, 0.0, 0.0)),
    "smoothed_quat": None,
    "vel": Vector((0.0, 0.0, 0.0)),
    "ang_vel": Vector((0.0, 0.0)),
}

_CAPTURE = {
    "draw_handle": None,
    "offscreen": None,
    "offscreen_size": (0, 0),
    "in_draw": False,
    "last_cap_ts": 0.0,
    "last_tag_ts": 0.0,
}

_ENCODE_LOCK = threading.Lock()
_ENCODE_EVENT = threading.Event()
_ENCODE_SLOT = {"data": None}


# ---------------------------------------------------------------------------
# Pure numpy + zlib fast PNG encoder (background thread)
# ---------------------------------------------------------------------------
def _png_chunk(chunk_type, data):
    chunk = chunk_type + data
    return struct.pack(">I", len(data)) + chunk + struct.pack(">I", zlib.crc32(chunk) & 0xFFFFFFFF)


def _encode_png_from_buffer(raw_arr, width, height):
    """Encode an RGBA/RGB bottom-up numpy buffer into valid PNG bytes."""
    arr = np.asarray(raw_arr)
    if arr.dtype != np.uint8:
        arr = (np.clip(arr, 0.0, 1.0) * 255.0).astype(np.uint8)
    arr = arr.reshape((height, width, -1))
    # Flip vertically (GPU bottom-up -> PNG top-down) and keep RGB
    rgb = np.ascontiguousarray(arr[::-1, :, :3])
    scanlines = np.concatenate(
        [np.zeros((height, 1), dtype=np.uint8), rgb.reshape((height, width * 3))],
        axis=1,
    ).tobytes()
    compressed = zlib.compress(scanlines, level=1)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _submit_frame_for_encode(raw_arr, width, height):
    """Queue the latest raw frame for background PNG encoding (drops stale frames)."""
    with _ENCODE_LOCK:
        _ENCODE_SLOT["data"] = (raw_arr, width, height)
    _ENCODE_EVENT.set()


def _encoder_loop():
    """Daemon thread encoding captured GPU buffers into PNG without blocking Blender UI."""
    while True:
        _ENCODE_EVENT.wait(timeout=0.5)
        _ENCODE_EVENT.clear()

        with _STATE_LOCK:
            running = _SHARED["running"]
        if not running:
            break

        with _ENCODE_LOCK:
            item = _ENCODE_SLOT["data"]
            _ENCODE_SLOT["data"] = None
        if item is None:
            continue

        raw_arr, width, height = item
        try:
            png_bytes = _encode_png_from_buffer(raw_arr, width, height)
            with _STATE_LOCK:
                _SHARED["latest_png"] = png_bytes
                _SHARED["latest_png_seq"] += 1
        except Exception:
            pass


# ---------------------------------------------------------------------------
# LAN IP & LibreSSL-compatible self-signed certificate generation
# ---------------------------------------------------------------------------
def detect_lan_ip():
    """Detect the Mac's primary LAN IPv4 address."""
    for iface in ("en0", "en1"):
        try:
            res = subprocess.run(
                ["ipconfig", "getifaddr", iface],
                capture_output=True,
                text=True,
                timeout=2,
            )
            ip = res.stdout.strip()
            if res.returncode == 0 and ip and not ip.startswith("127."):
                return ip
        except Exception:
            pass

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def ensure_https_cert(lan_ip):
    """Generate or reuse a self-signed cert valid for localhost and the current LAN IP."""
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    cert_path = CERT_DIR / "cert.pem"
    key_path = CERT_DIR / "key.pem"
    cnf_path = CERT_DIR / "openssl.cnf"
    ip_marker = CERT_DIR / "ip.txt"

    if (
        cert_path.exists()
        and key_path.exists()
        and ip_marker.exists()
        and ip_marker.read_text(encoding="utf-8").strip() == lan_ip
    ):
        return cert_path, key_path

    alt_lines = ["DNS.1 = localhost", "IP.1 = 127.0.0.1"]
    if lan_ip and lan_ip != "127.0.0.1":
        alt_lines.append(f"IP.2 = {lan_ip}")

    cnf_text = "\n".join(
        [
            "[req]",
            "default_bits = 2048",
            "prompt = no",
            "default_md = sha256",
            "x509_extensions = v3_req",
            "distinguished_name = dn",
            "",
            "[dn]",
            "CN = Blender iPhone VCam",
            "",
            "[v3_req]",
            "subjectAltName = @alt_names",
            "",
            "[alt_names]",
            *alt_lines,
            "",
        ]
    )
    cnf_path.write_text(cnf_text, encoding="utf-8")

    cmd = [
        "openssl",
        "req",
        "-x509",
        "-nodes",
        "-days",
        "365",
        "-newkey",
        "rsa:2048",
        "-keyout",
        str(key_path),
        "-out",
        str(cert_path),
        "-config",
        str(cnf_path),
        "-extensions",
        "v3_req",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"openssl failed: {res.stderr.strip()}")

    ip_marker.write_text(lan_ip, encoding="utf-8")
    return cert_path, key_path


# ---------------------------------------------------------------------------
# Mobile-first iPhone Safari Cinema Viewfinder + HUD UI
# ---------------------------------------------------------------------------
MOBILE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover" />
  <title>Blender iPhone 实时取景运镜</title>
  <style>
    :root {
      --bg: #0b0d12;
      --panel: rgba(18, 22, 30, 0.62);
      --border: rgba(255, 255, 255, 0.14);
      --text: #f1f5f9;
      --muted: #a3b1c6;
      --accent: rgba(59, 130, 246, 0.85);
      --accent-glow: rgba(59, 130, 246, 0.4);
      --danger: rgba(239, 68, 68, 0.88);
      --ok: #22c55e;
    }
    * {
      box-sizing: border-box;
      -webkit-user-select: none;
      user-select: none;
      -webkit-touch-callout: none;
    }
    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      overflow: hidden;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif;
      touch-action: none;
    }
    #viewfinder {
      position: fixed;
      inset: 0;
      width: 100%;
      height: 100%;
      z-index: 0;
      display: block;
      background: #0b0d12;
    }
    .app {
      position: relative;
      z-index: 1;
      display: flex;
      flex-direction: column;
      height: 100dvh;
      padding: max(8px, env(safe-area-inset-top)) 10px max(10px, env(safe-area-inset-bottom));
      gap: 8px;
      pointer-events: none;
    }
    .topbar, .actions, .workspace {
      pointer-events: auto;
    }
    .glass {
      background: var(--panel);
      backdrop-filter: blur(8px);
      -webkit-backdrop-filter: blur(8px);
      border: 1px solid var(--border);
    }
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      border-radius: 14px;
      padding: 7px 10px;
      gap: 6px;
    }
    .status {
      display: flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      font-weight: 600;
      white-space: nowrap;
    }
    .dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #ef4444;
      box-shadow: 0 0 8px #ef4444;
    }
    .dot.ok {
      background: var(--ok);
      box-shadow: 0 0 8px var(--ok);
    }
    .top-controls {
      display: flex;
      align-items: center;
      gap: 6px;
    }
    select {
      background: rgba(12, 16, 23, 0.78);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 9px;
      padding: 5px 7px;
      font-size: 12px;
      max-width: 34vw;
    }
    .actions {
      display: grid;
      grid-template-columns: repeat(5, 1fr);
      gap: 6px;
    }
    button {
      border: 1px solid var(--border);
      background: var(--panel);
      backdrop-filter: blur(8px);
      -webkit-backdrop-filter: blur(8px);
      color: var(--text);
      border-radius: 11px;
      padding: 9px 4px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      touch-action: manipulation;
    }
    button:active { transform: scale(0.97); }
    button.active {
      background: var(--accent);
      border-color: #93c5fd;
      box-shadow: 0 0 12px var(--accent-glow);
    }
    button.rec-active {
      background: var(--danger);
      border-color: #fca5a5;
      box-shadow: 0 0 12px rgba(239, 68, 68, 0.5);
    }
    .workspace {
      flex: 1;
      min-height: 150px;
      display: flex;
      align-items: stretch;
      gap: 8px;
    }
    .vslider-col {
      width: 52px;
      flex-shrink: 0;
      border-radius: 16px;
      padding: 8px 4px;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 6px;
      touch-action: none;
    }
    .vslider-val {
      font-size: 11px;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      color: var(--text);
      text-shadow: 0 1px 2px rgba(0, 0, 0, 0.8);
    }
    .vslider-track {
      position: relative;
      flex: 1;
      width: 100%;
      margin: 10px 0;
      display: flex;
      align-items: center;
      justify-content: center;
      touch-action: none;
      cursor: ns-resize;
    }
    .vslider-rail {
      position: relative;
      width: 8px;
      height: 100%;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.16);
      overflow: hidden;
      pointer-events: none;
    }
    .vslider-fill {
      position: absolute;
      left: 0;
      right: 0;
      bottom: 0;
      height: 0%;
      border-radius: 999px;
      background: rgba(59, 130, 246, 0.82);
    }
    .vslider-lens .vslider-fill {
      background: rgba(16, 185, 129, 0.82);
    }
    .vslider-thumb {
      position: absolute;
      left: 50%;
      bottom: 50%;
      width: 34px;
      height: 22px;
      border-radius: 999px;
      transform: translate(-50%, 50%);
      background: rgba(241, 245, 249, 0.94);
      border: 2px solid #3b82f6;
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.45);
      pointer-events: none;
    }
    .vslider-lens .vslider-thumb {
      border-color: #10b981;
    }
    .vslider-label {
      font-size: 11px;
      color: var(--muted);
      pointer-events: none;
    }
    .pads {
      flex: 1;
      min-width: 0;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
    }
    .pad-wrap {
      position: relative;
      background: rgba(18, 22, 30, 0.20);
      border: 1px solid rgba(255, 255, 255, 0.12);
      border-radius: 18px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      overflow: hidden;
      touch-action: none;
    }
    .pad-label {
      position: absolute;
      top: 8px;
      left: 10px;
      font-size: 11px;
      color: rgba(255, 255, 255, 0.72);
      text-shadow: 0 1px 3px rgba(0, 0, 0, 0.85);
      pointer-events: none;
    }
    .pad-hint {
      position: absolute;
      bottom: 8px;
      font-size: 11px;
      color: rgba(255, 255, 255, 0.68);
      text-shadow: 0 1px 3px rgba(0, 0, 0, 0.85);
      pointer-events: none;
    }
    .stick-ring {
      width: min(33vw, 134px);
      height: min(33vw, 134px);
      border-radius: 50%;
      border: 1.5px dashed rgba(255, 255, 255, 0.28);
      position: relative;
      display: flex;
      align-items: center;
      justify-content: center;
      pointer-events: none;
    }
    .stick-knob {
      width: 48px;
      height: 48px;
      border-radius: 50%;
      background: rgba(59, 130, 246, 0.68);
      border: 1.5px solid rgba(191, 219, 254, 0.75);
      box-shadow: 0 4px 16px rgba(37, 99, 235, 0.35);
      transform: translate(0px, 0px);
      transition: transform 0.04s linear;
    }
    .pad-right .stick-knob {
      background: rgba(16, 185, 129, 0.65);
      border-color: rgba(167, 243, 208, 0.75);
      box-shadow: 0 4px 16px rgba(5, 150, 105, 0.35);
    }
    .hint-bar {
      text-align: center;
      font-size: 11px;
      color: rgba(255, 255, 255, 0.78);
      text-shadow: 0 1px 3px rgba(0, 0, 0, 0.9);
      pointer-events: none;
    }
    @media (orientation: landscape) {
      .app { gap: 5px; padding-top: 6px; padding-bottom: 6px; }
      button { padding: 7px 4px; font-size: 11px; }
      .vslider-col { width: 46px; padding: 6px 3px; }
      .stick-ring { width: min(24vh, 124px); height: min(24vh, 124px); }
    }
  </style>
</head>
<body>
  <canvas id="viewfinder"></canvas>

  <div class="app">
    <div class="topbar glass">
      <div class="status">
        <span id="connDot" class="dot"></span>
        <span id="connText">连接中...</span>
      </div>
      <div class="top-controls">
        <select id="qualitySelect" aria-label="画质">
          <option value="LOW">384p</option>
          <option value="MED" selected>512p</option>
          <option value="HIGH">640p</option>
        </select>
        <select id="camSelect" aria-label="选择相机"></select>
      </div>
    </div>

    <div class="actions">
      <button id="btnPreview" class="active">实时画面</button>
      <button id="btnGyro">启用陀螺仪</button>
      <button id="btnRecenter">视角回中</button>
      <button id="btnRecord">● 录制</button>
      <button id="btnReset">重置机位</button>
    </div>

    <div class="workspace">
      <div class="vslider-col glass">
        <span id="elevVal" class="vslider-val">0.00</span>
        <div id="vSliderElev" class="vslider-track" aria-label="高度升降">
          <div class="vslider-rail"><div id="elevFill" class="vslider-fill"></div></div>
          <div id="elevThumb" class="vslider-thumb"></div>
        </div>
        <span class="vslider-label">高度</span>
      </div>

      <div class="pads">
        <div id="padMove" class="pad-wrap pad-left">
          <span class="pad-label">左摇杆 · 推拉 / 平移</span>
          <div class="stick-ring">
            <div id="knobMove" class="stick-knob"></div>
          </div>
          <span class="pad-hint">前推 / 后拉 / 左移 / 右移</span>
        </div>
        <div id="padLook" class="pad-wrap pad-right">
          <span class="pad-label">右摇杆 · 摇镜 / 俯仰</span>
          <div class="stick-ring">
            <div id="knobLook" class="stick-knob"></div>
          </div>
          <span class="pad-hint">可与陀螺仪叠加微调</span>
        </div>
      </div>

      <div class="vslider-col vslider-lens glass">
        <span id="lensVal" class="vslider-val">21.5</span>
        <div id="vSliderLens" class="vslider-track" aria-label="镜头焦距">
          <div class="vslider-rail"><div id="lensFill" class="vslider-fill"></div></div>
          <div id="lensThumb" class="vslider-thumb"></div>
        </div>
        <span class="vslider-label">焦距</span>
      </div>
    </div>

    <div class="hint-bar" id="hintBar">提示：画面来自 Blender 3D 视口，点「启用陀螺仪」可体感摇镜</div>
  </div>

  <script>
    const state = {
      moveX: 0,
      moveY: 0,
      moveZ: 0,
      lookX: 0,
      lookY: 0,
      gyroEnabled: false,
      gyroQuat: null,
      lens: 21.5,
      lensDirty: false,
      actions: [],
      recording: false,
      previewOn: true,
      lastRtt: 0,
      previewFps: 0,
    };

    const vfCanvas = document.getElementById("viewfinder");
    const vfCtx = vfCanvas.getContext("2d");
    const connDot = document.getElementById("connDot");
    const connText = document.getElementById("connText");
    const camSelect = document.getElementById("camSelect");
    const qualitySelect = document.getElementById("qualitySelect");
    const btnPreview = document.getElementById("btnPreview");
    const btnGyro = document.getElementById("btnGyro");
    const btnRecenter = document.getElementById("btnRecenter");
    const btnRecord = document.getElementById("btnRecord");
    const btnReset = document.getElementById("btnReset");
    const elevTrack = document.getElementById("vSliderElev");
    const elevFill = document.getElementById("elevFill");
    const elevThumb = document.getElementById("elevThumb");
    const elevVal = document.getElementById("elevVal");
    const lensTrack = document.getElementById("vSliderLens");
    const lensFill = document.getElementById("lensFill");
    const lensThumb = document.getElementById("lensThumb");
    const lensVal = document.getElementById("lensVal");
    const hintBar = document.getElementById("hintBar");

    function resizeViewfinder() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      vfCanvas.width = Math.max(1, Math.floor(window.innerWidth * dpr));
      vfCanvas.height = Math.max(1, Math.floor(window.innerHeight * dpr));
      if (!state.previewOn) {
        vfCtx.fillStyle = "#0b0d12";
        vfCtx.fillRect(0, 0, vfCanvas.width, vfCanvas.height);
      }
    }
    window.addEventListener("resize", resizeViewfinder);
    resizeViewfinder();

    function drawFrameToCanvas(sourceImg) {
      const cw = vfCanvas.width;
      const ch = vfCanvas.height;
      const iw = sourceImg.width;
      const ih = sourceImg.height;
      if (!cw || !ch || !iw || !ih) return;

      vfCtx.fillStyle = "#0b0d12";
      vfCtx.fillRect(0, 0, cw, ch);

      const scale = Math.min(cw / iw, ch / ih);
      const dw = iw * scale;
      const dh = ih * scale;
      const dx = (cw - dw) * 0.5;
      const dy = (ch - dh) * 0.5;
      vfCtx.drawImage(sourceImg, dx, dy, dw, dh);

      // Subtle rule-of-thirds composition guide
      vfCtx.strokeStyle = "rgba(255, 255, 255, 0.14)";
      vfCtx.lineWidth = 1;
      vfCtx.beginPath();
      for (let i = 1; i <= 2; i++) {
        const vx = dx + (dw * i) / 3;
        const hy = dy + (dh * i) / 3;
        vfCtx.moveTo(vx, dy);
        vfCtx.lineTo(vx, dy + dh);
        vfCtx.moveTo(dx, hy);
        vfCtx.lineTo(dx + dw, hy);
      }
      vfCtx.stroke();
    }

    // ------------------------------------------------------------------
    // Live viewfinder polling loop (ETag conditional GET /api/frame.png)
    // ------------------------------------------------------------------
    let lastEtag = "";
    let frameTimes = [];
    let previewInFlight = false;

    async function previewLoop() {
      while (true) {
        if (!state.previewOn) {
          await new Promise((r) => setTimeout(r, 200));
          continue;
        }
        if (previewInFlight) {
          await new Promise((r) => setTimeout(r, 20));
          continue;
        }
        previewInFlight = true;
        try {
          const headers = lastEtag ? { "If-None-Match": lastEtag } : {};
          const res = await fetch("/api/frame.png", { cache: "no-store", headers });
          if (res.status === 200) {
            const etag = res.headers.get("ETag");
            if (etag) lastEtag = etag;
            const blob = await res.blob();
            if (typeof createImageBitmap === "function") {
              const bmp = await createImageBitmap(blob);
              drawFrameToCanvas(bmp);
              if (typeof bmp.close === "function") bmp.close();
            } else {
              await new Promise((resolve) => {
                const url = URL.createObjectURL(blob);
                const img = new Image();
                img.onload = () => {
                  drawFrameToCanvas(img);
                  URL.revokeObjectURL(url);
                  resolve();
                };
                img.onerror = () => {
                  URL.revokeObjectURL(url);
                  resolve();
                };
                img.src = url;
              });
            }
            const now = performance.now();
            frameTimes.push(now);
            frameTimes = frameTimes.filter((t) => now - t < 1500);
            state.previewFps = Math.round((frameTimes.length * 1000) / 1500);
          } else if (res.status === 304 || res.status === 204) {
            await new Promise((r) => setTimeout(r, 28));
          } else {
            await new Promise((r) => setTimeout(r, 150));
          }
        } catch (_) {
          await new Promise((r) => setTimeout(r, 250));
        } finally {
          previewInFlight = false;
        }
      }
    }

    btnPreview.addEventListener("click", () => {
      state.previewOn = !state.previewOn;
      if (state.previewOn) {
        btnPreview.classList.add("active");
        btnPreview.textContent = "实时画面";
      } else {
        btnPreview.classList.remove("active");
        btnPreview.textContent = "画面已关";
        state.previewFps = 0;
        vfCtx.fillStyle = "#0b0d12";
        vfCtx.fillRect(0, 0, vfCanvas.width, vfCanvas.height);
      }
    });

    qualitySelect.addEventListener("change", () => {
      state.actions.push({ type: "set_quality", quality: qualitySelect.value });
      lastEtag = "";
    });

    // ------------------------------------------------------------------
    // Dual Virtual Joysticks (multi-touch safe via pointerId)
    // ------------------------------------------------------------------
    function bindJoystick(padEl, knobEl, onChange) {
      let activeId = null;
      const maxR = 42;

      function updateFromEvent(ev) {
        const rect = padEl.getBoundingClientRect();
        const cx = rect.left + rect.width * 0.5;
        const cy = rect.top + rect.height * 0.5;
        let dx = ev.clientX - cx;
        let dy = ev.clientY - cy;
        const dist = Math.hypot(dx, dy);
        if (dist > maxR) {
          dx = (dx / dist) * maxR;
          dy = (dy / dist) * maxR;
        }
        knobEl.style.transform = `translate(${dx}px, ${dy}px)`;
        onChange(dx / maxR, -dy / maxR);
      }

      padEl.addEventListener("pointerdown", (ev) => {
        if (activeId !== null) return;
        activeId = ev.pointerId;
        padEl.setPointerCapture(ev.pointerId);
        updateFromEvent(ev);
      });

      padEl.addEventListener("pointermove", (ev) => {
        if (ev.pointerId !== activeId) return;
        updateFromEvent(ev);
      });

      function release(ev) {
        if (ev.pointerId !== activeId) return;
        activeId = null;
        knobEl.style.transform = "translate(0px, 0px)";
        onChange(0, 0);
      }
      padEl.addEventListener("pointerup", release);
      padEl.addEventListener("pointercancel", release);
    }

    bindJoystick(document.getElementById("padMove"), document.getElementById("knobMove"), (x, y) => {
      state.moveX = x;
      state.moveY = y;
    });
    bindJoystick(document.getElementById("padLook"), document.getElementById("knobLook"), (x, y) => {
      state.lookX = x;
      state.lookY = y;
    });

    function bindVerticalSlider(trackEl, fillEl, thumbEl, min, max, initial, opts) {
      let activeId = null;
      const springZero = Boolean(opts && opts.springZero);
      const onChange = (opts && opts.onChange) || (() => {});

      function setVisual(val) {
        const clamped = Math.max(min, Math.min(max, val));
        const t = (clamped - min) / (max - min);
        thumbEl.style.bottom = `${t * 100}%`;
        if (springZero) {
          if (t >= 0.5) {
            fillEl.style.top = "auto";
            fillEl.style.bottom = "50%";
            fillEl.style.height = `${(t - 0.5) * 100}%`;
          } else {
            fillEl.style.bottom = "auto";
            fillEl.style.top = "50%";
            fillEl.style.height = `${(0.5 - t) * 100}%`;
          }
        } else {
          fillEl.style.top = "auto";
          fillEl.style.bottom = "0%";
          fillEl.style.height = `${t * 100}%`;
        }
        return clamped;
      }

      function updateFromEvent(ev) {
        const rect = trackEl.getBoundingClientRect();
        const t = Math.max(0, Math.min(1, (rect.bottom - ev.clientY) / Math.max(1, rect.height)));
        const val = min + t * (max - min);
        setVisual(val);
        onChange(val);
      }

      trackEl.addEventListener("pointerdown", (ev) => {
        if (activeId !== null) return;
        activeId = ev.pointerId;
        trackEl.setPointerCapture(ev.pointerId);
        updateFromEvent(ev);
      });
      trackEl.addEventListener("pointermove", (ev) => {
        if (ev.pointerId !== activeId) return;
        updateFromEvent(ev);
      });
      function release(ev) {
        if (ev.pointerId !== activeId) return;
        activeId = null;
        if (springZero) {
          setVisual(0);
          onChange(0);
        }
      }
      trackEl.addEventListener("pointerup", release);
      trackEl.addEventListener("pointercancel", release);

      setVisual(initial);
      return { setVisual };
    }

    bindVerticalSlider(elevTrack, elevFill, elevThumb, -1, 1, 0, {
      springZero: true,
      onChange: (v) => {
        state.moveZ = v;
        elevVal.textContent = v.toFixed(2);
      },
    });

    const lensSliderCtrl = bindVerticalSlider(lensTrack, lensFill, lensThumb, 14, 85, 21.5, {
      springZero: false,
      onChange: (v) => {
        const rounded = Math.round(v * 2) * 0.5;
        state.lens = rounded;
        state.lensDirty = true;
        lensVal.textContent = rounded.toFixed(1);
      },
    });

    // ------------------------------------------------------------------
    // iOS DeviceOrientation -> Native W3C Z-up Unit Quaternion
    // ------------------------------------------------------------------
    function degToRad(d) { return (d * Math.PI) / 180.0; }

    function quatMultiply(a, b) {
      const [aw, ax, ay, az] = a;
      const [bw, bx, by, bz] = b;
      return [
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
      ];
    }

    function quatFromAxisAngle(ux, uy, uz, angle) {
      const h = angle * 0.5;
      const s = Math.sin(h);
      return [Math.cos(h), ux * s, uy * s, uz * s];
    }

    function deviceOrientationToQuat(alphaDeg, betaDeg, gammaDeg, screenAngleDeg) {
      const alpha = degToRad(alphaDeg || 0);
      const beta = degToRad(betaDeg || 0);
      const gamma = degToRad(gammaDeg || 0);
      const orient = degToRad(screenAngleDeg || 0);

      const qz = quatFromAxisAngle(0, 0, 1, alpha);
      const qx = quatFromAxisAngle(1, 0, 0, beta);
      const qy = quatFromAxisAngle(0, 1, 0, gamma);
      const qs = quatFromAxisAngle(0, 0, 1, -orient);
      return quatMultiply(quatMultiply(quatMultiply(qz, qx), qy), qs);
    }

    let gyroListening = false;
    function onDeviceOrientation(ev) {
      if (ev.alpha === null && ev.beta === null && ev.gamma === null) return;
      const screenAngle = (window.screen && window.screen.orientation && typeof window.screen.orientation.angle === "number")
        ? window.screen.orientation.angle
        : (window.orientation || 0);
      state.gyroQuat = deviceOrientationToQuat(ev.alpha, ev.beta, ev.gamma, screenAngle);
    }

    async function toggleGyro() {
      if (state.gyroEnabled) {
        state.gyroEnabled = false;
        btnGyro.classList.remove("active");
        btnGyro.textContent = "启用陀螺仪";
        hintBar.textContent = "陀螺仪已暂停，可使用右摇杆控制视角";
        return;
      }

      try {
        if (typeof DeviceOrientationEvent !== "undefined" && typeof DeviceOrientationEvent.requestPermission === "function") {
          const perm = await DeviceOrientationEvent.requestPermission();
          if (perm !== "granted") {
            hintBar.textContent = "未授予传感器权限，请确认使用 HTTPS 并允许访问动作与方向";
            return;
          }
        }
        if (!gyroListening) {
          window.addEventListener("deviceorientation", onDeviceOrientation, true);
          gyroListening = true;
        }
        state.gyroEnabled = true;
        state.actions.push({ type: "recenter" });
        btnGyro.classList.add("active");
        btnGyro.textContent = "陀螺仪中";
        hintBar.textContent = "体感已开启：手持转动手机摇镜，不顺手可点「视角回中」";
      } catch (err) {
        hintBar.textContent = "启用陀螺仪失败：" + (err && err.message ? err.message : "请确保通过 HTTPS 访问");
      }
    }

    btnGyro.addEventListener("click", toggleGyro);
    btnRecenter.addEventListener("click", () => {
      state.actions.push({ type: "recenter" });
      hintBar.textContent = "已以当前手机握持角度重新回中";
    });
    btnReset.addEventListener("click", () => {
      state.actions.push({ type: "reset" });
      hintBar.textContent = "已发送重置机位指令";
    });
    btnRecord.addEventListener("click", () => {
      state.actions.push({ type: "toggle_record" });
    });
    camSelect.addEventListener("change", () => {
      state.actions.push({ type: "set_camera", name: camSelect.value });
      state.lensDirty = false;
      lastEtag = "";
    });

    // ------------------------------------------------------------------
    // Initial info fetch + 35Hz control state loop
    // ------------------------------------------------------------------
    function syncUiFromServer(info) {
      if (!info) return;
      if (Array.isArray(info.cameras) && info.cameras.length > 0) {
        const currentOpts = Array.from(camSelect.options).map((o) => o.value).join("|");
        const nextOpts = info.cameras.join("|");
        if (currentOpts !== nextOpts) {
          camSelect.innerHTML = "";
          for (const c of info.cameras) {
            const opt = document.createElement("option");
            opt.value = c;
            opt.textContent = c;
            camSelect.appendChild(opt);
          }
        }
        if (info.activeCamera && camSelect.value !== info.activeCamera) {
          camSelect.value = info.activeCamera;
        }
      }
      if (info.previewQuality && qualitySelect.value !== info.previewQuality) {
        qualitySelect.value = info.previewQuality;
      }
      if (!state.lensDirty && typeof info.lens === "number") {
        state.lens = info.lens;
        lensSliderCtrl.setVisual(info.lens);
        lensVal.textContent = info.lens.toFixed(1);
      }
      state.recording = Boolean(info.recording);
      if (state.recording) {
        btnRecord.classList.add("rec-active");
        btnRecord.textContent = `■ 停止(${info.frame || 1})`;
      } else {
        btnRecord.classList.remove("rec-active");
        btnRecord.textContent = "● 录制";
      }
    }

    async function fetchInfo() {
      try {
        const res = await fetch("/api/info", { cache: "no-store" });
        if (res.ok) {
          const data = await res.json();
          syncUiFromServer(data);
        }
      } catch (_) {}
    }

    let inFlight = false;
    async function tickLoop() {
      if (inFlight) return;
      inFlight = true;
      const t0 = performance.now();
      const pending = state.actions.splice(0, state.actions.length);
      const payload = {
        moveX: state.moveX,
        moveY: state.moveY,
        moveZ: state.moveZ,
        lookX: state.lookX,
        lookY: state.lookY,
        gyroEnabled: state.gyroEnabled,
        gyroQuat: state.gyroQuat,
        lens: state.lensDirty ? state.lens : null,
        actions: pending,
      };
      state.lensDirty = false;

      try {
        const res = await fetch("/api/state", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (res.ok) {
          const info = await res.json();
          state.lastRtt = Math.round(performance.now() - t0);
          connDot.classList.add("ok");
          const fpsTxt = state.previewOn ? ` · ${state.previewFps}fps` : "";
          connText.textContent = `${state.lastRtt}ms${fpsTxt}`;
          syncUiFromServer(info);
        } else {
          connDot.classList.remove("ok");
          connText.textContent = "服务异常";
        }
      } catch (_) {
        connDot.classList.remove("ok");
        connText.textContent = "等待连接...";
      } finally {
        inFlight = false;
      }
    }

    fetchInfo();
    setInterval(tickLoop, 28);
    previewLoop();
  </script>
</body>
</html>
"""


class VCamHTTPHandler(http.server.BaseHTTPRequestHandler):
    """Lightweight HTTPS request handler for mobile controller UI, preview frames, and JSON state."""

    def log_message(self, format, *args):
        return

    def _send_bytes(self, status, content_type, data_bytes, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data_bytes)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if data_bytes:
            self.wfile.write(data_bytes)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            self._send_bytes(200, "text/html; charset=utf-8", MOBILE_HTML.encode("utf-8"))
            return

        if self.path == "/api/info":
            with _STATE_LOCK:
                snap = dict(_SHARED["snapshot"])
            self._send_bytes(200, "application/json; charset=utf-8", json.dumps(snap).encode("utf-8"))
            return

        if self.path == "/api/frame.png" or self.path.startswith("/api/frame.png?"):
            req_etag = (self.headers.get("If-None-Match") or "").strip().strip('"')
            with _STATE_LOCK:
                _SHARED["last_frame_req_ts"] = time.time()
                png = _SHARED["latest_png"]
                seq = _SHARED["latest_png_seq"]

            if not png or seq == 0:
                self._send_bytes(204, "image/png", b"")
                return

            seq_str = str(seq)
            if req_etag == seq_str:
                self._send_bytes(304, "image/png", b"", extra_headers={"ETag": f'"{seq_str}"'})
                return

            self._send_bytes(
                200,
                "image/png",
                png,
                extra_headers={"ETag": f'"{seq_str}"', "X-Frame-Seq": seq_str},
            )
            return

        self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")

    def do_POST(self):
        if self.path != "/api/state":
            self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_bytes(400, "application/json; charset=utf-8", b'{"error":"bad json"}')
            return

        with _STATE_LOCK:
            _SHARED["last_client_ts"] = time.time()
            _SHARED["move_x"] = float(data.get("moveX", 0.0) or 0.0)
            _SHARED["move_y"] = float(data.get("moveY", 0.0) or 0.0)
            _SHARED["move_z"] = float(data.get("moveZ", 0.0) or 0.0)
            _SHARED["look_x"] = float(data.get("lookX", 0.0) or 0.0)
            _SHARED["look_y"] = float(data.get("lookY", 0.0) or 0.0)
            _SHARED["gyro_enabled"] = bool(data.get("gyroEnabled", False))

            gq = data.get("gyroQuat")
            if isinstance(gq, list) and len(gq) == 4:
                _SHARED["gyro_quat"] = [float(v) for v in gq]

            if data.get("lens") is not None:
                _SHARED["target_lens"] = float(data["lens"])

            actions = data.get("actions")
            if isinstance(actions, list):
                _SHARED["pending_actions"].extend(actions)

            snap = dict(_SHARED["snapshot"])

        self._send_bytes(200, "application/json; charset=utf-8", json.dumps(snap).encode("utf-8"))


# ---------------------------------------------------------------------------
# Main-thread camera controller, GPU offscreen capture, & keyframe recorder
# ---------------------------------------------------------------------------
def _get_scene():
    ctx_scene = getattr(bpy.context, "scene", None)
    if ctx_scene is not None:
        return ctx_scene
    return bpy.data.scenes[0] if bpy.data.scenes else None


def _get_active_camera(scene):
    if scene is None:
        return None
    props = getattr(scene, "iphone_vcam", None)
    if props and props.target_camera and props.target_camera != "ACTIVE" and props.target_camera in bpy.data.objects:
        obj = bpy.data.objects[props.target_camera]
        if obj.type == "CAMERA":
            return obj
    if scene.camera and scene.camera.type == "CAMERA":
        return scene.camera
    for obj in bpy.data.objects:
        if obj.type == "CAMERA":
            return obj
    return None


def _free_offscreen():
    off = _CAPTURE["offscreen"]
    if off is not None:
        try:
            off.free()
        except Exception:
            pass
    _CAPTURE["offscreen"] = None
    _CAPTURE["offscreen_size"] = (0, 0)


def _viewport_capture_draw_cb():
    """POST_PIXEL SpaceView3D draw callback capturing active camera view offscreen."""
    if _CAPTURE["in_draw"]:
        return

    with _STATE_LOCK:
        running = _SHARED["running"]
        last_req = _SHARED["last_frame_req_ts"]

    if not running or (time.time() - last_req) > 3.5:
        return

    scene = _get_scene()
    if scene is None:
        return

    props = getattr(scene, "iphone_vcam", None)
    if props and not props.preview_enabled:
        return

    preview_fps = props.preview_fps if props else 15
    now = time.perf_counter()
    if (now - _CAPTURE["last_cap_ts"]) < (1.0 / max(1, preview_fps)):
        return

    area = getattr(bpy.context, "area", None)
    region = getattr(bpy.context, "region", None)
    space_v3d = getattr(bpy.context, "space_data", None)
    if not area or area.type != "VIEW_3D" or not region or region.type != "WINDOW" or not space_v3d:
        return

    cam = _get_active_camera(scene)
    if cam is None:
        return

    quality_key = props.preview_quality if props else "MED"
    w, h = PREVIEW_QUALITIES.get(quality_key, (512, 288))

    _CAPTURE["in_draw"] = True
    try:
        if _CAPTURE["offscreen"] is None or _CAPTURE["offscreen_size"] != (w, h):
            _free_offscreen()
            _CAPTURE["offscreen"] = gpu.types.GPUOffScreen(w, h)
            _CAPTURE["offscreen_size"] = (w, h)

        offscreen = _CAPTURE["offscreen"]
        view_matrix = cam.matrix_world.inverted()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        proj_matrix = cam.calc_matrix_camera(depsgraph, x=w, y=h, scale_x=1.0, scale_y=1.0)

        offscreen.draw_view3d(
            scene,
            bpy.context.view_layer,
            space_v3d,
            region,
            view_matrix,
            proj_matrix,
            do_color_management=True,
            draw_background=True,
        )
        buf = offscreen.texture_color.read()
        raw_arr = np.array(buf, copy=True)
        _CAPTURE["last_cap_ts"] = now
        _submit_frame_for_encode(raw_arr, w, h)
    except Exception:
        pass
    finally:
        _CAPTURE["in_draw"] = False


def _register_draw_handler():
    if _CAPTURE["draw_handle"] is not None:
        return
    try:
        wm = getattr(bpy.context, "window_manager", None)
        if wm and wm.windows:
            _CAPTURE["draw_handle"] = bpy.types.SpaceView3D.draw_handler_add(
                _viewport_capture_draw_cb, (), "WINDOW", "POST_PIXEL"
            )
    except Exception:
        _CAPTURE["draw_handle"] = None


def _unregister_draw_handler():
    handle = _CAPTURE["draw_handle"]
    if handle is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(handle, "WINDOW")
        except Exception:
            pass
    _CAPTURE["draw_handle"] = None
    _free_offscreen()


def _cache_base_transform(cam):
    if cam.name not in _RUNTIME["base_transforms"]:
        _RUNTIME["base_transforms"][cam.name] = (
            cam.location.copy(),
            cam.rotation_euler.copy(),
            float(cam.data.lens),
        )


def _compute_align_z(phone_quat, cam_quat):
    """Compute pure Z rotation aligning the phone's horizontal view direction to Blender's camera."""
    phone_fwd = phone_quat @ Vector((0.0, 0.0, -1.0))
    p_xy = Vector((phone_fwd.x, phone_fwd.y, 0.0))
    if p_xy.length < 0.15:
        phone_up = phone_quat @ Vector((0.0, 1.0, 0.0))
        p_xy = Vector((phone_up.x, phone_up.y, 0.0))
    cam_fwd = cam_quat @ Vector((0.0, 0.0, -1.0))
    c_xy = Vector((cam_fwd.x, cam_fwd.y, 0.0))
    if p_xy.length < 1e-4 or c_xy.length < 1e-4:
        return Quaternion((1.0, 0.0, 0.0, 0.0))
    angle = math.atan2(c_xy.y, c_xy.x) - math.atan2(p_xy.y, p_xy.x)
    return Quaternion(Vector((0.0, 0.0, 1.0)), angle)


def _recenter_gyro(cam, phone_quat):
    _RUNTIME["gyro_cam_base"] = cam.rotation_euler.to_quaternion().normalized()
    if phone_quat is not None:
        pq = phone_quat.normalized()
        _RUNTIME["gyro_phone_zero"] = pq
        _RUNTIME["gyro_align_z"] = _compute_align_z(pq, _RUNTIME["gyro_cam_base"])
    else:
        _RUNTIME["gyro_phone_zero"] = None
    _RUNTIME["smoothed_quat"] = _RUNTIME["gyro_cam_base"].copy()


def _reset_camera(cam):
    _cache_base_transform(cam)
    loc, rot, lens = _RUNTIME["base_transforms"][cam.name]
    cam.location = loc.copy()
    cam.rotation_euler = rot.copy()
    cam.data.lens = lens
    _RUNTIME["live_loc"] = loc.copy()
    _RUNTIME["live_lens"] = float(lens)
    _RUNTIME["vel"] = Vector((0.0, 0.0, 0.0))
    _RUNTIME["ang_vel"] = Vector((0.0, 0.0))
    _RUNTIME["gyro_phone_zero"] = None
    _RUNTIME["gyro_cam_base"] = rot.to_quaternion().normalized()
    _RUNTIME["smoothed_quat"] = _RUNTIME["gyro_cam_base"].copy()


def _is_animation_playing():
    wm = getattr(bpy.context, "window_manager", None)
    if not wm:
        return False
    for win in wm.windows:
        if win.screen and getattr(win.screen, "is_animation_playing", False):
            return True
    return False


def _iter_action_fcurves(action):
    """Yield FCurves across both legacy Actions and Blender 5.x layered Actions."""
    if action is None:
        return
    if hasattr(action, "fcurves"):
        for fc in action.fcurves:
            yield fc
    if hasattr(action, "layers"):
        for layer in action.layers:
            for strip in getattr(layer, "strips", ()):
                for bag in getattr(strip, "channelbags", ()):
                    for fc in getattr(bag, "fcurves", ()):
                        yield fc


def _clear_camera_keyframes(cam, from_frame=None):
    """Clear all keyframes (or those >= from_frame) on the camera object and its lens data."""
    if cam is None:
        return
    if from_frame is None:
        if cam.animation_data:
            cam.animation_data_clear()
        if cam.data and cam.data.animation_data:
            cam.data.animation_data_clear()
        return

    for owner in (cam, cam.data):
        if owner is None or not owner.animation_data or not owner.animation_data.action:
            continue
        for fc in _iter_action_fcurves(owner.animation_data.action):
            to_remove = [kp for kp in fc.keyframe_points if kp.co.x >= from_frame]
            for kp in reversed(to_remove):
                fc.keyframe_points.remove(kp, fast=True)
            fc.update()


def _sync_runtime_from_camera(cam):
    _RUNTIME["live_loc"] = cam.location.copy()
    _RUNTIME["live_lens"] = float(cam.data.lens)
    _RUNTIME["gyro_cam_base"] = cam.rotation_euler.to_quaternion().normalized()
    _RUNTIME["smoothed_quat"] = _RUNTIME["gyro_cam_base"].copy()
    _RUNTIME["gyro_phone_zero"] = None
    _RUNTIME["vel"] = Vector((0.0, 0.0, 0.0))
    _RUNTIME["ang_vel"] = Vector((0.0, 0.0))


def _tag_preview_redraw(scene, now, preview_enabled, preview_fps, last_frame_req):
    if preview_enabled and (time.time() - last_frame_req) < 3.5:
        if (now - _CAPTURE["last_tag_ts"]) >= (1.0 / max(1, preview_fps)):
            _CAPTURE["last_tag_ts"] = now
            wm = getattr(bpy.context, "window_manager", None)
            if wm:
                for win in wm.windows:
                    for area in win.screen.areas:
                        if area.type == "VIEW_3D":
                            area.tag_redraw()


def process_camera_tick():
    """Main-thread 60Hz tick updating Blender camera, live preview redraws, snapshot, and keyframes."""
    scene = _get_scene()
    if scene is None:
        return 0.016

    cam = _get_active_camera(scene)
    if cam is None:
        return 0.05

    if cam.rotation_mode != "XYZ":
        cam.rotation_mode = "XYZ"

    _cache_base_transform(cam)
    if _RUNTIME["cam_name"] != cam.name:
        _RUNTIME["cam_name"] = cam.name
        _sync_runtime_from_camera(cam)

    now = time.perf_counter()
    dt = 0.016 if _RUNTIME["last_tick_ts"] is None else min(max(now - _RUNTIME["last_tick_ts"], 0.001), 0.1)
    _RUNTIME["last_tick_ts"] = now

    props = getattr(scene, "iphone_vcam", None)
    move_speed = props.move_speed if props else 1.4
    gyro_sens = props.gyro_sensitivity if props else 1.0
    look_speed = props.look_speed if props else 1.35
    smoothing = props.smoothing if props else 0.35
    invert_move = props.invert_move if props else False
    invert_look = props.invert_look if props else False
    invert_gyro = props.invert_gyro if props else False
    preview_enabled = props.preview_enabled if props else True
    preview_fps = props.preview_fps if props else 15

    with _STATE_LOCK:
        move_x = _SHARED["move_x"]
        move_y = _SHARED["move_y"]
        move_z = _SHARED["move_z"]
        look_x = _SHARED["look_x"]
        look_y = _SHARED["look_y"]
        gyro_enabled = _SHARED["gyro_enabled"]
        raw_gq = list(_SHARED["gyro_quat"]) if _SHARED["gyro_quat"] else None
        target_lens = _SHARED["target_lens"]
        _SHARED["target_lens"] = None
        actions = list(_SHARED["pending_actions"])
        _SHARED["pending_actions"].clear()
        last_frame_req = _SHARED["last_frame_req_ts"]

    if invert_move:
        move_x = -move_x
        move_y = -move_y
    if invert_look:
        look_x = -look_x
        look_y = -look_y

    phone_quat = Quaternion(raw_gq).normalized() if raw_gq else None
    manual_pose_action = False

    for act in actions:
        if not isinstance(act, dict):
            continue
        atype = act.get("type")
        if atype == "set_camera":
            cname = act.get("name", "")
            if cname in bpy.data.objects and bpy.data.objects[cname].type == "CAMERA":
                cam = bpy.data.objects[cname]
                scene.camera = cam
                if props:
                    props.target_camera = cam.name
                _cache_base_transform(cam)
                _RUNTIME["cam_name"] = cam.name
                _RUNTIME["live_loc"] = cam.location.copy()
                _RUNTIME["live_lens"] = float(cam.data.lens)
                _recenter_gyro(cam, phone_quat)
                manual_pose_action = True
        elif atype == "set_quality":
            qval = act.get("quality", "MED")
            if props and qval in PREVIEW_QUALITIES:
                props.preview_quality = qval
        elif atype == "recenter":
            _recenter_gyro(cam, phone_quat)
        elif atype == "reset":
            _reset_camera(cam)
            manual_pose_action = True
        elif atype == "clear_keys":
            _clear_camera_keyframes(cam, from_frame=None)
        elif atype == "toggle_record":
            _RUNTIME["recording"] = not _RUNTIME["recording"]
            _RUNTIME["last_key_ts"] = 0.0
            if _RUNTIME["recording"]:
                _clear_camera_keyframes(cam, from_frame=scene.frame_current)
                _sync_runtime_from_camera(cam)
                if gyro_enabled and phone_quat is not None:
                    _recenter_gyro(cam, phone_quat)

    # Yield completely to Blender timeline playback or manual scrubbing when not recording
    cur_frame = int(scene.frame_current)
    frame_changed = (_RUNTIME["last_frame"] is not None and cur_frame != _RUNTIME["last_frame"])
    if not _RUNTIME["recording"] and not manual_pose_action and (_is_animation_playing() or frame_changed):
        _sync_runtime_from_camera(cam)
        _RUNTIME["last_frame"] = cur_frame
        _tag_preview_redraw(scene, now, preview_enabled, preview_fps, last_frame_req)
        cams = [obj.name for obj in bpy.data.objects if obj.type == "CAMERA"]
        with _STATE_LOCK:
            _SHARED["snapshot"] = {
                "cameras": cams,
                "activeCamera": cam.name,
                "lens": round(float(cam.data.lens), 1),
                "recording": False,
                "frame": cur_frame,
                "previewEnabled": bool(preview_enabled),
                "previewQuality": props.preview_quality if props else "MED",
            }
        return 0.016

    if _RUNTIME["live_loc"] is None:
        _RUNTIME["live_loc"] = cam.location.copy()
    if _RUNTIME["live_lens"] is None:
        _RUNTIME["live_lens"] = float(cam.data.lens)

    if target_lens is not None:
        _RUNTIME["live_lens"] = max(10.0, min(150.0, target_lens))
        cam.data.lens = _RUNTIME["live_lens"]

    alpha = 1.0 - math.exp(-dt * (22.0 - 17.0 * max(0.0, min(0.95, smoothing))))

    if abs(look_x) > 1e-3 or abs(look_y) > 1e-3:
        target_ang = Vector((-look_x * look_speed, look_y * look_speed))
    else:
        target_ang = Vector((0.0, 0.0))
    _RUNTIME["ang_vel"] = _RUNTIME["ang_vel"].lerp(target_ang, alpha)

    if _RUNTIME["ang_vel"].length > 1e-4:
        base_q = _RUNTIME["gyro_cam_base"] or cam.rotation_euler.to_quaternion().normalized()
        yaw_q = Quaternion(Vector((0.0, 0.0, 1.0)), _RUNTIME["ang_vel"].x * dt)
        right_axis = (base_q @ Vector((1.0, 0.0, 0.0))).normalized()
        pitch_q = Quaternion(right_axis, _RUNTIME["ang_vel"].y * dt)
        _RUNTIME["gyro_cam_base"] = (yaw_q @ pitch_q @ base_q).normalized()

    if gyro_enabled and phone_quat is not None:
        if _RUNTIME["gyro_phone_zero"] is None:
            _recenter_gyro(cam, phone_quat)
        q_world_delta = phone_quat @ _RUNTIME["gyro_phone_zero"].inverted()
        q_align = _RUNTIME["gyro_align_z"]
        q_blender_delta = q_align @ q_world_delta @ q_align.inverted()
        if invert_gyro:
            q_blender_delta = q_blender_delta.inverted()
        if abs(gyro_sens - 1.0) > 1e-3:
            q_blender_delta = Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_blender_delta, max(0.1, min(2.5, gyro_sens)))
        target_q = (q_blender_delta @ _RUNTIME["gyro_cam_base"]).normalized()
    else:
        target_q = (_RUNTIME["gyro_cam_base"] or cam.rotation_euler.to_quaternion()).normalized()

    cur_q = _RUNTIME["smoothed_quat"] or cam.rotation_euler.to_quaternion().normalized()
    new_q = cur_q.slerp(target_q, alpha).normalized()
    _RUNTIME["smoothed_quat"] = new_q

    rot_active = (
        _RUNTIME["recording"]
        or manual_pose_action
        or gyro_enabled
        or abs(look_x) > 1e-3
        or abs(look_y) > 1e-3
        or _RUNTIME["ang_vel"].length > 1e-4
        or cur_q.rotation_difference(target_q).angle > 1e-5
    )
    if rot_active:
        cam.rotation_euler = new_q.to_euler("XYZ", cam.rotation_euler)

    cam_fwd = new_q @ Vector((0.0, 0.0, -1.0))
    fwd_xy = Vector((cam_fwd.x, cam_fwd.y, 0.0))
    if fwd_xy.length > 1e-4:
        fwd_xy.normalize()
    else:
        fwd_xy = Vector((0.0, 1.0, 0.0))
    right_xy = Vector((fwd_xy.y, -fwd_xy.x, 0.0)).normalized()

    desired_vel = (
        right_xy * (move_x * move_speed)
        + fwd_xy * (move_y * move_speed)
        + Vector((0.0, 0.0, move_z * move_speed * 0.75))
    )
    _RUNTIME["vel"] = _RUNTIME["vel"].lerp(desired_vel, alpha)
    if _RUNTIME["vel"].length > 1e-4:
        _RUNTIME["live_loc"] = _RUNTIME["live_loc"] + _RUNTIME["vel"] * dt
        cam.location = _RUNTIME["live_loc"].copy()

    if _RUNTIME["recording"]:
        fps = max(1.0, float(scene.render.fps) / max(1.0, float(scene.render.fps_base)))
        frame_interval = 1.0 / fps
        if (now - _RUNTIME["last_key_ts"]) >= frame_interval:
            _RUNTIME["last_key_ts"] = now
            frame = scene.frame_current
            cam.keyframe_insert(data_path="location", frame=frame)
            cam.keyframe_insert(data_path="rotation_euler", frame=frame)
            cam.data.keyframe_insert(data_path="lens", frame=frame)
            saved_loc = cam.location.copy()
            saved_rot = cam.rotation_euler.copy()
            saved_lens = float(cam.data.lens)
            scene.frame_set(frame + 1)
            # Prevent stale keyframes on frame+1 from snapping camera during recording
            cam.location = saved_loc
            cam.rotation_euler = saved_rot
            cam.data.lens = saved_lens
            _RUNTIME["live_loc"] = saved_loc
            _RUNTIME["live_lens"] = saved_lens

    _RUNTIME["last_frame"] = int(scene.frame_current)
    _tag_preview_redraw(scene, now, preview_enabled, preview_fps, last_frame_req)

    cams = [obj.name for obj in bpy.data.objects if obj.type == "CAMERA"]
    with _STATE_LOCK:
        _SHARED["snapshot"] = {
            "cameras": cams,
            "activeCamera": cam.name,
            "lens": round(float(cam.data.lens), 1),
            "recording": _RUNTIME["recording"],
            "frame": int(scene.frame_current),
            "previewEnabled": bool(preview_enabled),
            "previewQuality": props.preview_quality if props else "MED",
        }

    return 0.016


# ---------------------------------------------------------------------------
# Server lifecycle
# ---------------------------------------------------------------------------
def start_server(port=DEFAULT_PORT):
    """Start the HTTPS server, encoder thread, 3D viewport capture hook, and 60Hz timer."""
    with _STATE_LOCK:
        if _SHARED["running"]:
            return f"https://{_SHARED['lan_ip']}:{_SHARED['port']}"

    lan_ip = detect_lan_ip()
    cert_path, key_path = ensure_https_cert(lan_ip)

    http.server.ThreadingHTTPServer.allow_reuse_address = True
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", int(port)), VCamHTTPHandler)
    httpd.daemon_threads = True

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

    actual_port = httpd.server_address[1]

    with _STATE_LOCK:
        _SHARED["server"] = httpd
        _SHARED["running"] = True
        _SHARED["port"] = actual_port
        _SHARED["lan_ip"] = lan_ip
        _SHARED["latest_png"] = b""
        _SHARED["latest_png_seq"] = 0

    enc_thread = threading.Thread(target=_encoder_loop, name="iPhoneVCamEncoder", daemon=True)
    enc_thread.start()
    srv_thread = threading.Thread(target=httpd.serve_forever, name="iPhoneVCamHTTPS", daemon=True)
    srv_thread.start()

    with _STATE_LOCK:
        _SHARED["thread"] = srv_thread
        _SHARED["encoder_thread"] = enc_thread

    _register_draw_handler()

    if not _RUNTIME["timer_registered"] and not bpy.app.timers.is_registered(process_camera_tick):
        bpy.app.timers.register(process_camera_tick, persistent=True)
        _RUNTIME["timer_registered"] = True

    process_camera_tick()
    url = f"https://{lan_ip}:{actual_port}"
    print("=" * 64)
    print("  Blender iPhone 实时取景运镜控制器已启动 (免费本地 HTTPS)")
    print(f"  请在 iPhone Safari 打开: {url}")
    print("  首次访问如提示非私人连接：点「显示详细信息」->「访问此网站」")
    print("=" * 64)
    return url


def stop_server():
    """Stop the HTTPS server, encoder thread, draw handler, and timer."""
    with _STATE_LOCK:
        srv = _SHARED["server"]
        _SHARED["server"] = None
        _SHARED["thread"] = None
        _SHARED["encoder_thread"] = None
        _SHARED["running"] = False

    _ENCODE_EVENT.set()
    _unregister_draw_handler()

    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass

    if bpy.app.timers.is_registered(process_camera_tick):
        bpy.app.timers.unregister(process_camera_tick)
    _RUNTIME["timer_registered"] = False


# ---------------------------------------------------------------------------
# Blender UI (Sidebar -> iPhone 运镜) & Operators
# ---------------------------------------------------------------------------
def _camera_enum_items(self, context):
    items = [("ACTIVE", "当前激活相机 (跟随 Scene)", "自动控制场景当前激活的相机")]
    for obj in bpy.data.objects:
        if obj.type == "CAMERA":
            items.append((obj.name, obj.name, f"固定控制相机 {obj.name}"))
    return items


class IPhoneVCamSettings(bpy.types.PropertyGroup):
    port: bpy.props.IntProperty(name="端口", default=DEFAULT_PORT, min=1024, max=65535)
    target_camera: bpy.props.EnumProperty(name="控制相机", items=_camera_enum_items)
    move_speed: bpy.props.FloatProperty(name="移动速度 (m/s)", default=1.4, min=0.2, max=8.0)
    look_speed: bpy.props.FloatProperty(name="摇杆灵敏度", default=1.35, min=0.2, max=4.0)
    gyro_sensitivity: bpy.props.FloatProperty(name="陀螺仪倍率", default=1.0, min=0.2, max=2.5)
    smoothing: bpy.props.FloatProperty(name="平滑阻尼", default=0.35, min=0.0, max=0.9)
    invert_move: bpy.props.BoolProperty(name="反转左摇杆平移", default=False)
    invert_look: bpy.props.BoolProperty(name="反转右摇杆摇镜", default=False)
    invert_gyro: bpy.props.BoolProperty(name="反转陀螺仪方向", default=False)
    preview_enabled: bpy.props.BoolProperty(name="开启手机实时画面", default=True)
    preview_quality: bpy.props.EnumProperty(
        name="实时画质",
        items=[
            ("LOW", "流畅 (384×216)", "低延迟高帧率"),
            ("MED", "均衡 (512×288)", "画质与流畅度均衡"),
            ("HIGH", "高清 (640×360)", "更清晰的细节预览"),
        ],
        default="MED",
    )
    preview_fps: bpy.props.IntProperty(name="推流帧率上限", default=15, min=5, max=25)


class IPCAM_OT_start(bpy.types.Operator):
    bl_idname = "iphone_vcam.start"
    bl_label = "启动 iPhone 遥控服务"

    def execute(self, context):
        port = context.scene.iphone_vcam.port
        try:
            url = start_server(port)
            self.report({"INFO"}, f"已启动: {url}")
        except Exception as exc:
            self.report({"ERROR"}, f"启动失败: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class IPCAM_OT_stop(bpy.types.Operator):
    bl_idname = "iphone_vcam.stop"
    bl_label = "停止遥控服务"

    def execute(self, context):
        stop_server()
        self.report({"INFO"}, "已停止 iPhone 遥控服务")
        return {"FINISHED"}


class IPCAM_OT_recenter(bpy.types.Operator):
    bl_idname = "iphone_vcam.recenter"
    bl_label = "陀螺仪回中"

    def execute(self, context):
        with _STATE_LOCK:
            _SHARED["pending_actions"].append({"type": "recenter"})
        return {"FINISHED"}


class IPCAM_OT_reset(bpy.types.Operator):
    bl_idname = "iphone_vcam.reset"
    bl_label = "重置机位"

    def execute(self, context):
        with _STATE_LOCK:
            _SHARED["pending_actions"].append({"type": "reset"})
        return {"FINISHED"}


class IPCAM_OT_toggle_record(bpy.types.Operator):
    bl_idname = "iphone_vcam.toggle_record"
    bl_label = "开始/停止录制关键帧"

    def execute(self, context):
        with _STATE_LOCK:
            _SHARED["pending_actions"].append({"type": "toggle_record"})
        return {"FINISHED"}


class IPCAM_OT_clear_keys(bpy.types.Operator):
    bl_idname = "iphone_vcam.clear_keys"
    bl_label = "清空相机关键帧"

    def execute(self, context):
        with _STATE_LOCK:
            _SHARED["pending_actions"].append({"type": "clear_keys"})
        self.report({"INFO"}, "已清空当前相机关键帧")
        return {"FINISHED"}


class IPCAM_PT_panel(bpy.types.Panel):
    bl_label = "iPhone Safari 运镜"
    bl_idname = "IPCAM_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "iPhone 运镜"

    def draw(self, context):
        layout = self.layout
        props = context.scene.iphone_vcam

        with _STATE_LOCK:
            running = _SHARED["running"]
            lan_ip = _SHARED["lan_ip"]
            port = _SHARED["port"]
            connected = (time.time() - _SHARED["last_client_ts"]) < 2.0
            streaming = (time.time() - _SHARED["last_frame_req_ts"]) < 3.5

        box = layout.box()
        if running:
            box.label(text=f"服务运行中: https://{lan_ip}:{port}", icon="CHECKMARK")
            status_txt = "iPhone 已连接 (实时推流中)" if streaming else ("iPhone 已连接" if connected else "等待 iPhone Safari 访问...")
            box.label(text=status_txt, icon="LINKED" if connected else "TIME")
            box.operator("iphone_vcam.stop", icon="PAUSE")
        else:
            box.prop(props, "port")
            box.operator("iphone_vcam.start", icon="PLAY")

        layout.prop(props, "target_camera")

        pbox = layout.box()
        pbox.prop(props, "preview_enabled")
        pbox.prop(props, "preview_quality")
        pbox.prop(props, "preview_fps")

        layout.prop(props, "move_speed")
        layout.prop(props, "look_speed")
        layout.prop(props, "gyro_sensitivity")
        layout.prop(props, "smoothing")
        layout.prop(props, "invert_move")
        layout.prop(props, "invert_look")
        layout.prop(props, "invert_gyro")

        row = layout.row(align=True)
        row.operator("iphone_vcam.recenter", icon="ORIENTATION_VIEW")
        row.operator("iphone_vcam.reset", icon="LOOP_BACK")

        rec_text = "停止录制关键帧" if _RUNTIME["recording"] else "开始录制关键帧"
        layout.operator("iphone_vcam.toggle_record", text=rec_text, icon="REC")
        layout.operator("iphone_vcam.clear_keys", icon="TRASH")


CLASSES = (
    IPhoneVCamSettings,
    IPCAM_OT_start,
    IPCAM_OT_stop,
    IPCAM_OT_recenter,
    IPCAM_OT_reset,
    IPCAM_OT_toggle_record,
    IPCAM_OT_clear_keys,
    IPCAM_PT_panel,
)


def register():
    for cls in CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            pass
    if not hasattr(bpy.types.Scene, "iphone_vcam"):
        bpy.types.Scene.iphone_vcam = bpy.props.PointerProperty(type=IPhoneVCamSettings)


def unregister():
    stop_server()
    if hasattr(bpy.types.Scene, "iphone_vcam"):
        del bpy.types.Scene.iphone_vcam
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass


if __name__ == "__main__":
    register()
    if "--no-autostart" not in sys.argv:
        start_server(DEFAULT_PORT)
