#!/usr/bin/env python3
"""Host-side launcher that runs a skill script in headless Blender and prints its JSON result.

Runs in standard system Python (3.9+, no bpy required).
Blender discovery order: $BLENDER_EXE -> PATH -> standard OS install locations (newest version wins).
Strips the "@@JSON@@" marker from script output; --which and --expr emit plain text.
Exits nonzero if Blender exits nonzero OR if any emitted JSON record reports "ok": false.

Usage:
  python3 run_in_blender.py --which
  python3 run_in_blender.py [--blend FILE] [--user-prefs] SCRIPT.py [-- script args...]
  python3 run_in_blender.py [--blend FILE] --expr "import bpy; print(bpy.app.version_string)"

Exit codes: 0 success, 1 script/invocation/record error, 2 Blender executable not found.
"""
from __future__ import annotations

import glob
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Sequence

sys.dont_write_bytecode = True
# Blender has its own interpreter; suppress the first imported module’s cache too.
_PYTHON_FLAGS = ["--python-exit-code", "1", "--python-expr", "import sys; sys.dont_write_bytecode = True"]
MARK = "@@JSON@@"
BANNER_PREFIXES = (
    "Blender ",
    "Read prefs",
    "Read blend",
    "Blender quit",
    "Color management",
)


def _version_key(exe_path: str) -> tuple[int, int, int]:
    """Extract a sortable (major, minor, patch) tuple from macOS Info.plist or Blender install path."""
    plist_path = os.path.normpath(os.path.join(os.path.dirname(exe_path), "..", "Info.plist"))
    if os.path.isfile(plist_path):
        try:
            with open(plist_path, "rb") as fh:
                info = plistlib.load(fh)
            ver_str = str(info.get("CFBundleShortVersionString", ""))
            m_plist = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", ver_str)
            if m_plist:
                return (int(m_plist.group(1)), int(m_plist.group(2)), int(m_plist.group(3) or 0))
        except Exception:
            pass

    norm = os.path.normpath(exe_path)
    parts = [p for p in norm.split(os.sep) if p]
    # Walk from executable inward up to the Blender app/install directory so parent user paths
    # such as /Users/dev.1.2/Applications/Blender.app never masquerade as Blender 1.2.
    for part in reversed(parts):
        low = part.lower()
        if "blender" in low:
            m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", part)
            if m:
                return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
            if low.endswith(".app"):
                break
    for part in reversed(parts[-2:]):
        m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", part)
        if m:
            return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    return (0, 0, 0)


def find_blender() -> str | None:
    """Locate the best available Blender executable."""
    env_exe = os.environ.get("BLENDER_EXE")
    if env_exe and os.path.isfile(env_exe):
        return env_exe
    for name in ("blender", "Blender"):
        hit = shutil.which(name)
        if hit:
            return hit
    platform_patterns = {
        "darwin": [
            "/Applications/Blender.app/Contents/MacOS/Blender",
            "/Applications/Blender*.app/Contents/MacOS/Blender",
            os.path.expanduser("~/Applications/Blender.app/Contents/MacOS/Blender"),
            os.path.expanduser("~/Applications/Blender*.app/Contents/MacOS/Blender"),
        ],
        "win32": [
            r"C:\Program Files\Blender Foundation\Blender *\blender.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Blender Foundation\Blender *\blender.exe"),
            r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
        ],
    }.get(
        sys.platform,
        [
            "/usr/bin/blender",
            "/usr/local/bin/blender",
            "/opt/blender*/blender",
            "/snap/bin/blender",
            os.path.expanduser("~/blender*/blender"),
        ],
    )
    candidates = sorted({p for pat in platform_patterns for p in glob.glob(pat) if os.path.isfile(p)})
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    return max(candidates, key=_version_key)


def _unmangle_msys(arg: str) -> str:
    """Restore paths rewritten by Git Bash (MSYS) on Windows."""
    if not os.environ.get("MSYSTEM") or not isinstance(arg, str):
        return arg
    drive_match = re.match(r"^/([A-Za-z])/(.*)$", arg)
    if drive_match:
        return f"{drive_match.group(1).upper()}:/{drive_match.group(2)}"
    if re.match(r"^/[^/]", arg):
        return "/" + arg
    return arg


def _resolve_script(script_path: str) -> str:
    """Resolve script path as given, or fallback relative to this scripts/ directory."""
    if os.path.isfile(script_path):
        return os.path.abspath(script_path)
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    sibling = os.path.join(scripts_dir, script_path)
    if os.path.isfile(sibling):
        return sibling
    norm = script_path.replace("\\", "/")
    for prefix in ("scripts/", "skills/blender-gamedev/scripts/"):
        if norm.startswith(prefix):
            cand = os.path.join(scripts_dir, norm[len(prefix):])
            if os.path.isfile(cand):
                return cand
    return script_path


