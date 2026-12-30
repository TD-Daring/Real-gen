# -*- coding: utf-8 -*-
"""
⚡ SPYRO AUTO-UPDATER LOADER — Render Edition (boot.py) ⚡
Har Render Web Service par sirf 1 baar deploy karna hai.
- Binds $PORT with Flask (/ & /health for GET/HEAD so UptimeRobot keeps it awake)
- Pulls latest worker_core.py from GitHub raw URL
- Syncs with MasterBot heartbeat, remote /update, and start/stop signals
"""

import os
import sys
import time
import signal
import threading
import subprocess
import requests
from flask import Flask, jsonify

# ==================== WORKER CONFIG (SET IN RENDER ENV) ====================
BOT_NAME = os.environ.get("BOT_NAME", "bot1").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE").strip()

# MasterBot Settings
MASTER_BASE_URL = os.environ.get("MASTER_BASE_URL", "https://masterbot-xc45.onrender.com").rstrip("/")
MASTER_API_SECRET = os.environ.get("MASTER_API_SECRET", "").strip()

# GitHub Single Source of Truth (Raw URL of worker_core.py)
WORKER_RAW_URL = os.environ.get(
    "WORKER_RAW_URL",
    "https://raw.githubusercontent.com/USERNAME/REPO/main/worker_core.py"
).strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()  # Sirf private repo ke liye

# Render automatically sets PORT env var
PORT = int(os.environ.get("PORT", "10000"))
HEARTBEAT_INTERVAL = 15  # Seconds
# ===========================================================================

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_WORKER_PATH = os.path.join(CURRENT_DIR, "worker_runtime.py")

_proc_lock = threading.Lock()
_worker_proc = None
_current_version = None
_desired_action = "start"  # "start" | "stop"
_stop_all = False

app = Flask(__name__)


@app.route("/", methods=["GET", "HEAD"])
@app.route("/health", methods=["GET", "HEAD"])
def health_check():
    with _proc_lock:
        running = _worker_proc is not None and _worker_proc.poll() is None
    return jsonify({
        "ok": True,
        "bot_name": BOT_NAME,
        "running": running,
        "version": _current_version or 0
    })


def _run_http_server():
    app.run(host="0.0.0.0", port=PORT, debug=False, use_reloader=False)


