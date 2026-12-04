"""Slice a generated project with the real Snapmaker Orca binary and read back the result.

This is what makes "ready to slice, no adjustments" checkable instead of aspirational:

* run ``snapmaker-orca.exe project.3mf --slice 0 --outputdir ...`` headless,
* parse the G-code ``CONFIG_BLOCK`` (Orca dumps the *effective* configuration there),
* compare it against what we intended to set,
* collect material usage and estimated print time.

Nothing here needs a GUI; the only requirement is the built executable.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

DEFAULT_EXE_CANDIDATES: List[str] = []

TIME_RE = re.compile(r"estimated printing time \(normal mode\)\s*=\s*(.+)", re.I)
FIL_G_RE = re.compile(r"total filament used \[g\]\s*=\s*([\d.]+)", re.I)
FIL_MM_RE = re.compile(r"filament used \[mm\]\s*=\s*([\d.]+)", re.I)
FIL_CM3_RE = re.compile(r"filament used \[cm3\]\s*=\s*([\d.]+)", re.I)
LAYER_RE = re.compile(r"total layer number:\s*(\d+)", re.I)


def _exe_candidates() -> List[str]:
    """Env var, then PATH, then a copy sitting next to the resolved profiles dir."""
    cands: List[str] = []
    env = os.environ.get("PRINTSMITH_ORCA_EXE", "")
    if env:
        cands.append(env)
    for name in ("snapmaker-orca.exe", "snapmaker-orca"):
        found = shutil.which(name)
        if found:
            cands.append(found)
    try:
        from .profiles import find_profiles_root

        root = os.path.dirname(os.path.dirname(find_profiles_root()))
        for rel in (("build", "src"), ("bin",), ()):
            cands.append(os.path.join(root, *rel, "snapmaker-orca.exe"))
    except (ImportError, FileNotFoundError, OSError):
        pass
    # 随仓库/便携目录一起走的布局
    pkg = os.path.dirname(os.path.abspath(__file__))
    repo = os.path.dirname(os.path.dirname(pkg))
    cands.append(os.path.join(repo, "OrcaSlicer-2.4.2", "build", "src", "snapmaker-orca.exe"))
    cands.append(os.path.join(repo, "snapmaker-orca.exe"))
    cands.extend(DEFAULT_EXE_CANDIDATES)
    return cands


def find_exe() -> Optional[str]:
    for cand in _exe_candidates():
        if cand and os.path.exists(cand):
            return cand
    return None


@dataclass
class SliceResult:
    ok: bool
    gcode_path: Optional[str] = None
    returncode: int = -1
    seconds: float = 0.0
    log: str = ""
    error: str = ""
    config: Dict[str, str] = field(default_factory=dict)
    stats: Dict[str, object] = field(default_factory=dict)


def parse_config_block(gcode_text: str) -> Dict[str, str]:
    """Read Orca's ``; CONFIG_BLOCK_START`` ... ``; CONFIG_BLOCK_END`` dump."""
    cfg: Dict[str, str] = {}
    inside = False
    for line in gcode_text.splitlines():
        if line.startswith("; CONFIG_BLOCK_START"):
            inside = True
            continue
        if line.startswith("; CONFIG_BLOCK_END"):
            inside = False
            continue
        if not inside:
            continue
        if line.startswith("; ") and " = " in line:
            key, _, value = line[2:].partition(" = ")
            cfg[key.strip()] = value.strip()
    return cfg


def parse_stats(gcode_text: str) -> Dict[str, object]:
    stats: Dict[str, object] = {}
    m = TIME_RE.search(gcode_text)
    if m:
        stats["print_time"] = m.group(1).strip()
    for name, rx, cast in (("filament_g", FIL_G_RE, float), ("filament_mm", FIL_MM_RE, float),
                           ("filament_cm3", FIL_CM3_RE, float)):
        m = rx.search(gcode_text)
        if m:
            stats[name] = cast(m.group(1))
    m = LAYER_RE.search(gcode_text)
    if m:
        stats["layers"] = int(m.group(1))
    return stats


