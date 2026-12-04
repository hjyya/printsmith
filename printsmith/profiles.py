"""Resolve Snapmaker Orca presets (machine / process / filament) into flat configs.

Orca splits every preset across a vendor index (``resources/profiles/<Vendor>.json``)
that lists ``machine_list`` / ``process_list`` / ``filament_list`` entries with a
``sub_path``.  Presets inherit via ``inherits`` (string or list) and may pull in other
vendors via ``include``.  The slicer resolves this at load time; the CLI explicitly
does *not*, which is why we resolve it here before writing a project.

The result is a plain ``{key: value}`` dict whose scalars are strings and whose arrays
are lists of strings -- exactly what ``project_settings.config`` holds.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .schema import META_KEYS

def _repo_relative(sub: tuple) -> str:
    """Path relative to this checkout: ``<repo>/<sub>``.

    Lets the whole folder be copied to another machine (e.g. ``D:\\tools\\printsmith``
    sitting next to ``OrcaSlicer-2.4.2``) without editing any code.
    """
    pkg = os.path.dirname(os.path.abspath(__file__))          # .../printsmith/printsmith
    repo = os.path.dirname(os.path.dirname(pkg))              # .../printsmith
    return os.path.join(repo, *sub)


def _profile_candidates() -> List[str]:
    """Where to look for ``resources/profiles``, most specific first.

    Portability matters here: on another machine the workspace path below does not
    exist, so the env var and the "next to the slicer binary" layouts are the ones
    that actually resolve.  ``snapmaker-orca.exe`` can sit at ``<root>/build/src/``
    (source build) or at ``<root>/`` (installed), hence the walk upwards.
    """
    roots: List[str] = []
    env = os.environ.get("PRINTSMITH_ORCA_PROFILES", "")
    if env:
        roots.append(env)
    exe = os.environ.get("PRINTSMITH_ORCA_EXE", "")
    if exe:
        base = os.path.dirname(os.path.abspath(exe))
        for _ in range(4):
            roots.append(os.path.join(base, "resources", "profiles"))
            base = os.path.dirname(base)
    roots.append(os.path.join(os.getcwd(), "resources", "profiles"))
    # 与本包同级的 Orca 源码/安装目录（拷到别的机器也能直接跑）
    roots.append(_repo_relative(("OrcaSlicer-2.4.2", "resources", "profiles")))
    roots.append(_repo_relative(("resources", "profiles")))
    return roots

# Keys that must not be copied from a parent preset.
_SKIP_INHERIT = {"inherits", "include", "instantiation", "is_custom_defined",
                 "setting_id", "renamed_from", "updatable", "update_url",
                 "default_print_profile", "default_filament_profile"}

KIND_KEYS = {
    "machine": "machine_list",
    "process": "process_list",
    "filament": "filament_list",
    "model": "machine_model_list",
}


def find_profiles_root() -> str:
    for root in _profile_candidates():
        if root and os.path.isdir(root):
            return os.path.normpath(root)
    raise FileNotFoundError(
        "找不到 Snapmaker Orca 的 resources/profiles 目录。\n"
        "请任选一种方式指明位置：\n"
        "  1) 设置环境变量 PRINTSMITH_ORCA_PROFILES=<Orca 安装目录>/resources/profiles\n"
        "  2) 设置环境变量 PRINTSMITH_ORCA_EXE=<snapmaker-orca.exe 路径>，本工具会自动在旁边找\n"
        "  3) 把 Orca 的 resources 目录放到当前工作目录下"
    )


class PresetLibrary:
    def __init__(self, root: Optional[str] = None):
        self.root = os.path.normpath(root) if root else find_profiles_root()
        self._index: Dict[str, Dict[str, str]] = {k: {} for k in KIND_KEYS}
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._build_index()

    # ------------------------------------------------------------------ index
    def _build_index(self) -> None:
        for entry in sorted(os.listdir(self.root)):
            if not entry.endswith(".json") or entry in ("blacklist.json",):
                continue
            path = os.path.join(self.root, entry)
            vendor = os.path.splitext(entry)[0]
            try:
                with open(path, encoding="utf-8-sig") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            for kind, list_key in KIND_KEYS.items():
                for item in data.get(list_key) or []:
                    name = item.get("name")
                    if name:
                        self._index[kind].setdefault(name, (vendor, item.get("sub_path") or ""))

    def names(self, kind: str = "process") -> List[str]:
        return sorted(self._index.get(kind, {}))

    def has(self, name: str) -> bool:
        return any(name in idx for idx in self._index.values())

    def _load_raw(self, name: str) -> Dict[str, Any]:
        if name in self._cache:
            return self._cache[name]
        sub = ("", "")
        for idx in self._index.values():
            if name in idx:
                sub = idx[name]
                break
        if not sub[1]:
            raise KeyError(f"预设不存在: {name}")
        vendor, rel = sub
        candidates = [
            os.path.join(self.root, vendor, rel),
            os.path.join(self.root, rel),
        ]
        for path in candidates:
            if os.path.exists(path):
                break
        else:
            raise KeyError(f"预设文件缺失: {name} -> {rel}")
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
        self._cache[name] = data
        return data

    # ---------------------------------------------------------------- resolve
    def resolve(self, name: str, _seen: Optional[set] = None) -> Dict[str, Any]:
        """Flatten a preset's inheritance chain (later/child keys win)."""
        seen = _seen or set()
        if name in seen:
            raise RecursionError(f"预设继承出现环: {name}")
        seen.add(name)

        raw = self._load_raw(name)
        out: Dict[str, Any] = {}

        for inc in _as_list(raw.get("include")):
            try:
                out.update(self.resolve(inc, seen))
            except KeyError:
                continue  # a missing optional bundle is not fatal
        for parent in _as_list(raw.get("inherits")):
            try:
                out.update(self.resolve(parent, seen))
            except KeyError:
                continue

        for key, value in raw.items():
            if key in _SKIP_INHERIT:
                continue
            out[key] = value
        return out

    def config(self, name: str) -> Dict[str, Any]:
        """Resolved preset with all bookkeeping keys removed."""
        return {k: v for k, v in self.resolve(name).items() if k not in META_KEYS}

    # -------------------------------------------------------------- discovery
    def find_u1(self, nozzle: str = "0.4") -> Tuple[str, str, str]:
        """Return (machine, process, filament) names for a stock U1 + Generic PLA."""
        machine = f"Snapmaker U1 ({nozzle} nozzle)"
        if machine not in self._index["machine"]:
            raise KeyError(f"找不到机型预设 {machine}")
        proc_candidates = [
            f"0.20mm Standard @Snapmaker U1 ({nozzle} nozzle)",
            f"0.20mm High Quality @Snapmaker U1 ({nozzle} nozzle)",
        ]
        for cand in proc_candidates:
            if cand in self._index["process"]:
                process = cand
                break
        else:
            process = next(n for n in self.names("process") if n.endswith(f"@Snapmaker U1 ({nozzle} nozzle)"))
        fil_candidates = [
            f"Generic PLA @U1 {nozzle} nozzle",
            f"Snapmaker PLA Basic @U1 {nozzle} nozzle",
        ]
        for cand in fil_candidates:
            if cand in self._index["filament"]:
                filament = cand
                break
        else:
            filament = next(n for n in self.names("filament") if n.endswith(f"@U1 {nozzle} nozzle"))
        return machine, process, filament

    def filament_keys(self) -> set:
        """Keys that a filament preset owns (=> per-filament arrays in a project)."""
        keys: set = set()
        for name in self.names("filament"):
            if "@U1" not in name:
                continue
            try:
                keys.update(self.config(name).keys())
            except (KeyError, RecursionError):
                continue
        return keys


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def build_base_config(
    library: PresetLibrary,
    machine: str,
    process: str,
    filaments: List[str],
    extruders: int = 4,
) -> Dict[str, Any]:
    """Merge machine + process + filaments into one flat config.

    Filament-scoped keys become arrays of length ``len(filaments)`` (Orca stores one
    value per filament).  Machine/process arrays (nozzle_diameter, printable_area ...)
    are kept as-is.
    """
    mach = library.config(machine)
    proc = library.config(process)
    fil_keys: set = set()
    fil_values: List[Dict[str, Any]] = []
    for f in filaments:
        cfg = library.config(f)
        fil_keys |= set(cfg.keys())
        fil_values.append(cfg)

    cfg: Dict[str, Any] = {}
    cfg.update(proc)
    cfg.update(mach)

    # name -> value list, one entry per filament (missing => repeat the first)
    for key in fil_keys:
        values = []
        for i, fcfg in enumerate(fil_values):
            v = fcfg.get(key)
            if v is None:
                v = fil_values[0].get(key)
            if isinstance(v, list):
                # filament presets already store most scalars as 1-element arrays
                v = v[0] if len(v) == 1 else v
            values.append(v)
        cfg[key] = values

    # per-extruder machine arrays are already sized; anything that is a bare scalar in
    # a filament slot must still be a list.
    for key in fil_keys:
        v = cfg.get(key)
        if not isinstance(v, list):
            cfg[key] = [v] * max(1, len(fil_values))
        elif len(v) == 1:
            cfg[key] = v * max(1, len(fil_values))

    # A project must carry at least ``extruders`` entries for these.
    for key in ("nozzle_diameter", "extruder_offset", "extruder_colour",
                "min_layer_height", "max_layer_height", "retraction_length",
                "retract_length", "machine_max_acceleration_x"):
        v = cfg.get(key)
        if isinstance(v, list) and 0 < len(v) < extruders:
            cfg[key] = v + [v[-1]] * (extruders - len(v))

    cfg["printer_model"] = cfg.get("printer_model") or "Snapmaker U1"
    cfg["printer_variant"] = cfg.get("printer_variant") or "0.4"
    return cfg