def _download_worker_script() -> bool:
    """GitHub raw URL se latest worker_core.py download karke save karta hai."""
    headers = {"Cache-Control": "no-cache"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"
    try:
        sep = "&" if "?" in WORKER_RAW_URL else "?"
        url = f"{WORKER_RAW_URL}{sep}t={int(time.time())}"
        r = requests.get(url, headers=headers, timeout=20)
        if r.status_code == 200 and len(r.text.strip()) > 100:
            code = r.text
            # Placeholders replace karein agar script mein maujood hon
            code = code.replace('TELEGRAM_BOT_TOKEN = "YOUR_BOT_TOKEN_HERE"', f'TELEGRAM_BOT_TOKEN = "{TELEGRAM_BOT_TOKEN}"')
            code = code.replace('BOT_NAME = "bot1"', f'BOT_NAME = "{BOT_NAME}"')
            tmp = LOCAL_WORKER_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(code)
            os.replace(tmp, LOCAL_WORKER_PATH)
            print(f"[BOOT:{BOT_NAME}] ✅ Latest worker_core.py downloaded!", flush=True)
            return True
        print(f"[BOOT:{BOT_NAME}] ⚠️ GitHub download failed: HTTP {r.status_code}", flush=True)
    except Exception as e:
        print(f"[BOOT:{BOT_NAME}] ⚠️ Download error: {e}", flush=True)
    return os.path.exists(LOCAL_WORKER_PATH)


def _stop_worker():
    global _worker_proc
    with _proc_lock:
        if _worker_proc and _worker_proc.poll() is None:
            print(f"[BOOT:{BOT_NAME}] 🛑 Stopping worker process...", flush=True)
            try:
                _worker_proc.terminate()
                _worker_proc.wait(timeout=8)
            except Exception:
                try:
                    _worker_proc.kill()
                except Exception:
                    pass
        _worker_proc = None


def _start_worker():
    global _worker_proc
    with _proc_lock:
        if _worker_proc and _worker_proc.poll() is None:
            return
        if not os.path.exists(LOCAL_WORKER_PATH):
            if not _download_worker_script():
                return
        env = os.environ.copy()
        env["BOT_NAME"] = BOT_NAME
        env["TELEGRAM_BOT_TOKEN"] = TELEGRAM_BOT_TOKEN
        env["MASTER_REPORT_URL"] = f"{MASTER_BASE_URL}/report"
        env["MASTER_API_SECRET"] = MASTER_API_SECRET

        print(f"[BOOT:{BOT_NAME}] 🚀 Starting worker_runtime.py...", flush=True)
        _worker_proc = subprocess.Popen(
            [sys.executable, "-u", LOCAL_WORKER_PATH],
            env=env
        )


def _heartbeat_loop():
    """Har 15 sec mein MasterBot ko heartbeat bhejta hai aur remote commands sunta hai."""
    global _current_version, _desired_action
    report_url = f"{MASTER_BASE_URL}/report"

    while not _stop_all:
        try:
            with _proc_lock:
                running = _worker_proc is not None and _worker_proc.poll() is None

            payload = {
                "secret": MASTER_API_SECRET,
                "bot_name": BOT_NAME,
                "event": "heartbeat",
                "running": running,
                "version": _current_version or 0
            }
            r = requests.post(report_url, json=payload, timeout=8)
            if r.status_code == 200:
                data = r.json()
                action = data.get("action", "continue")
                remote_ver = data.get("update_version", 0)

                # Remote /update trigger check
                if _current_version is None:
                    _current_version = remote_ver
                elif remote_ver > _current_version:
                    print(f"[BOOT:{BOT_NAME}] 🔄 Update signal received (v{_current_version} -> v{remote_ver})!", flush=True)
                    _current_version = remote_ver
                    _stop_worker()
                    if _download_worker_script() and _desired_action == "start":
                        _start_worker()
                    time.sleep(HEARTBEAT_INTERVAL)
                    continue

                # Remote start/stop control check
                if action == "stop":
                    if _desired_action != "stop":
                        print(f"[BOOT:{BOT_NAME}] 🛑 Remote STOP received from MasterBot.", flush=True)
                    _desired_action = "stop"
                    _stop_worker()
                elif action in ("start", "continue"):
                    if _desired_action != "start":
                        print(f"[BOOT:{BOT_NAME}] 🟢 Remote START received from MasterBot.", flush=True)
                    _desired_action = "start"
                    _start_worker()
        except Exception as e:
            print(f"[BOOT:{BOT_NAME}] ⚠️ Heartbeat error: {e}", flush=True)

        time.sleep(HEARTBEAT_INTERVAL)


def _handle_exit(signum, frame):
    global _stop_all
    _stop_all = True
    _stop_worker()
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _handle_exit)
    signal.signal(signal.SIGINT, _handle_exit)

    print(f"⚡ SPYRO RENDER BOOT LOADER [{BOT_NAME}] listening on 0.0.0.0:{PORT}", flush=True)
    # Render port check ke liye Flask server sabse pehle start karein
    threading.Thread(target=_run_http_server, daemon=True).start()

    _download_worker_script()
    _start_worker()

    threading.Thread(target=_heartbeat_loop, daemon=True).start()

    # Watchdog: crash hone par 10s baad auto-restart
    while not _stop_all:
        time.sleep(5)
        if _desired_action == "start":
            with _proc_lock:
                crashed = _worker_proc is None or _worker_proc.poll() is not None
            if crashed:
                print(f"[BOOT:{BOT_NAME}] ⚠️ Worker stopped unexpectedly — restarting in 10s...", flush=True)
                time.sleep(10)
                if _desired_action == "start" and not _stop_all:
                    _start_worker()