def canonicalize_3mf(path: str, out_dir: Optional[str] = None, *,
                     exe: Optional[str] = None, timeout: int = 180) -> bool:
    """Let Orca re-save the project so every internal key it writes is present.

    Orca's own export fills in the ~280 options that no preset touches (inherits_group,
    filament_maps, extruder ids ...).  Files written by printsmith are already loadable
    and sliceable; canonicalising makes them byte-for-byte closer to what the GUI saves
    itself.  Best effort: on any failure the original file is kept.
    """
    exe = exe or find_exe()
    if not exe:
        return False
    path = os.path.abspath(path)
    out_dir = os.path.abspath(out_dir or os.path.join(os.path.dirname(path), "_canon"))
    os.makedirs(out_dir, exist_ok=True)
    fname = "canon_" + os.path.basename(path)
    target = os.path.join(out_dir, fname)
    if os.path.exists(target):
        os.remove(target)
    cmd = [exe, path, "--export-3mf", fname, "--outputdir", out_dir]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=_no_window())
    except subprocess.TimeoutExpired:
        return False
    if proc.returncode != 0 or not os.path.exists(target) or os.path.getsize(target) < 1024:
        return False
    try:
        import shutil

        shutil.copyfile(target, path)
    except OSError:
        return False
    return True


def slice_project(
    project_path: str,
    out_dir: Optional[str] = None,
    *,
    exe: Optional[str] = None,
    timeout: int = 900,
    debug: int = 1,
) -> SliceResult:
    """Slice ``project_path`` headlessly; returns paths, stats and the slicer log tail."""
    exe = exe or find_exe()
    if not exe:
        return SliceResult(False, error="找不到 snapmaker-orca.exe，请设置 PRINTSMITH_ORCA_EXE")
    project_path = os.path.abspath(project_path)
    out_dir = os.path.abspath(out_dir or os.path.join(os.path.dirname(project_path), "slice"))
    os.makedirs(out_dir, exist_ok=True)

    cmd = [exe, project_path, "--slice", "0", "--outputdir", out_dir, "--debug", str(debug)]
    started = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              creationflags=_no_window())
    except subprocess.TimeoutExpired:
        return SliceResult(False, error=f"切片超时（>{timeout}s）")
    elapsed = time.time() - started
    log = (proc.stdout or b"").decode("utf-8", "replace") + (proc.stderr or b"").decode("utf-8", "replace")

    gcodes = [os.path.join(out_dir, f) for f in sorted(os.listdir(out_dir)) if f.endswith(".gcode")]
    if proc.returncode != 0 or not gcodes:
        tail = "\n".join(log.strip().splitlines()[-12:])
        return SliceResult(False, returncode=proc.returncode, seconds=elapsed, log=log,
                           error=f"切片失败 (exit {proc.returncode})" + (f"\n{tail}" if tail else ""))

    gcode = gcodes[0]
    with open(gcode, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    return SliceResult(True, gcode_path=gcode, returncode=0, seconds=elapsed, log=log,
                       config=parse_config_block(text), stats=parse_stats(text))


def _no_window() -> int:
    if os.name != "nt":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def compare_config(effective: Dict[str, str], expected: Dict[str, object],
                   schema=None) -> List[Tuple[str, str, str]]:
    """Compare intended settings with what the slicer actually used.

    Returns a list of ``(key, expected, actual)`` for every mismatch.  Values are
    compared as strings after light normalization so ``5`` vs ``5.0`` is not a mismatch.
    """
    problems: List[Tuple[str, str, str]] = []
    for key, want in expected.items():
        if key not in effective:
            continue  # not dumped (e.g. machine-only keys) -- not a failure
        exp = _norm(want, schema, key)
        act = effective[key]
        if _norm_str(act) != exp:
            problems.append((key, exp, act))
    return problems


def _norm(value: object, schema, key: str) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (list, tuple)):
        return ",".join(_norm(v, schema, key) for v in value)
    if schema is not None:
        try:
            return _norm_str(schema.to_metadata_string(key, value))
        except Exception:
            pass
    return _norm_str(value)


def _norm_str(value: object) -> str:
    s = str(value).strip()
    try:
        f = float(s)
    except ValueError:
        return s
    if abs(f - round(f)) < 1e-9:
        return str(int(round(f)))
    return ("%.4f" % f).rstrip("0").rstrip(".")
