"""System metrics HTTP API for Home Assistant add-on (psutil-based)."""

from __future__ import annotations

import json
import os
import platform
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

app = FastAPI(title="System Metrics API", version="1.0.0")
security = HTTPBearer(auto_error=False)

OPTIONS_PATH = Path("/data/options.json")


def load_options() -> dict[str, Any]:
    if OPTIONS_PATH.is_file():
        try:
            return json.loads(OPTIONS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {
        "port": int(os.environ.get("PORT", "8099")),
        "auth_token": os.environ.get("AUTH_TOKEN", ""),
        "max_processes": int(os.environ.get("MAX_PROCESSES", "40")),
        "cpu_interval": float(os.environ.get("CPU_INTERVAL", "0.25")),
    }


def verify_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> None:
    opts = load_options()
    token = (opts.get("auth_token") or "").strip()
    if not token:
        return
    if credentials is None or credentials.credentials != token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/metrics")
def metrics_full(_: None = Depends(verify_auth)) -> JSONResponse:
    return JSONResponse(content=collect_metrics())


@app.get("/api/v1/metrics/summary")
def metrics_summary(_: None = Depends(verify_auth)) -> JSONResponse:
    full = collect_metrics()
    return JSONResponse(
        content={
            "timestamp": full["timestamp"],
            "cpu_percent": full["cpu"]["percent_total"],
            "memory_percent": full["memory"]["percent"],
            "disk_root_percent": _root_disk_percent(full["disk"]["partitions"]),
            "process_count": full["processes"]["count"],
        }
    )


def collect_metrics() -> dict[str, Any]:
    opts = load_options()
    max_procs = max(1, min(int(opts.get("max_processes", 40)), 200))
    cpu_interval = max(0.0, min(float(opts.get("cpu_interval", 0.25)), 5.0))

    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    # CPU (blocking interval for meaningful % on first call after idle)
    cpu_total = psutil.cpu_percent(interval=cpu_interval)
    per_cpu = psutil.cpu_percent(interval=None, percpu=True)
    cpu_times = psutil.cpu_times()._asdict()
    try:
        load_avg = list(psutil.getloadavg())
    except (AttributeError, OSError):
        load_avg = None

    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()

    partitions: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        partitions.append(
            {
                "device": part.device,
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "total_bytes": usage.total,
                "used_bytes": usage.used,
                "free_bytes": usage.free,
                "percent_used": round(usage.percent, 2),
            }
        )

    net = psutil.net_io_counters()
    net_stats: dict[str, Any] | None = None
    if net:
        net_stats = {
            "bytes_sent": net.bytes_sent,
            "bytes_recv": net.bytes_recv,
            "packets_sent": net.packets_sent,
            "packets_recv": net.packets_recv,
            "errin": net.errin,
            "errout": net.errout,
            "dropin": net.dropin,
            "dropout": net.dropout,
        }

    # Prime CPU counters, then sample per-process (matches psutil recommendations).
    psutil.cpu_percent(interval=None)
    time.sleep(min(cpu_interval, 0.2))

    proc_rows: list[dict[str, Any]] = []
    for p in psutil.process_iter(["pid", "name", "memory_percent", "memory_info", "status"]):
        try:
            cpu_p = p.cpu_percent(interval=None)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        info = p.info
        rss = None
        if info.get("memory_info"):
            rss = info["memory_info"].rss
        proc_rows.append(
            {
                "pid": info.get("pid"),
                "name": info.get("name") or "?",
                "cpu_percent": round(cpu_p or 0.0, 2),
                "memory_percent": round(info.get("memory_percent") or 0.0, 2),
                "rss_bytes": rss,
                "status": str(info.get("status") or ""),
            }
        )
    proc_rows.sort(key=lambda r: r["cpu_percent"], reverse=True)
    proc_rows = proc_rows[:max_procs]

    boot = psutil.boot_time()

    users = []
    try:
        for u in psutil.users():
            users.append(
                {
                    "name": u.name,
                    "terminal": u.terminal,
                    "host": u.host,
                    "started": u.started,
                }
            )
    except (psutil.Error, OSError):
        pass

    temps: dict[str, list[dict[str, Any]]] | None = None
    try:
        raw = psutil.sensors_temperatures()
        if raw:
            temps = {}
            for name, entries in raw.items():
                temps[name] = [
                    {
                        "label": e.label or "",
                        "current_c": e.current,
                        "high": e.high,
                        "critical": e.critical,
                    }
                    for e in entries
                ]
    except (AttributeError, OSError):
        temps = None

    fans: dict[str, list[dict[str, Any]]] | None = None
    try:
        raw_f = psutil.sensors_fans()
        if raw_f:
            fans = {
                name: [{"label": e.label or "", "rpm": e.current} for e in entries]
                for name, entries in raw_f.items()
            }
    except (AttributeError, OSError):
        fans = None

    return {
        "timestamp": now,
        "host": {
            "hostname": platform.node(),
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "boot_time_unix": boot,
            "uptime_seconds": int(time.time() - boot),
        },
        "cpu": {
            "percent_total": round(cpu_total, 2),
            "percent_per_cpu": [round(x, 2) for x in per_cpu],
            "logical_count": psutil.cpu_count(logical=True),
            "physical_count": psutil.cpu_count(logical=False),
            "frequency_mhz": _cpu_freq_mhz(),
            "times": {k: round(v, 4) for k, v in cpu_times.items() if isinstance(v, (int, float))},
            "load_average": load_avg,
        },
        "memory": {
            "total_bytes": vm.total,
            "available_bytes": vm.available,
            "used_bytes": vm.used,
            "percent": round(vm.percent, 2),
            "swap_total_bytes": swap.total,
            "swap_used_bytes": swap.used,
            "swap_percent": round(swap.percent, 2) if swap.total else 0.0,
        },
        "disk": {"partitions": partitions},
        "network": net_stats,
        "processes": {"count": len(psutil.pids()), "top_by_cpu": proc_rows},
        "users": users,
        "sensors": {"temperatures": temps, "fans": fans},
    }


def _root_disk_percent(partitions: list[dict[str, Any]]) -> float | None:
    if not partitions:
        return None
    root_keys = ("/", "C:\\", "C:/")
    for p in partitions:
        mp = p.get("mountpoint") or ""
        if mp in root_keys or mp.rstrip("\\").upper() == "C:":
            return p.get("percent_used")
    return partitions[0].get("percent_used")


def _cpu_freq_mhz() -> float | None:
    try:
        f = psutil.cpu_freq()
        if f and f.current:
            return round(f.current, 2)
    except (FileNotFoundError, OSError, NotImplementedError):
        pass
    return None
