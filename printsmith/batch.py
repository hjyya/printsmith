"""Batch front-end: a folder (or a single file) in, tuned 3MFs out.

The interactive ``printsmith.bat`` launcher in the repo root drives this, but it is
equally usable from a shell or an agent::

    python -m printsmith batch ./models                      # -> ./models/output/*_tuned.3mf
    python -m printsmith batch ./models -o D:/out --mode fast
    python -m printsmith batch part.3mf --inplace            # 覆盖原 3MF（先备份）

Everything goes through :func:`printsmith.pipeline.run`, so a batch item and a single
build produce exactly the same kind of 3MF.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import pipeline

MODEL_EXTS = (".3mf", ".stl", ".obj")

# Directories that are ours (or the tool's) and must never be re-scanned.
_SKIP_DIRS = {"output", "_printsmith", "_printsmith_reports", "slice", "_canon",
              "__pycache__", ".git", ".svn"}
# Products of a previous run: feeding them back in would just stack "_tuned".
_SKIP_STEMS = ("_tuned", "_printsmith", "_canon", "canon_")


@dataclass
class BatchItem:
    source: str
    output: str = ""
    ok: bool = False
    error: str = ""
    note: str = ""
    backup: str = ""
    report_md: str = ""
    grams: float = 0.0
    print_time: str = ""
    seconds: float = 0.0
    mismatches: int = 0
    settings: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "output": self.output,
            "ok": self.ok,
            "error": self.error,
            "note": self.note,
            "backup": self.backup,
            "report_md": self.report_md,
            "filament_g": self.grams,
            "print_time": self.print_time,
            "seconds": round(self.seconds, 2),
            "config_mismatches": self.mismatches,
        }


@dataclass
class BatchResult:
    items: List[BatchItem] = field(default_factory=list)
    out_dir: str = ""
    inplace: bool = False
    skipped: List[str] = field(default_factory=list)
    mode: str = "balanced"
    seconds: float = 0.0

    @property
    def ok_count(self) -> int:
        return sum(1 for i in self.items if i.ok)

    @property
    def failed(self) -> List[BatchItem]:
        return [i for i in self.items if not i.ok]

    @property
    def ok(self) -> bool:
        return bool(self.items) and not self.failed

    def summary(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "out_dir": self.out_dir,
            "inplace": self.inplace,
            "mode": self.mode,
            "count": len(self.items),
            "succeeded": self.ok_count,
            "failed": len(self.failed),
            "skipped": self.skipped,
            "seconds": round(self.seconds, 2),
            "items": [i.as_dict() for i in self.items],
        }


# --------------------------------------------------------------------------- scanning
def collect(paths: Sequence[str], recursive: bool = False) -> Tuple[List[str], List[str]]:
    """Expand user input into model files.  Returns (found, skipped-with-reason)."""
    found: List[str] = []
    skipped: List[str] = []
    for raw in paths:
        text = str(raw).strip().strip('"').strip("'")
        if not text:
            continue
        p = os.path.abspath(os.path.expanduser(text))
        if os.path.isdir(p):
            found.extend(_scan_dir(p, recursive, skipped))
        elif os.path.isfile(p):
            if p.lower().endswith(MODEL_EXTS):
                found.append(p)
            else:
                skipped.append(f"{p}（不是 .3mf/.stl/.obj）")
        else:
            skipped.append(f"{p}（路径不存在）")
    return _dedup(found), skipped


def _scan_dir(root: str, recursive: bool, skipped: List[str]) -> List[str]:
    hits: List[str] = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith(".") and d.lower() not in _SKIP_DIRS)
        for name in sorted(files):
            if _is_product(name):
                continue
            full = os.path.join(cur, name)
            if name.lower().endswith(MODEL_EXTS):
                hits.append(full)
            elif name.lower().endswith((".step", ".stp")):
                skipped.append(f"{full}（STEP 需先在 Orca 里另存为 3MF）")
        if not recursive:
            dirs[:] = []
    return hits


def _is_product(filename: str) -> bool:
    if not filename.lower().endswith(MODEL_EXTS):
        return False
    stem = os.path.splitext(filename)[0].lower()
    return any(stem.endswith(sfx) for sfx in _SKIP_STEMS)


def _dedup(paths: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for p in paths:
        key = os.path.normcase(os.path.abspath(p))
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


# --------------------------------------------------------------------------- targets
def _out_root(paths: Sequence[str], out_dir: Optional[str], inplace: bool) -> str:
    if out_dir:
        return os.path.abspath(out_dir)
    first = os.path.abspath(str(paths[0]).strip().strip('"')) if paths else os.getcwd()
    base = first if os.path.isdir(first) else os.path.dirname(first)
    if inplace:
        # 覆盖模式不留杂物在原目录，报告/切片缓存放临时目录
        return os.path.join(tempfile.gettempdir(), "printsmith_reports", os.path.basename(base) or "out")
    return os.path.join(base, "output")


def _plan_targets(sources: Sequence[str], root: str, inplace: bool) -> List[Tuple[str, str]]:
    """Decide an output for every source, never letting two inputs share one file.

    Two collisions matter in practice: ``cube.3mf`` + ``cube.stl`` in the same folder
    (both would want ``cube.3mf``), and a STL whose ``<name>.3mf`` already exists
    (a real user file we must not clobber).  Both fall back to ``_tuned`` / numeric
    suffixes instead of overwriting.
    """
    taken = {os.path.normcase(os.path.abspath(s)) for s in sources}
    plan: List[Tuple[str, str]] = []
    for src in sources:
        stem, ext = os.path.splitext(os.path.basename(src))
        if inplace and ext.lower() == ".3mf":
            plan.append((src, "覆盖原文件"))
            continue
        if inplace:
            folder = os.path.dirname(src)
            cand = os.path.join(folder, f"{stem}.3mf")
            if os.path.exists(cand) or os.path.normcase(cand) in taken:
                cand = os.path.join(folder, f"{stem}_tuned.3mf")
                note = "STL/OBJ 转出的 3MF 会与已有文件重名，已改名为 _tuned.3mf"
            else:
                note = "STL/OBJ 不能原地覆盖，已写到同目录同名 3MF"
        else:
            name = stem if stem.lower().endswith("_tuned") else f"{stem}_tuned"
            cand = os.path.join(root, f"{name}.3mf")
            note = "另存"
        cand = _unique_path(cand, taken)
        taken.add(os.path.normcase(cand))
        plan.append((cand, note))
    return plan


def _unique_path(path: str, taken: set) -> str:
    if os.path.normcase(path) not in taken:
        return path
    stem, ext = os.path.splitext(path)
    for n in range(2, 1000):
        cand = f"{stem}_{n}{ext}"
        if os.path.normcase(cand) not in taken:
            return cand
    return f"{stem}_{int(time.time())}{ext}"


def _backup_path(src: str) -> str:
    """``part.3mf`` -> ``part.3mf.bak``, then ``.bak2`` .. ``.bak99`` (never clobber)."""
    candidate = src + ".bak"
    if not os.path.exists(candidate):
        return candidate
    for n in range(2, 100):
        candidate = f"{src}.bak{n}"
        if not os.path.exists(candidate):
            return candidate
    return f"{src}.bak{int(time.time())}"


def _safe_dirname(name: str) -> str:
    bad = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in bad else ch for ch in name).strip(" .")
    return cleaned or "item"


# --------------------------------------------------------------------------- run
def run(
    paths: Sequence[str],
    *,
    out_dir: Optional[str] = None,
    inplace: bool = False,
    backup: bool = True,
    recursive: bool = False,
    mode: str = "balanced",
    material: Optional[str] = None,
    machine: Optional[str] = None,
    process: Optional[str] = None,
    filaments: Optional[List[str]] = None,
    overrides: Optional[Dict[str, Any]] = None,
    do_slice: bool = True,
    canonicalize: bool = True,
    on_start: Optional[Callable[[int, int, str], None]] = None,
    on_done: Optional[Callable[[int, int, BatchItem], None]] = None,
) -> BatchResult:
    sources, skipped = collect(paths, recursive=recursive)
    root = _out_root(paths, out_dir, inplace)
    result = BatchResult(out_dir=root, inplace=inplace, skipped=skipped, mode=mode)
    if not sources:
        return result
    os.makedirs(root, exist_ok=True)

    started = time.time()
    total = len(sources)
    targets = _plan_targets(sources, root, inplace)
    used_dirs: set = set()
    for idx, src in enumerate(sources, 1):
        if on_start:
            on_start(idx, total, src)
        target, note = targets[idx - 1]
        item = _process_one(
            src, target, note, _work_dir(root, src, used_dirs),
            inplace=inplace, backup=backup, mode=mode, material=material,
            machine=machine, process=process, filaments=filaments, overrides=overrides,
            do_slice=do_slice, canonicalize=canonicalize,
        )
        result.items.append(item)
        if on_done:
            on_done(idx, total, item)
    result.seconds = time.time() - started
    return result


def _work_dir(root: str, src: str, used: set) -> str:
    """Per-file scratch dir; ``cube.3mf`` and ``cube.stl`` must not share one."""
    stem, ext = os.path.splitext(os.path.basename(src))
    base = f"{_safe_dirname(stem)}_{ext.lstrip('.').lower() or 'x'}"
    name = base
    n = 2
    while os.path.normcase(name) in used:
        name = f"{base}_{n}"
        n += 1
    used.add(os.path.normcase(name))
    return os.path.join(root, name)


def _process_one(
    src: str,
    target: str,
    note: str,
    work: str,
    *,
    inplace: bool,
    backup: bool,
    mode: str,
    material: Optional[str],
    machine: Optional[str],
    process: Optional[str],
    filaments: Optional[List[str]],
    overrides: Optional[Dict[str, Any]],
    do_slice: bool,
    canonicalize: bool,
) -> BatchItem:
    item = BatchItem(source=src, output=target, note=note)
    t0 = time.time()
    try:
        os.makedirs(work, exist_ok=True)

        if inplace and backup and os.path.splitext(src)[1].lower() == ".3mf":
            item.backup = _backup_path(src)
            shutil.copyfile(src, item.backup)

        res = pipeline.run(
            src, target, material=material, mode=mode, machine=machine, process=process,
            filaments=filaments, do_slice=do_slice, out_dir=work,
            canonicalize=canonicalize, overrides=overrides, verbose=False,
        )
        item.ok = res.ok
        item.error = res.error
        item.report_md = res.report_md
        if res.slice_result and res.slice_result.ok:
            stats = res.slice_result.stats or {}
            try:
                item.grams = float(stats.get("filament_g") or 0.0)
            except (TypeError, ValueError):
                item.grams = 0.0
            item.print_time = str(stats.get("print_time") or "")
        item.mismatches = len(res.config_problems or [])
        item.settings = dict(res.plan.print_settings) if res.plan else {}
    except Exception as exc:  # one bad file must not kill the batch
        item.ok = False
        item.error = f"{type(exc).__name__}: {exc}"
    item.seconds = time.time() - t0
    return item