def _parse_marked(stdout: str) -> tuple[list[str], list, bool]:
    """Extract @@JSON@@ lines, parse records, and check whether every record succeeded."""
    marked = [ln[len(MARK):] for ln in stdout.splitlines() if ln.startswith(MARK)]
    parsed: list = []
    records_ok = True
    for raw_json in marked:
        try:
            item = json.loads(raw_json)
            parsed.append(item)
            if isinstance(item, dict) and item.get("ok") is False:
                records_ok = False
        except json.JSONDecodeError:
            records_ok = False
    return marked, parsed, records_ok


def run(
    script: str | None = None,
    blend: str | None = None,
    args: Sequence[str] | None = None,
    expr: str | None = None,
    user_prefs: bool = False,
) -> dict:
    """Execute a Blender script or expression headlessly and return parsed JSON or output."""
    exe = find_blender()
    if not exe:
        return {"ok": False, "error": "Blender executable not found; set BLENDER_EXE", "returncode": 2}
    cmd = [exe, "-b"]
    if blend:
        cmd.append(blend)
    if not user_prefs:
        cmd.append("--factory-startup")
    cmd += _PYTHON_FLAGS
    if expr is not None:
        cmd += ["--python-expr", expr]
    elif script:
        cmd += ["-P", _resolve_script(script)]
    else:
        return {"ok": False, "error": "provide either script or expr", "returncode": 1}
    if args:
        cmd += ["--", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    marked, parsed, records_ok = _parse_marked(proc.stdout)
    all_ok = proc.returncode == 0 and records_ok
    if marked:
        if len(parsed) == 1 and isinstance(parsed[0], dict):
            res = dict(parsed[0])
            if not all_ok:
                res["ok"] = False
                if proc.returncode != 0:
                    res["returncode"] = proc.returncode
            return res
        return {"ok": all_ok, "returncode": proc.returncode, "records": parsed}
    if proc.returncode == 0:
        lines = [
            ln for ln in proc.stdout.splitlines()
            if ln and not ln.startswith(BANNER_PREFIXES)
        ]
        result = {"ok": True, "stdout": "\n".join(lines)}
        if expr is None:
            result.update(returncode=0, log_tail=(proc.stderr or proc.stdout).strip().splitlines()[-15:])
        return result
    tail = (proc.stderr or proc.stdout).strip().splitlines()[-15:]
    return {"ok": proc.returncode == 0, "returncode": proc.returncode, "log_tail": tail}


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    head, tail = raw, []
    if "--" in raw:
        split = raw.index("--")
        head, tail = raw[:split], raw[split + 1:]

    if "-h" in head or "--help" in head:
        print(__doc__.strip())
        return 0

    expr_val = None
    if "--expr" in head:
        idx = head.index("--expr")
        if idx + 1 >= len(head):
            print(json.dumps({"ok": False, "error": "--expr requires a Python snippet"}))
            return 1
        expr_val = head[idx + 1]

    head = [x if x is expr_val else _unmangle_msys(x) for x in head]
    tail = [_unmangle_msys(x) for x in tail]

    exe = find_blender()
    if not exe:
        print(json.dumps({"ok": False, "error": "Blender executable not found; set BLENDER_EXE"}))
        return 2
    if "--which" in head:
        print(exe)
        return 0

    cmd = [exe, "-b"]
    blend_path = None
    if "--blend" in head:
        idx = head.index("--blend")
        if idx + 1 >= len(head):
            print(json.dumps({"ok": False, "error": "--blend requires a file path"}))
            return 1
        blend_path = head[idx + 1]
        cmd.append(blend_path)
    if "--user-prefs" not in head:
        cmd.append("--factory-startup")
    cmd += _PYTHON_FLAGS

    if expr_val is not None:
        cmd += ["--python-expr", expr_val]
    else:
        skip_vals = {blend_path} if blend_path is not None else set()
        scripts = [x for x in head if x.endswith(".py") and x not in skip_vals]
        if not scripts:
            print(__doc__)
            return 1
        cmd += ["-P", _resolve_script(scripts[0])]
    cmd += ["--", *tail]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    stderr_chunks: list[str] = []

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        stderr_chunks.append(proc.stderr.read())

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    marked: list[str] = []
    other_lines: list[str] = []
    records_ok = True
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        ln = raw_line.rstrip("\r\n")
        if ln.startswith(MARK):
            payload = ln[len(MARK):]
            marked.append(payload)
            print(payload, flush=True)
            try:
                item = json.loads(payload)
                if isinstance(item, dict) and item.get("ok") is False:
                    records_ok = False
            except json.JSONDecodeError:
                records_ok = False
        else:
            other_lines.append(ln)

    returncode = proc.wait()
    err_thread.join()
    stderr_text = "".join(stderr_chunks)

    if not marked and (returncode == 0 or expr_val is not None):
        clean_lines = [
            ln for ln in other_lines
            if ln and not ln.startswith(BANNER_PREFIXES)
        ]
        if clean_lines:
            print("\n".join(clean_lines))
    if returncode != 0 and not marked:
        combined = stderr_text.strip() or "\n".join(other_lines).strip()
        log_tail = combined.splitlines()[-15:]
        print(json.dumps({"ok": False, "returncode": returncode, "log_tail": log_tail}))
    return 0 if (returncode == 0 and records_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
