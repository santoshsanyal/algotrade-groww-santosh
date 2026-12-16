"""Parse the collector / plan-builder log files into a table for the dashboard."""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ (DEBUG|INFO|WARNING|ERROR|CRITICAL) (.*)$")
NOISE = ("NotOpenSSLWarning", "warnings.warn(", "urllib3/__init__.py")
FRIENDLY = {"Ready to Groww!": "Connected to Groww.", "Socket connection successful": "Live data connection opened."}
COLS = ["time", "source", "level", "message"]


def classify(level: str, msg: str) -> str:
    if msg.startswith(("SIGNAL", "BREAKOUT", "PAPER")):
        return "SIGNAL"
    return {"WARNING": "WARNING", "ERROR": "ERROR", "CRITICAL": "ERROR"}.get(level, "INFO")


def parse(text: str, source: str) -> pd.DataFrame:
    rows: list[list] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or any(n in line for n in NOISE):
            continue
        m = LINE.match(line)
        if m:
            t, lvl, msg = m.groups()
            msg = FRIENDLY.get(msg.strip(), msg)
            rows.append([t, source, classify(lvl, msg), msg])
        elif line.strip() in FRIENDLY:
            rows.append([rows[-1][0] if rows else "", source, "INFO", FRIENDLY[line.strip()]])
        elif rows:  # traceback or wrapped text: attach to the previous entry
            rows[-1][3] += "\n" + line
            if line.startswith(("Traceback", "RuntimeError", "Exception")) or "Error" in line.split(":")[0]:
                rows[-1][2] = "ERROR"
        else:
            rows.append(["", source, "ERROR" if "Error" in line else "INFO", line])
    return pd.DataFrame(rows, columns=COLS)


def tail_lines(path: Path, n: int, max_bytes: int = 2_000_000) -> list[str]:
    """The last n lines of a text file, reading at most max_bytes from its end (log files can grow large)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="ignore").splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]          # the first line is probably cut in the middle
    return lines[-n:] if n else lines


def load(paths: dict[str, Path], max_lines: int = 3000) -> pd.DataFrame:
    frames = []
    for source, p in paths.items():
        lines = tail_lines(Path(p), max_lines, max_bytes=max(200_000, max_lines * 400))
        if not lines:
            continue
        frames.append(parse("\n".join(lines), source))
    if not frames:
        return pd.DataFrame(columns=COLS)
    df = pd.concat(frames, ignore_index=True)
    return df.iloc[::-1].sort_values("time", ascending=False, kind="stable").reset_index(drop=True)
