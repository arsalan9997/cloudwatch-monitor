import os
import time
import threading
import secrets
import logging
from datetime import datetime, timezone

import boto3
import psutil
from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, jsonify, render_template, request, redirect, url_for, session, flash

APP_NAME = "MUDASSIR ARSALAN – LIVE SERVER MONITORING DASHBOARD"
INSTANCE_ID = os.getenv("EC2_INSTANCE_ID", "").strip()
AWS_REGION = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "ap-south-1"))
ADMIN_PASSWORD = os.environ["DASHBOARD_PASSWORD"]
SECRET_KEY = os.environ["FLASK_SECRET_KEY"]
MAX_TEST_SECONDS = int(os.getenv("MAX_CPU_TEST_SECONDS", "60"))
MAX_CPU_DUTY = min(float(os.getenv("MAX_CPU_DUTY", "0.35")), 0.40)

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "0") == "1")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mudassir-monitor")

_net_previous = None
_net_lock = threading.Lock()
_cpu_test_lock = threading.Lock()
_cpu_test_stop = threading.Event()
_cpu_test_thread = None
_cpu_test_state = {"running": False, "started_at": None, "ends_at": None, "duration": 0}
_started_monotonic = time.monotonic()

def login_required(fn):
    from functools import wraps
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("authenticated"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def csrf_ok():
    supplied = request.headers.get("X-CSRF-Token", "")
    return bool(session.get("csrf_token")) and secrets.compare_digest(supplied, session["csrf_token"])

def get_network_rates():
    global _net_previous
    now = time.monotonic()
    counters = psutil.net_io_counters()
    current = (now, counters.bytes_recv, counters.bytes_sent)
    with _net_lock:
        previous = _net_previous
        _net_previous = current
    if not previous:
        return {"rx_bytes_sec": 0, "tx_bytes_sec": 0}
    elapsed = max(now - previous[0], 0.001)
    return {
        "rx_bytes_sec": max(0, (counters.bytes_recv - previous[1]) / elapsed),
        "tx_bytes_sec": max(0, (counters.bytes_sent - previous[2]) / elapsed)
    }

def get_cloudwatch_data():
    result = {"enabled": False, "instance_id": INSTANCE_ID or None, "region": AWS_REGION,
              "metrics": {}, "alarms": [], "error": None}
    if not INSTANCE_ID:
        result["error"] = "Set EC2_INSTANCE_ID to enable instance-specific CloudWatch metrics."
        return result
    try:
        cw = boto3.client("cloudwatch", region_name=AWS_REGION)
        end = datetime.now(timezone.utc)
        start = end.timestamp() - 900
        queries = []
        metric_names = ["CPUUtilization", "NetworkIn", "NetworkOut", "StatusCheckFailed"]
        for idx, name in enumerate(metric_names):
            queries.append({
                "Id": f"m{idx}", "MetricStat": {
                    "Metric": {"Namespace": "AWS/EC2", "MetricName": name,
                               "Dimensions": [{"Name": "InstanceId", "Value": INSTANCE_ID}]},
                    "Period": 60, "Stat": "Average"
                }, "ReturnData": True
            })
        response = cw.get_metric_data(MetricDataQueries=queries, StartTime=datetime.fromtimestamp(start, timezone.utc),
                                      EndTime=end, ScanBy="TimestampDescending")
        for item in response.get("MetricDataResults", []):
            result["metrics"][item["Id"]] = {
                "label": metric_names[int(item["Id"][1:])],
                "value": item.get("Values", [None])[0],
                "timestamp": item.get("Timestamps", [None])[0].isoformat() if item.get("Timestamps") else None
            }
        alarms = cw.describe_alarms(AlarmTypes=["MetricAlarm", "CompositeAlarm"], MaxRecords=50)
        for alarm in alarms.get("MetricAlarms", []):
            result["alarms"].append({"name": alarm["AlarmName"], "state": alarm["StateValue"],
                                     "reason": alarm.get("StateReason", "")[:300]})
        for alarm in alarms.get("CompositeAlarms", []):
            result["alarms"].append({"name": alarm["AlarmName"], "state": alarm["StateValue"],
                                     "reason": alarm.get("StateReason", "")[:300]})
        result["enabled"] = True
    except (BotoCoreError, ClientError, Exception) as exc:
        log.warning("CloudWatch request failed: %s", exc)
        result["error"] = str(exc)[:300]
    return result

def cpu_load_worker(duration, duty):
    deadline = time.monotonic() + duration
    # One bounded worker, with a capped busy/sleep duty cycle. Stop event always wins.
    cycle_seconds = 0.10
    work_seconds = cycle_seconds * duty
    while time.monotonic() < deadline and not _cpu_test_stop.is_set():
        work_until = min(deadline, time.monotonic() + work_seconds)
        x = 0
        while time.monotonic() < work_until and not _cpu_test_stop.is_set():
            x = (x * 1664525 + 1013904223) & 0xFFFFFFFF
        remaining = cycle_seconds - work_seconds
        _cpu_test_stop.wait(min(remaining, max(0, deadline - time.monotonic())))

def run_cpu_test(duration):
    global _cpu_test_thread
    with _cpu_test_lock:
        if _cpu_test_state["running"]:
            return False
        _cpu_test_stop.clear()
        now = time.time()
        _cpu_test_state.update(running=True, started_at=now, ends_at=now + duration, duration=duration)
        def runner():
            try:
                cpu_load_worker(duration, MAX_CPU_DUTY)
            finally:
                with _cpu_test_lock:
                    _cpu_test_state.update(running=False, ends_at=None)
        _cpu_test_thread = threading.Thread(target=runner, daemon=True, name="bounded-cpu-test")
        _cpu_test_thread.start()
        return True

@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'self' https://cdn.jsdelivr.net; script-src 'self' https://cdn.jsdelivr.net; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'"
    return response

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if secrets.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD):
            session.clear()
            session["authenticated"] = True
            session["csrf_token"] = secrets.token_urlsafe(32)
            return redirect(url_for("dashboard"))
        flash("Incorrect dashboard password.", "error")
    return render_template("login.html", title=APP_NAME)

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    if not csrf_ok():
        return "Invalid CSRF token", 403
    session.clear()
    return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    return render_template("index.html", title=APP_NAME, csrf_token=session["csrf_token"])

