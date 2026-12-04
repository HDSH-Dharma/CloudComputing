"""LAN camera and printer monitoring worker for FilamentIQ.

Run near the printer network: python filamentiq_worker.py
The service-role key and Gemini key must never be exposed to the browser.
"""
from __future__ import annotations

import base64
import logging
import os
from pathlib import Path
import json
import ssl
import signal
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from typing import Any, Protocol
from urllib.parse import urlparse

import cv2
import numpy as np
import paho.mqtt.client as mqtt
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("filamentiq-worker")

SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SERVICE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
POLL_SECONDS = max(5, int(os.getenv("POLL_INTERVAL_SECONDS", "15")))
ANALYSIS_SECONDS = max(60, int(os.getenv("ANALYSIS_INTERVAL_SECONDS", "600")))
MOTION_THRESHOLD = float(os.getenv("MOTION_TRIGGER_THRESHOLD", "0.12"))
MOTION_MIN_INTERVAL = max(30, int(os.getenv("MOTION_MIN_INTERVAL_SECONDS", "60")))
CAMERA_TIMEOUT = max(2, int(os.getenv("CAMERA_TIMEOUT_SECONDS", "10")))
PRINTER_IDS = {value.strip() for value in os.getenv("PRINTER_IDS", "").split(",") if value.strip()}
RETENTION_DAYS = max(1, int(os.getenv("RETENTION_DAYS", "7")))
HEADERS = {"apikey": SERVICE_KEY, "Authorization": f"Bearer {SERVICE_KEY}"}
STOP = False
MONITORING_STATES: dict[str, bool] = {}
MONITORING_STATES_LOCK = Lock()
CONTROL_TOKEN = os.getenv("MONITOR_CONTROL_TOKEN", "")
CONTROL_ORIGINS = {value.strip() for value in os.getenv("MONITOR_CONTROL_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if value.strip()}
MONITORING_DEFAULT_ENABLED = not CONTROL_TOKEN or os.getenv("MONITORING_START_PAUSED", "false").lower() not in ("1", "true", "yes", "on")


class ControlHandler(BaseHTTPRequestHandler):
    """Small localhost API so the web UI can pause/resume this LAN worker."""
    server_version = "FilamentIQMonitor/1.0"

    def _cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin in CONTROL_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        if self.headers.get("Access-Control-Request-Private-Network") == "true":
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def _json(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self._cors()
        self.end_headers()
        self.wfile.write(payload)

    def _authorized(self) -> bool:
        return bool(CONTROL_TOKEN) and self.headers.get("Authorization") == f"Bearer {CONTROL_TOKEN}"

    def do_OPTIONS(self) -> None:  # noqa: N802
        origin = self.headers.get("Origin")
        if origin not in CONTROL_ORIGINS:
            self._json(403, {"error": "Origin is not allowed"})
            return
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            self._json(401, {"error": "Unauthorized; configure the local control token"})
            return
        from urllib.parse import parse_qs, urlsplit
        printer_id = parse_qs(urlsplit(self.path).query).get("printer_id", [""])[0]
        with MONITORING_STATES_LOCK:
            enabled = MONITORING_STATES.get(printer_id, MONITORING_DEFAULT_ENABLED) if printer_id else None
        self._json(200, {"ok": True, "worker": "running", "printer_id": printer_id or None, "enabled": enabled})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/monitoring" or not self._authorized():
            self._json(401 if not self._authorized() else 404, {"error": "Unauthorized or unknown endpoint"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(min(size, 4096)))
            printer_id, enabled = payload.get("printer_id"), payload.get("enabled")
            if not isinstance(printer_id, str) or not printer_id or not isinstance(enabled, bool):
                raise ValueError("printer_id and boolean enabled are required")
            with MONITORING_STATES_LOCK:
                MONITORING_STATES[printer_id] = enabled
            self._json(200, {"ok": True, "printer_id": printer_id, "enabled": enabled})
        except (ValueError, json.JSONDecodeError) as error:
            self._json(400, {"error": str(error)})

    def log_message(self, fmt: str, *args: Any) -> None:
        log.info("Monitor control: " + fmt, *args)


def start_control_server() -> None:
    if not CONTROL_TOKEN:
        log.warning("Website controls disabled: set MONITOR_CONTROL_TOKEN in apps/worker/.env")
        return
    host = os.getenv("MONITOR_CONTROL_HOST", "127.0.0.1")
    port = int(os.getenv("MONITOR_CONTROL_PORT", "8765"))
    server = ThreadingHTTPServer((host, port), ControlHandler)
    Thread(target=server.serve_forever, name="monitor-control", daemon=True).start()
    log.info("Website monitoring controls listening on http://%s:%s", host, port)


def stop(*_: Any) -> None:
    global STOP
    STOP = True


signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)


def rest(method: str, path: str, *, params: dict | None = None, json: Any = None, data: bytes | None = None,
         headers: dict | None = None, timeout: int = 20) -> requests.Response:
    response = requests.request(method, f"{SUPABASE_URL}/rest/v1/{path}", params=params, json=json, data=data,
                                headers={**HEADERS, **(headers or {})}, timeout=timeout)
    response.raise_for_status()
    return response


def storage_upload(path: str, content: bytes) -> None:
    response = requests.post(f"{SUPABASE_URL}/storage/v1/object/snapshots/{path}", data=content,
                             headers={**HEADERS, "Content-Type": "image/jpeg", "x-upsert": "true"}, timeout=30)
    response.raise_for_status()


def delete_old_data() -> None:
    """Delete this worker's snapshots (files and rows) and telemetry older than RETENTION_DAYS."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat()
    printers = f"in.({','.join(sorted(PRINTER_IDS))})"
    while True:
        old = rest("GET", "snapshots", params={"printer_id": printers, "captured_at": f"lt.{cutoff}",
                   "select": "id,storage_path", "limit": "500"}).json()
        if not old: break
        # Files first: if the row delete fails, the next run deletes the rows (missing files are ignored).
        requests.delete(f"{SUPABASE_URL}/storage/v1/object/snapshots", json={"prefixes": [r["storage_path"] for r in old]},
                        headers=HEADERS, timeout=60).raise_for_status()
        rest("DELETE", "snapshots", params={"id": f"in.({','.join(r['id'] for r in old)})"}, headers={"Prefer": "return=minimal"})
        log.info("Deleted %d snapshots older than %d days", len(old), RETENTION_DAYS)
    rest("DELETE", "telemetry", params={"printer_id": printers, "captured_at": f"lt.{cutoff}"}, headers={"Prefer": "return=minimal"})


def send_telegram(chat_id: int | str, text: str, image: bytes | None = None) -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
    if image is not None:
        response = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto",
            data={"chat_id": str(chat_id), "caption": text[:1024]},
            files={"photo": ("snapshot.jpg", image, "image/jpeg")}, timeout=30,
        )
    else:
        response = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": str(chat_id), "text": text[:4096]}, timeout=20,
        )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError("Telegram API rejected the notification")


def telemetry_text(telemetry: dict) -> str:
    labels = (("state", "Status"), ("nozzle_temp_c", "Nozzle"), ("bed_temp_c", "Bed"),
              ("progress_pct", "Progress"), ("current_layer", "Layer"), ("time_remaining_s", "Remaining seconds"))
    return "\n".join(f"{label}: {telemetry[key]}" for key, label in labels if telemetry.get(key) is not None)


def telegram_caption(printer: dict, result: dict | None, telemetry: dict, include_telemetry: bool) -> str:
    lines = [f"FilamentIQ · {printer.get('name', 'Printer')}"]
    if result:
        lines.extend([f"{'⚠️ WARNING' if result['status'] == 'warning' else '✅ Normal'} ({round(result['confidence'] * 100)}%)",
                      result["reason"]])
    if include_telemetry:
        values = telemetry_text(telemetry)
        if values:
            lines.extend(["", values])
    return "\n".join(lines)[:1024]


class CameraAdapter(Protocol):
    def capture(self) -> np.ndarray: ...


@dataclass
class HttpSnapshotCameraAdapter:
    """Adapter for cameras that expose a single JPEG/PNG over HTTP."""
    url: str

    def capture(self) -> np.ndarray:
        response = requests.get(self.url, timeout=CAMERA_TIMEOUT)
        response.raise_for_status()
        frame = cv2.imdecode(np.frombuffer(response.content, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise RuntimeError("Camera returned no decodable image")
        return frame


@dataclass
class DroidCamCameraAdapter:
    """Adapter for DroidCam's HTTP MJPEG /video stream."""
    url: str

    def capture(self) -> np.ndarray:
        parsed = urlparse(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("Camera URL must be an HTTP(S) LAN URL")
        try:
            capture = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG, [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, CAMERA_TIMEOUT * 1000,
                cv2.CAP_PROP_READ_TIMEOUT_MSEC, CAMERA_TIMEOUT * 1000,
            ])
        except (TypeError, cv2.error):
            capture = cv2.VideoCapture(self.url)
        try:
            ok, frame = capture.read()
            if not ok or frame is None:
                # Fall back for DroidCam builds configured to serve a single JPEG.
                return HttpSnapshotCameraAdapter(self.url).capture()
            return frame
        finally:
            capture.release()


def camera_adapter(url: str) -> CameraAdapter:
    suffix = urlparse(url).path.lower()
    if suffix.endswith((".jpg", ".jpeg", ".png", ".webp")):
        return HttpSnapshotCameraAdapter(url)
    return DroidCamCameraAdapter(url)


class OpenCVMotionAnalyzer:
    """ECC affine registration compensates for small camera shifts before scoring motion."""
    def compare(self, previous: np.ndarray | None, current: np.ndarray) -> tuple[float, float | None, np.ndarray]:
        if previous is None:
            return 0.0, None, current
        size = (640, 480)
        prev = cv2.resize(previous, size)
        now = cv2.resize(current, size)
        prev_gray = cv2.cvtColor(prev, cv2.COLOR_BGR2GRAY)
        now_gray = cv2.cvtColor(now, cv2.COLOR_BGR2GRAY)
        warp = np.eye(2, 3, dtype=np.float32)
        try:
            cv2.findTransformECC(prev_gray, now_gray, warp, cv2.MOTION_AFFINE,
                                 (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 50, 1e-5))
            aligned = cv2.warpAffine(now, warp, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                                     borderMode=cv2.BORDER_REPLICATE)
        except cv2.error:
            aligned = now
        delta = cv2.absdiff(prev, aligned)
        gray_delta = cv2.cvtColor(delta, cv2.COLOR_BGR2GRAY)
        # Suppress sensor noise; score is the changed fraction of pixels, scaled to [0,1].
        _, mask = cv2.threshold(gray_delta, 24, 255, cv2.THRESH_BINARY)
        score = float(np.count_nonzero(mask) / mask.size)
        # SSIM over the registered frames, computed with OpenCV's Gaussian statistics.
        a, b = prev_gray.astype(np.float64), cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY).astype(np.float64)
        mu_a = cv2.GaussianBlur(a, (11, 11), 1.5)
        mu_b = cv2.GaussianBlur(b, (11, 11), 1.5)
        sigma_a = cv2.GaussianBlur(a * a, (11, 11), 1.5) - mu_a * mu_a
        sigma_b = cv2.GaussianBlur(b * b, (11, 11), 1.5) - mu_b * mu_b
        sigma_ab = cv2.GaussianBlur(a * b, (11, 11), 1.5) - mu_a * mu_b
        ssim_map = ((2 * mu_a * mu_b + 6.5025) * (2 * sigma_ab + 58.5225)) / ((mu_a * mu_a + mu_b * mu_b + 6.5025) * (sigma_a + sigma_b + 58.5225))
        return score, float(np.clip(ssim_map.mean(), 0, 1)), aligned


class PrinterTelemetryAdapter:
    """Normalized polling for OctoPrint and Moonraker; unsupported APIs still save camera data."""
    def read(self, printer: dict, credential: dict | None) -> dict:
        kind, base = printer.get("api_type"), printer.get("base_url", "").rstrip("/")
        if not base:
            return {"state": None}
        try:
            if kind == "octoprint":
                key = (credential or {}).get("api_key", "")
                r = requests.get(f"{base}/api/printer", headers={"X-Api-Key": key}, timeout=5)
                r.raise_for_status(); data = r.json()
                job = requests.get(f"{base}/api/job", headers={"X-Api-Key": key}, timeout=5)
                job.raise_for_status(); j = job.json()
                progress = j.get("progress") or {}
                return {"state": (j.get("state") or "unknown").lower(),
                        "nozzle_temp_c": (data.get("temperature", {}).get("tool0") or {}).get("actual"),
                        "nozzle_target_c": (data.get("temperature", {}).get("tool0") or {}).get("target"),
                        "bed_temp_c": (data.get("temperature", {}).get("bed") or {}).get("actual"),
                        "bed_target_c": (data.get("temperature", {}).get("bed") or {}).get("target"),
                        "progress_pct": progress.get("completion"), "time_remaining_s": progress.get("printTimeLeft")}
            if kind == "moonraker":
                r = requests.get(f"{base}/printer/objects/query?print_stats&virtual_sdcard&extruder&heater_bed", timeout=5)
                r.raise_for_status(); status = r.json()["result"]["status"]
                stats = status.get("print_stats", {}); sd = status.get("virtual_sdcard", {})
                return {"state": stats.get("state"), "nozzle_temp_c": status.get("extruder", {}).get("temperature"),
                        "nozzle_target_c": status.get("extruder", {}).get("target"), "bed_temp_c": status.get("heater_bed", {}).get("temperature"),
                        "bed_target_c": status.get("heater_bed", {}).get("target"), "progress_pct": round(sd.get("progress", 0)*100, 2),
                        "time_remaining_s": None}
        except (requests.RequestException, ValueError, KeyError) as exc:
            log.warning("Telemetry unavailable for %s: %s", printer.get("name"), exc)
        return {"state": None}


class BambuTelemetryAdapter:
    """Persistent, read-only LAN MQTT subscription for Bambu printer status reports."""

    def __init__(self, printer: dict, credential: dict | None):
        self.host = urlparse(printer.get("base_url", "")).hostname
        self.serial = (printer.get("serial_number") or "").strip()
        self.access_code = (credential or {}).get("api_key", "").strip()
        self.report_topic = f"device/{self.serial}/report" if self.serial else ""
        self._lock = Lock()
        self._report: dict = {}
        self._connected = False
        self._last_pushall = 0.0
        self._sequence = 0
        self.client: mqtt.Client | None = None

        if not (self.host and self.serial and self.access_code):
            log.error("Bambu %s needs a Base URL/IP, LAN access code, and serial number", printer.get("name"))
            return

        client_id = "filamentiq-" + printer["id"].replace("-", "")[:20]
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv311)
        self.client.username_pw_set("bblp", self.access_code)
        # Bambu's local broker presents a printer-generated certificate.
        self.client.tls_set(cert_reqs=ssl.CERT_NONE)
        self.client.tls_insecure_set(True)
        self.client.reconnect_delay_set(min_delay=3, max_delay=30)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        try:
            self.client.connect_async(self.host, 8883, keepalive=60)
            self.client.loop_start()
        except (OSError, ValueError) as exc:
            log.error("Could not start Bambu MQTT for %s: %s", printer.get("name"), exc)

    def _on_connect(self, client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        if getattr(reason_code, "value", reason_code) != 0:
            log.warning("Bambu MQTT connection rejected (reason %s)", reason_code)
            return
        self._connected = True
        client.subscribe(self.report_topic, qos=0)
        self._request_full_status()
        log.info("Connected to Bambu LAN MQTT at %s", self.host)

    def _on_disconnect(self, _client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        self._connected = False
        if getattr(reason_code, "value", reason_code) != 0:
            log.warning("Bambu MQTT disconnected (reason %s); reconnecting", reason_code)

    @staticmethod
    def _merge(target: dict, update: dict) -> None:
        for key, value in update.items():
            if isinstance(value, dict) and isinstance(target.get(key), dict):
                BambuTelemetryAdapter._merge(target[key], value)
            else:
                target[key] = value

    def _on_message(self, _client: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage) -> None:
        try:
            report = json.loads(message.payload.decode("utf-8"))
            if isinstance(report, dict):
                with self._lock:
                    self._merge(self._report, report)
        except (UnicodeDecodeError, json.JSONDecodeError):
            log.warning("Ignoring malformed Bambu MQTT report")

    def _request_full_status(self) -> None:
        if not self.client or not self._connected or not self.report_topic:
            return
        self._sequence += 1
        self.client.publish(f"device/{self.serial}/request", json.dumps({
            "pushing": {"sequence_id": str(self._sequence), "command": "pushall"},
        }), qos=0)
        self._last_pushall = time.monotonic()

    @staticmethod
    def _number(value: Any, *, integer: bool = False) -> int | float | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            number = float(value)
            if not np.isfinite(number):
                return None
            return int(number) if integer else number
        except (TypeError, ValueError):
            return None

    def read(self, _printer: dict, _credential: dict | None = None) -> dict:
        if not self.client:
            return {"state": None}
        if not self._connected:
            return {"state": None, "raw": {"source": "bambu_lan_mqtt", "connected": False}}
        if self._connected and time.monotonic() - self._last_pushall >= 300:
            self._request_full_status()
        with self._lock:
            report = json.loads(json.dumps(self._report))
        printer_status = report.get("print") or {}
        if not printer_status:
            return {"state": None, "raw": {"source": "bambu_lan_mqtt", "connected": self._connected}}

        state_map = {
            "RUNNING": "printing", "PREPARE": "preparing", "PAUSE": "paused",
            "FINISH": "finished", "FAILED": "failed", "IDLE": "idle",
        }
        raw_state = str(printer_status.get("gcode_state") or "").upper()
        remaining_minutes = self._number(printer_status.get("mc_remaining_time"), integer=True)
        raw_fields = {key: printer_status.get(key) for key in (
            "gcode_state", "mc_percent", "mc_remaining_time", "nozzle_temper", "nozzle_target_temper",
            "bed_temper", "bed_target_temper", "layer_num", "total_layer_num", "z_height",
        ) if key in printer_status}
        return {
            "state": state_map.get(raw_state, raw_state.lower() or None),
            "nozzle_temp_c": self._number(printer_status.get("nozzle_temper")),
            "nozzle_target_c": self._number(printer_status.get("nozzle_target_temper")),
            "bed_temp_c": self._number(printer_status.get("bed_temper")),
            "bed_target_c": self._number(printer_status.get("bed_target_temper")),
            "progress_pct": self._number(printer_status.get("mc_percent")),
            "current_layer": self._number(printer_status.get("layer_num"), integer=True),
            "total_layers": self._number(printer_status.get("total_layer_num"), integer=True),
            "z_height_mm": self._number(printer_status.get("z_height")),
            "time_remaining_s": remaining_minutes * 60 if remaining_minutes is not None else None,
            "raw": {"source": "bambu_lan_mqtt", "serial_number": self.serial, "print": raw_fields},
        }

    def close(self) -> None:
        if self.client:
            self.client.disconnect()
            self.client.loop_stop()


def create_telemetry_adapter(printer: dict, credential: dict | None) -> PrinterTelemetryAdapter | BambuTelemetryAdapter:
    if printer.get("api_type") == "bambu":
        return BambuTelemetryAdapter(printer, credential)
    return PrinterTelemetryAdapter()


VISION_PROMPT = """You monitor a 3D printer camera. Compare the earlier reference frame with the current frame, using the telemetry as context. Identify only visible print failures such as spaghetti, detached/shifted print, severe layer failure, or a fire/smoke hazard. Camera movement and normal layer growth are not failures. Return only JSON: {\"status\":\"normal\"|\"warning\",\"confidence\":0..1,\"reason\":\"brief evidence from the image\"}. Do not infer a failure from missing visual detail."""


def analyze_with_gemini(reference: np.ndarray, current: np.ndarray, telemetry: dict) -> tuple[dict, str]:
    if not GEMINI_KEY:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    images = []
    for frame in (reference, current):
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
        if not ok: raise RuntimeError("Could not encode camera image")
        images.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(encoded).decode()}})
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    body = {"contents": [{"parts": [{"text": VISION_PROMPT + "\nTelemetry: " + str(telemetry)}, *images]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}}
    # Key in a header, not the URL, so it never lands in request logs or error messages.
    response = requests.post(endpoint, json=body, headers={"x-goog-api-key": GEMINI_KEY}, timeout=60); response.raise_for_status()
    return parse_gemini_result(response.json()["candidates"][0]["content"]["parts"][0]["text"]), GEMINI_MODEL


def parse_gemini_result(text: str) -> dict:
    """Validates Gemini's JSON against MonitoringResultSchema; raises ValueError otherwise."""
    result = json.loads(text)
    confidence = result.get("confidence") if isinstance(result, dict) else None
    if (not isinstance(result, dict) or result.get("status") not in ("normal", "warning")
            or isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1
            or not isinstance(result.get("reason"), str) or not result["reason"].strip()):
        raise ValueError("Gemini response did not match MonitoringResultSchema")
    return {"status": result["status"], "confidence": confidence, "reason": result["reason"][:1000]}


def analysis_due(score: float | None, now: float, last_analysis: float, last_trigger: float) -> tuple[bool, bool]:
    """Returns (run Gemini now, this run is a motion trigger). score is None on the first frame."""
    motion = score is not None and score >= MOTION_THRESHOLD and now - last_trigger >= MOTION_MIN_INTERVAL
    scheduled = now - last_analysis >= ANALYSIS_SECONDS
    return score is not None and (motion or scheduled), motion


def telegram_plan(mode: str, result: dict | None) -> tuple[bool, bool, bool]:
    """Returns (send a message, attach the photo, is a confident warning) for a snapshot mode."""
    warning = bool(result and result["status"] == "warning" and result["confidence"] >= 0.7)
    photo = mode == "all" or (mode == "gemini" and result is not None) or (mode == "warning" and warning)
    return photo or warning, photo, warning


def monitor_printer(printer: dict, credentials: dict | None, state: dict, telemetry_adapter: Any) -> None:
    now = datetime.now(timezone.utc)
    telemetry = telemetry_adapter.read(printer, credentials)

    # Tie telemetry, snapshots, and events to the currently printing job if available.
    jobs = rest("GET", "print_jobs", params={"printer_id": f"eq.{printer['id']}", "status": "eq.printing",
                                                    "select": "id", "limit": "1"}).json()
    job_id = jobs[0]["id"] if jobs else None
    sample = {"owner_id": printer["owner_id"], "printer_id": printer["id"], "print_job_id": job_id,
              "captured_at": now.isoformat(), **telemetry}
    rest("POST", "telemetry", params={"select": "id"}, json=sample, headers={"Prefer": "return=minimal"})

    profile_rows = rest("GET", "profiles", params={"id": f"eq.{printer['owner_id']}",
                      "select": "telegram_chat_id,telegram_snapshot_mode,telegram_include_telemetry", "limit": "1"}).json()
    profile = profile_rows[0] if profile_rows else {}
    telegram_chat_id = profile.get("telegram_chat_id")
    snapshot_mode = profile.get("telegram_snapshot_mode", "warning")
    include_telemetry = profile.get("telegram_include_telemetry", False)

    webcam = printer.get("webcam_url")
    if not webcam:
        return
    frame = camera_adapter(webcam).capture()
    analyzer = OpenCVMotionAnalyzer()
    score, ssim, _ = analyzer.compare(state.get("previous"), frame)
    if state.get("previous") is None:
        score = None

    # Store frames every poll so the existing monitoring page always has a fresh signed-URL target.
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok: raise RuntimeError("Could not encode camera image")
    image_bytes = encoded.tobytes()
    path = f"{printer['owner_id']}/{printer['id']}/{now.date().isoformat()}/{int(now.timestamp()*1000)}.jpg"
    storage_upload(path, image_bytes)
    rows = rest("POST", "snapshots", params={"select": "id"}, json={"owner_id": printer["owner_id"], "printer_id": printer["id"],
                "print_job_id": job_id, "storage_path": path, "captured_at": now.isoformat(), "diff_score": score,
                "ssim": ssim, "analyzed": False},
                headers={"Prefer": "return=representation"}).json()
    snapshot_id = rows[0]["id"]

    due, motion_trigger = analysis_due(score, time.time(), state.get("last_analysis", 0), state.get("last_trigger", 0))
    result = None
    event_id = None
    if due and GEMINI_KEY:
        # Count the attempt before the call: if Gemini or the insert fails, the next try waits for the
        # normal interval instead of calling (and billing) Gemini on every poll.
        state["last_analysis"] = time.time()
        if motion_trigger: state["last_trigger"] = time.time()
        try:
            result, model = analyze_with_gemini(state.get("analysis_reference", state["previous"]), frame, telemetry)
            reference_row = state.get("analysis_reference_id")
            event = {"owner_id": printer["owner_id"], "printer_id": printer["id"], "print_job_id": job_id,
                     "snapshot_id": snapshot_id, "reference_snapshot_id": reference_row, **result,
                     "model": model, "telemetry": telemetry}
            inserted = rest("POST", "monitoring_events", params={"select": "id"}, json=event,
                            headers={"Prefer": "return=representation"}).json()
            event_id = inserted[0]["id"] if inserted else None
            rest("PATCH", "snapshots", params={"id": f"eq.{snapshot_id}"}, json={"analyzed": True}, headers={"Prefer": "return=minimal"})
            state["analysis_reference"] = frame.copy()
            state["analysis_reference_id"] = snapshot_id
        except Exception:
            log.exception("Gemini analysis failed for %s", printer.get("name"))

    if telegram_chat_id:
        should_send, send_photo, warning = telegram_plan(snapshot_mode, result)
        if should_send:
            message = telegram_caption(printer, result if result is not None else None, telemetry, include_telemetry)
            try:
                if send_photo:
                    send_telegram(telegram_chat_id, message, image_bytes)
                else:
                    send_telegram(telegram_chat_id, message)
                if warning and event_id:
                    rest("PATCH", "monitoring_events", params={"id": f"eq.{event_id}"},
                         json={"alert_sent_at": datetime.now(timezone.utc).isoformat()},
                         headers={"Prefer": "return=minimal"})
            except Exception:
                log.exception("Telegram notification failed for %s", printer.get("name"))
    state["previous"] = frame


def load_printers() -> list[dict]:
    params = {"is_active": "eq.true", "select": "id,owner_id,name,api_type,base_url,webcam_url,serial_number"}
    params["id"] = f"in.({','.join(sorted(PRINTER_IDS))})"
    return rest("GET", "printers", params=params).json()


def run() -> None:
    # The service role bypasses RLS, so without a filter the worker would read every user's printers and credentials.
    if not PRINTER_IDS:
        raise SystemExit("PRINTER_IDS is empty. Set it to your own printer ID(s) in apps/worker/.env.")
    states: dict[str, dict] = {}
    telemetry_adapters: dict[str, tuple[tuple, Any]] = {}
    start_control_server()
    log.info("FilamentIQ LAN camera worker started (poll=%ss, printer filter=%s)", POLL_SECONDS,
             ",".join(sorted(PRINTER_IDS)))
    last_cleanup = 0.0
    while not STOP:
        if time.time() - last_cleanup >= 3600:
            last_cleanup = time.time()
            try:
                delete_old_data()
            except Exception:
                log.exception("Deleting old snapshots/telemetry failed; will retry in an hour")
        try:
            for printer in load_printers():
                if STOP: break
                with MONITORING_STATES_LOCK:
                    monitoring_enabled = MONITORING_STATES.get(printer["id"], MONITORING_DEFAULT_ENABLED)
                if not monitoring_enabled:
                    continue
                try:
                    credentials = rest("GET", "printer_credentials", params={"printer_id": f"eq.{printer['id']}", "select": "api_key,extra,updated_at", "limit": "1"}).json()
                    credential = credentials[0] if credentials else None
                    adapter_key = (printer.get("api_type"), printer.get("base_url"), printer.get("serial_number"), (credential or {}).get("updated_at"))
                    cached_adapter = telemetry_adapters.get(printer["id"])
                    if cached_adapter is None or cached_adapter[0] != adapter_key:
                        if cached_adapter and isinstance(cached_adapter[1], BambuTelemetryAdapter):
                            cached_adapter[1].close()
                        telemetry_adapter = create_telemetry_adapter(printer, credential)
                        telemetry_adapters[printer["id"]] = (adapter_key, telemetry_adapter)
                    else:
                        telemetry_adapter = cached_adapter[1]
                    monitor_printer(printer, credential, states.setdefault(printer["id"], {}), telemetry_adapter)
                except Exception:
                    log.exception("Monitoring failed for %s", printer.get("name", printer.get("id")))
        except Exception:
            log.exception("Could not load configured cameras from Supabase")
        for _ in range(POLL_SECONDS):
            if STOP: break
            time.sleep(1)
    for _, adapter in telemetry_adapters.values():
        if isinstance(adapter, BambuTelemetryAdapter):
            adapter.close()
    log.info("Worker stopped")


if __name__ == "__main__":
    run()
