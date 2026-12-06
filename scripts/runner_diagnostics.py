#!/usr/bin/env python3
"""Periodically record lightweight Linux runner resource diagnostics."""

import argparse
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path


def _total_jiffies(proc_root):
    try:
        fields = (Path(proc_root) / "stat").read_text().splitlines()[0].split()[1:]
        return sum(int(value) for value in fields)
    except (OSError, IndexError, ValueError):
        return 0


def _processes(proc_root):
    processes = {}
    try:
        entries = list(Path(proc_root).iterdir())
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        return processes
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            closing = stat.rfind(")")
            fields = stat[closing + 2 :].split()
            name = (entry / "comm").read_text().strip()
            rss = int(fields[21]) * page_size
            processes[int(entry.name)] = (name, int(fields[11]) + int(fields[12]), rss)
        except (OSError, IndexError, ValueError):
            continue
    return processes


def snapshot(proc_root="/proc", previous=None, elapsed=1.0):
    proc_root = Path(proc_root)
    current = _processes(proc_root)
    total = _total_jiffies(proc_root)
    total_delta = total - (previous[0] if previous else total)
    top = []
    for pid, (name, cpu, rss) in current.items():
        old = previous[1].get(pid) if previous else None
        cpu_percent = 0.0
        if old and total_delta > 0:
            cpu_percent = round(max(0.0, (cpu - old[1]) / total_delta * 100), 2)
        top.append({"pid": pid, "name": name, "cpu_percent": cpu_percent, "rss_bytes": rss})
    try:
        load = list(os.getloadavg())
    except (OSError, AttributeError):
        load = []
    memory = {}
    try:
        for line in (proc_root / "meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            memory[key] = int(value.strip().split()[0]) * 1024
    except (OSError, ValueError):
        memory = {}
    result = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "process_count": len(current),
        "load": load,
        "memory_bytes": {key: memory[key] for key in ("MemTotal", "MemAvailable") if key in memory},
        "top_cpu": sorted(top, key=lambda item: item["cpu_percent"], reverse=True)[:10],
        "top_rss": sorted(top, key=lambda item: item["rss_bytes"], reverse=True)[:10],
    }
    return result, (total, current)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=float, default=15.0)
    parser.add_argument("--output", default=os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "runner-diagnostics.jsonl"))
    parser.add_argument("--termination-metadata", default="")
    args = parser.parse_args()
    stopping = threading.Event()
    termination_signal = None

    def stop(signum, _frame):
        nonlocal termination_signal
        termination_signal = signum
        stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    previous = None
    output = Path(args.output)
    if output.exists() and not output.is_file():
        print(f"runner diagnostics output is not a regular file: {output}", file=sys.stderr, flush=True)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and output.stat().st_size and not output.read_bytes().endswith(b"\n"):
        with output.open("a", encoding="utf-8") as stream:
            stream.write("\n")
            stream.flush()
    with output.open("a", encoding="utf-8") as stream:
        print(f"runner diagnostics started at {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}", flush=True)

        def write_snapshot():
            nonlocal previous
            result, previous = snapshot(previous=previous, elapsed=args.interval)
            line = json.dumps(result, sort_keys=True)
            print(line, flush=True)
            stream.write(line + "\n")
            stream.flush()

        write_snapshot()
        while not stopping.wait(args.interval):
            write_snapshot()
        if args.termination_metadata:
            try:
                metadata_path = Path(args.termination_metadata)
                metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
            except (OSError, json.JSONDecodeError):
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            record = {
                "type": "termination_metadata",
                **metadata,
                "signal": signal.Signals(termination_signal).name if termination_signal else None,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            stream.write(json.dumps(record, sort_keys=True) + "\n")
            stream.flush()
            result, previous = snapshot(previous=previous, elapsed=args.interval)
            result["final"] = True
            stream.write(json.dumps(result, sort_keys=True) + "\n")
            stream.flush()
            print(json.dumps(result, sort_keys=True), flush=True)
        else:
            write_snapshot()


if __name__ == "__main__":
    main()