@app.get("/api/metrics")
@login_required
def api_metrics():
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    cpu = psutil.cpu_percent(interval=0.15)
    load = os.getloadavg() if hasattr(os, "getloadavg") else [0, 0, 0]
    net = get_network_rates()
    boot = psutil.boot_time()
    uptime = max(0, time.time() - boot)
    cloudwatch = get_cloudwatch_data()
    with _cpu_test_lock:
        cpu_test = dict(_cpu_test_state)
    return jsonify({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "server": {"hostname": __import__("socket").gethostname(), "status": "ONLINE",
                   "uptime_seconds": uptime, "uptime_percent": None,
                   "platform": __import__("platform").platform()},
        "cpu": {"percent": cpu, "load_1m": load[0], "cores": psutil.cpu_count()},
        "memory": {"percent": vm.percent, "used_bytes": vm.used, "total_bytes": vm.total,
                   "available_bytes": vm.available},
        "disk": {"percent": disk.percent, "used_bytes": disk.used, "total_bytes": disk.total,
                 "free_bytes": disk.free},
        "network": {"rx_bytes_sec": net["rx_bytes_sec"], "tx_bytes_sec": net["tx_bytes_sec"],
                    "bytes_recv_total": psutil.net_io_counters().bytes_recv,
                    "bytes_sent_total": psutil.net_io_counters().bytes_sent},
        "alerts": [
            {"name": "High CPU Load", "active": cpu >= 85, "value": round(cpu, 1), "threshold": 85},
            {"name": "High Memory Usage", "active": vm.percent >= 90, "value": round(vm.percent, 1), "threshold": 90},
            {"name": "Low Disk Space", "active": disk.percent >= 90, "value": round(disk.percent, 1), "threshold": 90},
            {"name": "Server Offline", "active": False, "value": "API reachable", "threshold": None}
        ],
        "cloudwatch": cloudwatch,
        "cpu_test": cpu_test
    })

@app.post("/api/cpu-test/start")
@login_required
def cpu_test_start():
    if not csrf_ok():
        return jsonify({"error": "Invalid CSRF token"}), 403
    payload = request.get_json(silent=True) or {}
    try:
        duration = int(payload.get("duration", 30))
    except (TypeError, ValueError):
        return jsonify({"error": "Duration must be an integer."}), 400
    if duration < 5 or duration > MAX_TEST_SECONDS:
        return jsonify({"error": f"Duration must be between 5 and {MAX_TEST_SECONDS} seconds."}), 400
    if not run_cpu_test(duration):
        return jsonify({"error": "A CPU test is already running."}), 409
    return jsonify({"ok": True, "duration": duration, "duty_cycle_cap": MAX_CPU_DUTY})

@app.post("/api/cpu-test/stop")
@login_required
def cpu_test_stop():
    if not csrf_ok():
        return jsonify({"error": "Invalid CSRF token"}), 403
    _cpu_test_stop.set()
    return jsonify({"ok": True, "message": "Stop signal sent."})

@app.errorhandler(500)
def server_error(_):
    log.exception("Unhandled server error")
    return jsonify({"error": "Internal server error"}), 500

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
