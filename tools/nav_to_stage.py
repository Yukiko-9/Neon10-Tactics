#!/usr/bin/env python3
"""Remote state-machine navigator for Arknights on SpaceHPC MuMu 12.

Replaces blind Start-Sleep chains with a bounded OCR loop using zero-ADB
fast_cap.py + maafw_eye.py. Stops cleanly on the target stage drawer and
reports parsed natural Sanity as JSON.

Usage (on SpaceHPC):
  python -X utf8 C:\\Tools\\nav_to_stage.py --stage 6-5 --max-steps 12
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from typing import Any

ADB = r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe"
ADDR = "127.0.0.1:16384"
FAST_CAP = r"C:\Tools\fast_cap.py"
MAAFW_EYE = r"C:\Tools\maafw_eye.py"
TMP_FRAME = r"C:\Windows\Temp\nav_frame.jpg"


def _adb_connect() -> None:
    subprocess.run([ADB, "connect", ADDR], capture_output=True, check=False)


def _tap(x: int, y: int) -> None:
    subprocess.run(
        [ADB, "-s", ADDR, "shell", "input", "tap", str(int(x)), str(int(y))],
        capture_output=True,
        check=False,
    )


def _capture_and_ocr() -> list[dict[str, Any]]:
    subprocess.run(
        ["python", "-X", "utf8", FAST_CAP, "--out", TMP_FRAME, "--quality", "80"],
        capture_output=True,
        check=False,
    )
    proc = subprocess.run(
        ["python", "-X", "utf8", MAAFW_EYE, TMP_FRAME],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    out = proc.stdout or ""
    # Parse the first valid JSON object/array line (skipping nemu_connect noise)
    for line in reversed(out.splitlines()):
        s = line.strip()
        if s.startswith("JSON:"):
            s = s[5:].strip()
        if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
            try:
                data = json.loads(s)
                if isinstance(data, list):
                    return data
                if isinstance(data, dict):
                    for key in ("items", "results", "ocr", "tokens"):
                        if isinstance(data.get(key), list):
                            return data[key]
                    return [data]
            except json.JSONDecodeError:
                continue
    return []


def _item_text(it: dict[str, Any]) -> str:
    return str(it.get("text") or it.get("label") or "")


def _item_center(it: dict[str, Any]) -> tuple[int, int] | None:
    if "cx" in it and "cy" in it:
        return (int(it["cx"]), int(it["cy"]))
    box = it.get("box") or it.get("rect")
    if isinstance(box, (list, tuple)) and len(box) == 4:
        x, y, w, h = box
        return (int(x + w / 2), int(y + h / 2))
    return None


def _parse_sanity(texts: list[str]) -> tuple[int | None, int | None]:
    for txt in texts:
        m = re.search(r"(\d{1,3})\s*/\s*(\d{2,3})", txt)
        if m:
            cur, cap = int(m.group(1)), int(m.group(2))
            if 60 <= cap <= 250 and cur <= cap + 50:
                return (cur, cap)
    return (None, None)


def navigate(stage: str, max_steps: int = 12) -> dict[str, Any]:
    _adb_connect()
    target_norm = stage.strip().upper()
    for step in range(1, max_steps + 1):
        items = _capture_and_ocr()
        texts = [_item_text(i).strip() for i in items if _item_text(i).strip()]
        joined = " | ".join(texts).upper()

        if "MISSION FAILED" in joined or "任务失败" in joined:
            _tap(640, 360)
            time.sleep(3.5)
            continue

        if "MISSION RESULTS" in joined or "行动结束" in joined or "理智返还" in joined:
            _tap(640, 360)
            time.sleep(4.5)
            continue

        if "开始行动" in joined and target_norm in joined:
            cur, cap = _parse_sanity(texts)
            return {
                "ok": True,
                "stage": stage,
                "step": step,
                "sanity": cur,
                "max_sanity": cap,
            }

        # Look for stage label on map
        clicked = False
        for it in items:
            txt = _item_text(it).strip().upper()
            if txt == target_norm or f"OPERATION {target_norm}" in txt or txt.endswith(target_norm):
                ctr = _item_center(it)
                if ctr:
                    _tap(ctr[0], ctr[1])
                    clicked = True
                    time.sleep(2.2)
                    break
        if clicked:
            continue

        # Loading transition / animation
        time.sleep(2.5)

    return {
        "ok": False,
        "stage": stage,
        "error": f"Failed to reach {stage} drawer within {max_steps} steps",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="State-machine navigator to Arknights stage drawer")
    parser.add_argument("--stage", required=True, help="Target stage label, e.g. 6-5")
    parser.add_argument("--max-steps", type=int, default=12)
    args = parser.parse_args()
    result = navigate(args.stage, args.max_steps)
    print("JSON:" + json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
