#!/usr/bin/env python3
# coding=utf-8
"""Check CCTV camera reachability and write reports.

Usage:
    python main.py                 # check cameras listed in cams/cameras.txt
    python main.py CDUcameras.txt  # check IPs listed in cams/CDUcameras.txt
"""
from __future__ import annotations

import argparse
import csv
import logging
import platform
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CAM_DIR = BASE_DIR / "cams"
DETAILS_FILE = CAM_DIR / "camdetails.csv"
DEFAULT_LIST = "cameras.txt"
MAX_WORKERS = 40
PING_TIMEOUT_SECONDS = 3
RETRIES = 1

FIELDS = ("Camera Name", "Area", "IP Address", "Location")


def load_camera_details(path: Path = DETAILS_FILE) -> list[dict[str, str]]:
    """Load and validate camera records from the CSV."""
    cameras: list[dict[str, str]] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        for line_number, row in enumerate(reader, start=1):
            if not row or all(not cell.strip() for cell in row):
                continue
            if len(row) < 4:
                logging.warning("Skipping incomplete CSV row %s: %s", line_number, row)
                continue
            record = dict(zip(FIELDS, (cell.strip() for cell in row[:4])))
            if not record["IP Address"]:
                logging.warning("Skipping row %s with no IP address", line_number)
                continue
            cameras.append(record)
    return cameras


def load_ip_filter(filename: str | None) -> set[str] | None:
    """Return IPs in a camera list, or None to check every camera."""
    if not filename:
        return None
    list_path = CAM_DIR / filename
    if not list_path.is_file():
        raise FileNotFoundError(f"Camera list not found: {list_path}")
    with list_path.open(encoding="utf-8-sig") as handle:
        return {line.strip() for line in handle if line.strip() and not line.strip().startswith("#")}


def ping_camera(ip: str) -> tuple[bool, str]:
    """Return (reachable, message), using a bounded timeout and optional retry."""
    is_windows = platform.system().lower() == "windows"
    command = ["ping", "-n", "1", ip] if is_windows else ["ping", "-c", "1", "-W", str(PING_TIMEOUT_SECONDS), ip]
    for attempt in range(RETRIES + 1):
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=PING_TIMEOUT_SECONDS + 2,
            )
            if result.returncode == 0:
                return True, "Reachable"
        except subprocess.TimeoutExpired:
            pass
        except OSError as exc:
            return False, f"Ping error: {exc}"
    return False, "No response (after retry)" if RETRIES else "No response"


def check_camera(camera: dict[str, str]) -> dict[str, Any]:
    reachable, message = ping_camera(camera["IP Address"])
    return {**camera, "Status": "OK" if reachable else "FAILED", "Details": message}


def write_reports(results: list[dict[str, Any]], output_dir: Path = BASE_DIR) -> tuple[Path, Path]:
    timestamp = datetime.now()
    stem = f"CCTV-{timestamp:%Y-%m-%d_%H-%M-%S}"
    txt_path = output_dir / f"{stem}.txt"
    csv_path = output_dir / f"{stem}.csv"
    failed = [item for item in results if item["Status"] == "FAILED"]

    # Keep the familiar plain-text report format for compatibility.
    with txt_path.open("w", encoding="utf-8") as handle:
        handle.write(f"CCTV connectivity report - {timestamp:%Y-%m-%d %H:%M:%S}\n")
        handle.write(f"Checked: {len(results)} | Failed: {len(failed)}\n\n")
        if not failed:
            handle.write("No cameras failed the connectivity check.\n")
        for camera in failed:
            handle.write(" | ".join(f"{field}: {camera[field]}" for field in FIELDS))
            handle.write(f" | Status: {camera['Status']} | {camera['Details']}\n\n")

    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[*FIELDS, "Status", "Details", "Checked At"])
        writer.writeheader()
        for camera in results:
            writer.writerow({**camera, "Checked At": timestamp.isoformat(timespec="seconds")})

    return txt_path, csv_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Check CCTV camera IP connectivity.")
    parser.add_argument("camera_list", nargs="?", default=DEFAULT_LIST,
                        help="IP list filename inside cams/ (default: cameras.txt)")
    parser.add_argument("--workers", type=int, default=MAX_WORKERS,
                        help=f"Maximum concurrent checks (default: {MAX_WORKERS})")
    parser.add_argument("--all", action="store_true",
                        help="Check all cameras in camdetails.csv, ignoring the IP list")
    args = parser.parse_args()

    if args.workers < 1:
        parser.error("--workers must be at least 1")

    try:
        cameras = load_camera_details()
        ip_filter = None if args.all else load_ip_filter(args.camera_list)
    except (OSError, csv.Error) as exc:
        logging.error("Could not load camera data: %s", exc)
        return 1

    if ip_filter is not None:
        cameras = [camera for camera in cameras if camera["IP Address"] in ip_filter]
    if not cameras:
        logging.warning("No cameras selected. Check the camera list and CSV.")
        return 0

    print(f"Checking {len(cameras)} cameras with up to {args.workers} workers...")
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(args.workers, len(cameras))) as executor:
        futures = {executor.submit(check_camera, camera): camera for camera in cameras}
        for future in as_completed(futures):
            camera = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # keep a failure from stopping the full scan
                result = {**camera, "Status": "FAILED", "Details": f"Unexpected error: {exc}"}
            results.append(result)
            print(f"{result['Status']:6} {camera['IP Address']} - {camera['Camera Name']}")

    results.sort(key=lambda item: item["IP Address"])
    failed = sum(item["Status"] == "FAILED" for item in results)
    try:
        txt_report, csv_report = write_reports(results)
    except OSError as exc:
        logging.error("Could not write report: %s", exc)
        return 1

    print(f"Finished: {len(results)} checked, {failed} failed.")
    print(f"Text report: {txt_report.name}")
    print(f"CSV report:  {csv_report.name}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    raise SystemExit(main())
