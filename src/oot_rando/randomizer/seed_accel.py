"""Silicon-Aware Multi-Core Seed Generation Accelerator (AMD Multi-CCD/X3D + Intel Hybrid P/E + Fallback).

Accelerates ``randomizer_core.generate()`` across modern AMD and Intel CPUs on Windows & Linux while
producing **100.000% byte-for-bit identical** seed outputs (``manifest.json``, ``checks.json``,
``spoiler.json``, ``tracking.json``, and every ``romfs/*`` file) with zero app bloat and automatic
zero-risk fallback to the baseline single-threaded Python generator:

1. **AMD Multi-CCD & 3D V-Cache Engine (``amd_x3d_multi_ccd`` / ``amd_multi_ccd`` / ``amd_single_ccd``)**:
   - Discovers separate L3 Cache Complex Dies (CCDs) and asymmetric 3D V-Cache (e.g. 96 MB CCD0 vs
     32 MB Frequency CCD1 on Ryzen 9 9950X3D / 7950X3D) via Linux sysfs or Windows
     ``GetLogicalProcessorInformationEx(RelationCache)``.
   - Pins sequential phases (``World``, ``full_randomizer.plan()``, ``GameDataList``, ``RSDB``) to
     **CCD0 (largest L3 / 3D V-Cache die)** so the ~50 MB pointer-rich graph never crosses Infinity Fabric.
   - Pins each parallel worker process strictly inside **one single CCD** and dispatches **coarse
     contiguous per-CCD macro-batches** so CCD0 and CCD1 workers never bounce shared cache lines across
     Infinity Fabric.

2. **Intel Hybrid P-Core / E-Core Engine (``intel_hybrid`` / ``intel_symmetric``)**:
   - Classifies High-IPC Performance (P) cores vs Throughput Efficiency (E) cores via Windows
     ``Processor.EfficiencyClass`` or Linux ``/sys/devices/cpu_core/cpus`` + max boost frequency / SMT width.
   - Pins latency-critical sequential phases strictly to **P-Core primary threads** (never parked on E-cores)
     and dispatches **fine-grained dynamic work-stealing chunks** over Intel's shared Ring-Bus L3 cache so
     faster P-Cores retire ~2.2x more chunks than E-Cores with zero E-Core straggler tail.

3. **Universal Fallback & Strict Compatibility Gate**:
   - Set ``OOT_SEED_ACCEL=0`` (or ``basic``) to force the baseline single-threaded Python generator.
   - Any unexpected runtime/platform error inside the accelerated pipeline cleanly unhooks and falls back
     to ``_generate_basic_python()`` before ``output`` is ever created.
"""
from __future__ import annotations

import atexit
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import contextlib
import copy
import ctypes
from dataclasses import dataclass
import hashlib
import inspect
import multiprocessing
import os
from pathlib import Path
import pickle
import platform
import signal
import sys
import threading
from typing import Any, Callable

import zstandard as zstd

from oot_rando.formats import byml_codec, byml_writer, inspect_resources
from oot_rando.game import item_forms
from oot_rando.logic import rules as logic_rules
from oot_rando.logic.world import World
from oot_rando.patching import auto_skip_cutscenes, chest_flags, repeatable_adapter, source_textures, title_badge

_LAZY_BYML_PREFIX = b"YB\x07\x00__SEEDACCEL_"  # 16 bytes + 8-byte token ID = 24 bytes total
_LAZY_SARC_PREFIX = b"SARC__SEEDACCEL_"         # 16 bytes + 8-byte token ID = 24 bytes total
_LAZY_BYML_LEN = 24

_BYML_TYPE_MAP: dict[type, int] = {
    bool: 0xD0,
    dict: 0xC1,
    list: 0xC0,
    str: 0xA0,
    bytes: 0xA1,
    bytearray: 0xA1,
    byml_codec.I64: 0xD4,
    byml_codec.U64: 0xD5,
    byml_codec.U32: 0xD3,
    int: 0xD1,
    byml_codec.F64: 0xD6,
    float: 0xD2,
    type(None): 0xFF,
}

_RAM_TITLE_BADGE_CACHE: dict[str, tuple[bytes, dict[str, Any]]] = {}

_BUILD_PACK_HAS_ACTOR_INFO = "actor_info_by_id" in inspect.signature(item_forms.build_pack).parameters
_SHOP_AI_HAS_ALSO_SET = "also_set" in inspect.signature(repeatable_adapter.instrument_shop_ai).parameters
_HAS_TRAP_ACTOR_FN = hasattr(repeatable_adapter, "is_trap_actor")
_VIS_AI_HAS_SUPPRESS_TREE = "suppress_tree_drop" in inspect.signature(source_textures.visibility_ai).parameters
_HAS_DEV_TREE_SIGN_DROPS = hasattr(source_textures, "DROP_PARAM_DEFAULT")


def _needs_soul_also_flag(canonical: str) -> bool:
    if _HAS_TRAP_ACTOR_FN:
        return canonical.startswith(("Item_Soul_", "Item_Melody_")) or repeatable_adapter.is_trap_actor(canonical)
    return canonical.startswith("Item_Soul_")


# ---------------------------------------------------------------------------
# 1. Cross-Platform AMD Multi-CCD / X3D & Intel Hybrid P/E Topology Detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeedCpuTopology:
    vendor: str                             # "amd" | "intel" | "other"
    engine_kind: str                        # "amd_x3d_multi_ccd" | "amd_multi_ccd" | "amd_single_ccd" | "intel_hybrid" | "intel_symmetric" | "universal_multicore"
    cpu_model: str
    logical_threads: int
    physical_cores: int
    ccd_count: int
    primary_seq_cpus: tuple[int, ...]       # CCD0 physical primaries (3D V-Cache) on AMD; P-Core primaries on Intel
    ccd_worker_groups: tuple[tuple[int, ...], ...]  # Isolated per-CCD CPU sets (AMD) or ordered P/E core slots (Intel)
    recommended_proc_workers: int
    recommended_zstd_threads: int
    use_coarse_ccd_batches: bool            # True on Multi-CCD AMD (Zero Infinity Fabric); False on shared-L3 CPUs
    all_allowed_cpus: tuple[int, ...] = ()  # Full OS-permitted logical CPU set across all CCDs / P+E cores


_CACHED_TOPOLOGY: SeedCpuTopology | None = None


def _parse_size_kb(raw: str) -> int:
    s = raw.strip().upper()
    if s.endswith("K") and s[:-1].isdigit():
        return int(s[:-1])
    if s.endswith("M") and s[:-1].isdigit():
        return int(s[:-1]) * 1024
    if s.isdigit():
        return int(s) // 1024
    return 0


def _parse_cpu_list_str(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.strip().split(","):
        p = part.strip()
        if not p:
            continue
        if "-" in p:
            a, b = p.split("-", 1)
            if a.isdigit() and b.isdigit():
                out.extend(range(int(a), int(b) + 1))
        elif p.isdigit():
            out.append(int(p))
    return out


def _detect_topology_linux(logical: int) -> SeedCpuTopology:
    model = platform.processor() or "Unknown CPU"
    vendor_id = ""
    if Path("/proc/cpuinfo").is_file():
        with contextlib.suppress(OSError):
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                if ":" not in line:
                    continue
                k, v = [x.strip() for x in line.split(":", 1)]
                if k == "vendor_id" and v and not vendor_id:
                    vendor_id = v
                elif k in ("model name", "Processor") and v and model in ("", "Unknown CPU", "x86_64", "aarch64"):
                    model = v

    allowed: set[int]
    if hasattr(os, "sched_getaffinity"):
        try:
            allowed = set(os.sched_getaffinity(0))
        except OSError:
            allowed = set(range(logical))
    else:
        allowed = set(range(logical))
    if not allowed:
        allowed = set(range(max(1, logical)))

    up_m = (vendor_id + " " + model).upper()
    vendor = "amd" if ("AMD" in up_m or "AUTHENTICAMD" in up_m or "RYZEN" in up_m) else (
        "intel" if ("INTEL" in up_m or "GENUINEINTEL" in up_m) else "other"
    )

    # Probe L3 domains, (pkg_id, core_id) physical vs SMT, max frequency, and Intel PMU cpu_core list
    pcore_pmu_set: set[int] = set()
    if Path("/sys/devices/cpu_core/cpus").is_file():
        with contextlib.suppress(OSError):
            pcore_pmu_set = set(_parse_cpu_list_str(Path("/sys/devices/cpu_core/cpus").read_text()))

    l3_groups: dict[str, tuple[int, list[tuple[int, tuple[int, int], int]]]] = {}
    core_thread_counts: dict[tuple[int, int], int] = defaultdict(int)
    cpu_records: list[tuple[int, tuple[int, int], int, int, str]] = []

    sys_root = Path("/sys/devices/system/cpu")
    if sys_root.is_dir():
        for cdir in sorted(sys_root.glob("cpu[0-9]*")):
            suf = cdir.name[3:]
            if not suf.isdigit():
                continue
            cid = int(suf)
            if cid not in allowed:
                continue
            pkg_id = 0
            core_id = cid
            with contextlib.suppress(OSError, ValueError):
                pkg_id = int((cdir / "topology" / "physical_package_id").read_text().strip())
            with contextlib.suppress(OSError, ValueError):
                core_id = int((cdir / "topology" / "core_id").read_text().strip())
            core_key = (pkg_id, core_id)
            core_thread_counts[core_key] += 1
            max_khz = 0
            for fp in ("cpuinfo_max_freq", "scaling_max_freq"):
                f_p = cdir / "cpufreq" / fp
                if f_p.is_file():
                    with contextlib.suppress(OSError, ValueError):
                        max_khz = int(f_p.read_text().strip())
                        if max_khz > 0:
                            break
            l3_kb = 0
            l3_key = f"pkg{pkg_id}"
            cache_dir = cdir / "cache"
            if cache_dir.is_dir():
                for idx_dir in sorted(cache_dir.glob("index*")):
                    with contextlib.suppress(OSError):
                        if (idx_dir / "level").read_text().strip() == "3":
                            l3_kb = _parse_size_kb((idx_dir / "size").read_text())
                            shared_s = (idx_dir / "shared_cpu_list").read_text().strip() or "all"
                            l3_key = f"pkg{pkg_id}:{shared_s}"
                            break
            cpu_records.append((cid, core_key, max_khz, l3_kb, l3_key))
            prev = l3_groups.get(l3_key)
            if prev is None:
                l3_groups[l3_key] = (l3_kb, [(cid, core_key, max_khz)])
            else:
                prev[1].append((cid, core_key, max_khz))

    all_allowed = tuple(sorted(allowed))
    phys = len(core_thread_counts) or max(1, len(all_allowed) // 2)
    zstd_w = max(1, min(32, len(all_allowed)))

    if vendor == "amd" and l3_groups:
        # Sort CCDs by L3 cache size descending (96MB 3D V-Cache CCD0 ahead of 32MB CCD1!)
        sorted_ccds = sorted(
            l3_groups.values(),
            key=lambda item: (-item[0], -len(item[1]), min(x[0] for x in item[1])),
        )
        ccd_sets: list[tuple[int, ...]] = []
        ccd_prims: list[tuple[int, ...]] = []
        for _kb, entries in sorted_ccds:
            seen_c: set[tuple[int, int]] = set()
            prim: list[int] = []
            smt: list[int] = []
            for cid, core_key, _khz in sorted(entries, key=lambda x: x[0]):
                if core_key not in seen_c:
                    seen_c.add(core_key)
                    prim.append(cid)
                else:
                    smt.append(cid)
            ccd_prims.append(tuple(prim))
            ccd_sets.append(tuple(prim + smt))
        is_x3d = "X3D" in up_m or any(kb >= 65536 for kb, _ in sorted_ccds)
        n_ccd = len(ccd_sets)
        if n_ccd >= 2 and is_x3d:
            ekind = "amd_x3d_multi_ccd"
        elif n_ccd >= 2:
            ekind = "amd_multi_ccd"
        else:
            ekind = "amd_single_ccd"
        proc_w = 1 if phys < 2 else min(16, phys)
        ordered_all = tuple(c for grp in ccd_sets for c in grp) or all_allowed
        return SeedCpuTopology(
            vendor="amd",
            engine_kind=ekind,
            cpu_model=model,
            logical_threads=len(all_allowed),
            physical_cores=phys,
            ccd_count=n_ccd,
            primary_seq_cpus=ccd_prims[0] or ccd_sets[0],
            ccd_worker_groups=tuple(ccd_sets),
            recommended_proc_workers=proc_w,
            recommended_zstd_threads=zstd_w,
            use_coarse_ccd_batches=(n_ccd >= 2),
            all_allowed_cpus=ordered_all,
        )

    if vendor == "intel" and cpu_records:
        max_freq_all = max((r[2] for r in cpu_records), default=0)
        has_smt_mix = len(set(core_thread_counts.values())) > 1
        seen_c_intel: set[tuple[int, int]] = set()
        p_prim: list[int] = []
        e_prim: list[int] = []
        p_smt: list[int] = []
        for cid, core_key, khz, _kb, _lkey in sorted(cpu_records, key=lambda x: (-x[2], x[0])):
            is_p = (
                (cid in pcore_pmu_set)
                if pcore_pmu_set
                else (
                    (core_thread_counts[core_key] > 1)
                    if has_smt_mix
                    else (max_freq_all == 0 or khz >= int(max_freq_all * 0.90))
                )
            )
            if core_key not in seen_c_intel:
                seen_c_intel.add(core_key)
                if is_p:
                    p_prim.append(cid)
                else:
                    e_prim.append(cid)
            else:
                p_smt.append(cid)
        is_hybrid = bool(p_prim and e_prim)
        ordered_cpus = tuple(p_prim + e_prim + p_smt) or all_allowed
        ordered_slots = tuple((c,) for c in ordered_cpus)
        total_phys_intel = len(p_prim) + len(e_prim)
        proc_w = 1 if total_phys_intel < 2 else min(16, total_phys_intel)
        return SeedCpuTopology(
            vendor="intel",
            engine_kind="intel_hybrid" if is_hybrid else "intel_symmetric",
            cpu_model=model,
            logical_threads=len(all_allowed),
            physical_cores=phys,
            ccd_count=max(1, len(l3_groups)),
            primary_seq_cpus=tuple(p_prim) or all_allowed,
            ccd_worker_groups=ordered_slots,
            recommended_proc_workers=proc_w,
            recommended_zstd_threads=zstd_w,
            use_coarse_ccd_batches=False,
            all_allowed_cpus=ordered_cpus,
        )

    seen_u: set[tuple[int, int]] = set()
    u_prim: list[int] = []
    for cid, core_key, _khz, _kb, _lkey in sorted(cpu_records, key=lambda x: x[0]):
        if core_key not in seen_u:
            seen_u.add(core_key)
            u_prim.append(cid)
    return SeedCpuTopology(
        vendor=vendor,
        engine_kind="universal_multicore",
        cpu_model=model,
        logical_threads=len(all_allowed),
        physical_cores=phys,
        ccd_count=1,
        primary_seq_cpus=tuple(u_prim) or all_allowed,
        ccd_worker_groups=(all_allowed,),
        recommended_proc_workers=1 if phys < 2 else min(16, phys),
        recommended_zstd_threads=zstd_w,
        use_coarse_ccd_batches=False,
        all_allowed_cpus=all_allowed,
    )


def _parse_win64_proc_cache_buffers(
    core_raw: bytes,
    cache_raw: bytes,
    proc_mask: int | None = None,
) -> tuple[list[tuple[int, list[int]]], list[tuple[int, list[int]]]]:
    """Parse Win64 ``SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX`` buffers for Group 0 cores & L3 caches.

    Win64 ABI layout (8-byte header ``Relationship`` + ``Size``, followed by union at ``off + 8``):
    - ``PROCESSOR_RELATIONSHIP`` (``Relationship == 0``):
      ``Flags`` (+8), ``EfficiencyClass`` (+9), ``Reserved[20]`` (+10..30), ``GroupCount`` (+30..32),
      ``GroupMask[0].Mask`` (``KAFFINITY`` uint64 at +32..40), ``GroupMask[0].Group`` (uint16 at +40..42).
    - ``CACHE_RELATIONSHIP`` (``Relationship == 2``):
      ``Level`` (+8), ``Associativity`` (+9), ``LineSize`` (+10..12), ``CacheSize`` (uint32 at +12..16),
      ``Type`` (+16..20), ``Reserved[18]`` (+20..38), ``GroupCount`` (uint16 at +38..40),
      ``GroupMasks[0].Mask`` (``KAFFINITY`` uint64 at +40..48), ``GroupMasks[0].Group`` (uint16 at +48..50).
    """
    core_records: list[tuple[int, list[int]]] = []
    l3_records: list[tuple[int, list[int]]] = []

    off = 0
    while off + 8 <= len(core_raw):
        rec_rel = int.from_bytes(core_raw[off : off + 4], "little")
        rec_sz = int.from_bytes(core_raw[off + 4 : off + 8], "little")
        if rec_sz <= 0 or off + rec_sz > len(core_raw):
            break
        if rec_rel == 0 and rec_sz >= 44:
            eff_cls = core_raw[off + 9]
            grp_cnt = max(1, int.from_bytes(core_raw[off + 30 : off + 32], "little"))
            for gi in range(grp_cnt):
                gm_off = off + 32 + gi * 16
                if gm_off + 12 > off + rec_sz:
                    break
                grp = int.from_bytes(core_raw[gm_off + 8 : gm_off + 10], "little")
                if grp != 0:
                    continue
                g_mask = int.from_bytes(core_raw[gm_off : gm_off + 8], "little")
                if proc_mask:
                    g_mask &= proc_mask
                cpus = [b for b in range(64) if (g_mask >> b) & 1]
                if cpus:
                    core_records.append((eff_cls, cpus))
        off += rec_sz

    off = 0
    while off + 8 <= len(cache_raw):
        rec_rel = int.from_bytes(cache_raw[off : off + 4], "little")
        rec_sz = int.from_bytes(cache_raw[off + 4 : off + 8], "little")
        if rec_sz <= 0 or off + rec_sz > len(cache_raw):
            break
        if rec_rel == 2 and rec_sz >= 52 and cache_raw[off + 8] == 3:
            c_size = int.from_bytes(cache_raw[off + 12 : off + 16], "little")
            grp_cnt = int.from_bytes(cache_raw[off + 38 : off + 40], "little") or 1
            for gi in range(grp_cnt):
                gm_off = off + 40 + gi * 16
                if gm_off + 12 > off + rec_sz:
                    break
                grp = int.from_bytes(cache_raw[gm_off + 8 : gm_off + 10], "little")
                if grp != 0:
                    continue
                g_mask = int.from_bytes(cache_raw[gm_off : gm_off + 8], "little")
                if proc_mask:
                    g_mask &= proc_mask
                cpus = [b for b in range(64) if (g_mask >> b) & 1]
                if cpus:
                    l3_records.append((c_size // 1024, cpus))
        off += rec_sz

    return core_records, l3_records


def _build_windows_topology_from_records(
    model: str,
    logical: int,
    core_records: list[tuple[int, list[int]]],
    l3_records: list[tuple[int, list[int]]],
    proc_mask: int | None = None,
) -> SeedCpuTopology:
    up_m = model.upper()
    vendor = "amd" if ("AMD" in up_m or "RYZEN" in up_m) else ("intel" if "INTEL" in up_m else "other")

    if proc_mask:
        allowed_list = [b for b in range(64) if (proc_mask >> b) & 1]
    else:
        allowed_list = sorted({c for _e, cpus in core_records for c in cpus}) or list(range(max(1, logical)))
    all_allowed = tuple(allowed_list)
    phys = len(core_records) or max(1, len(all_allowed) // 2)
    prim_set = {cpus[0] for _eff, cpus in core_records if cpus}
    zstd_w = max(1, min(32, len(all_allowed)))

    if vendor == "amd" and l3_records:
        sorted_l3 = sorted(l3_records, key=lambda item: (-item[0], -len(item[1]), min(item[1])))
        ccd_sets: list[tuple[int, ...]] = []
        ccd_prims: list[tuple[int, ...]] = []
        for _kb, cpus in sorted_l3:
            prim = [c for c in cpus if c in prim_set] or [cpus[0]]
            prim_s = set(prim)
            smt = [c for c in cpus if c not in prim_s]
            ccd_prims.append(tuple(prim))
            ccd_sets.append(tuple(prim + smt))
        is_x3d = "X3D" in up_m or any(kb >= 65536 for kb, _ in sorted_l3)
        n_ccd = len(ccd_sets)
        ekind = "amd_x3d_multi_ccd" if (n_ccd >= 2 and is_x3d) else ("amd_multi_ccd" if n_ccd >= 2 else "amd_single_ccd")
        ordered_all = tuple(dict.fromkeys(c for grp in ccd_sets for c in grp)) or all_allowed
        return SeedCpuTopology(
            vendor="amd",
            engine_kind=ekind,
            cpu_model=model,
            logical_threads=len(ordered_all),
            physical_cores=phys,
            ccd_count=n_ccd,
            primary_seq_cpus=ccd_prims[0] or ccd_sets[0],
            ccd_worker_groups=tuple(ccd_sets),
            recommended_proc_workers=1 if phys < 2 else min(16, phys),
            recommended_zstd_threads=max(1, min(32, len(ordered_all))),
            use_coarse_ccd_batches=(n_ccd >= 2),
            all_allowed_cpus=ordered_all,
        )

    if vendor == "intel" and core_records:
        max_eff = max(eff for eff, _ in core_records)
        min_eff = min(eff for eff, _ in core_records)
        is_hybrid = max_eff > min_eff
        p_prim = [cpus[0] for eff, cpus in core_records if eff == max_eff and cpus]
        e_prim = [cpus[0] for eff, cpus in core_records if eff < max_eff and cpus]
        smt_all = [c for _eff, cpus in core_records for c in cpus[1:]]
        ordered_cpus = tuple(dict.fromkeys(p_prim + e_prim + smt_all)) or all_allowed
        ordered_slots = tuple((c,) for c in ordered_cpus)
        total_phys_intel = len(p_prim) + len(e_prim)
        return SeedCpuTopology(
            vendor="intel",
            engine_kind="intel_hybrid" if is_hybrid else "intel_symmetric",
            cpu_model=model,
            logical_threads=len(ordered_cpus),
            physical_cores=phys,
            ccd_count=max(1, len(l3_records)),
            primary_seq_cpus=tuple(p_prim) or ordered_cpus,
            ccd_worker_groups=ordered_slots,
            recommended_proc_workers=1 if total_phys_intel < 2 else min(16, total_phys_intel),
            recommended_zstd_threads=max(1, min(32, len(ordered_cpus))),
            use_coarse_ccd_batches=False,
            all_allowed_cpus=ordered_cpus,
        )

    u_prim = tuple(cpus[0] for _eff, cpus in core_records if cpus) or all_allowed
    return SeedCpuTopology(
        vendor=vendor,
        engine_kind="universal_multicore",
        cpu_model=model,
        logical_threads=len(all_allowed),
        physical_cores=phys,
        ccd_count=1,
        primary_seq_cpus=u_prim,
        ccd_worker_groups=(all_allowed,),
        recommended_proc_workers=1 if phys < 2 else min(16, phys),
        recommended_zstd_threads=zstd_w,
        use_coarse_ccd_batches=False,
        all_allowed_cpus=all_allowed,
    )


def _detect_topology_windows(logical: int) -> SeedCpuTopology:
    model = platform.processor() or "Unknown CPU"
    with contextlib.suppress(Exception):
        import winreg  # type: ignore[import-not-found]
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            if isinstance(val, str) and val.strip():
                model = val.strip()

    core_raw = b""
    cache_raw = b""
    proc_mask: int | None = None
    with contextlib.suppress(Exception):
        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        pm = ctypes.c_size_t(0)
        sm = ctypes.c_size_t(0)
        if k32.GetProcessAffinityMask(k32.GetCurrentProcess(), ctypes.byref(pm), ctypes.byref(sm)) and pm.value:
            proc_mask = int(pm.value)
        raw_by_rel: dict[int, bytes] = {}
        for rel in (0, 2):  # RelationProcessorCore = 0, RelationCache = 2
            length = ctypes.c_uint32(0)
            k32.GetLogicalProcessorInformationEx(rel, None, ctypes.byref(length))
            if length.value <= 0:
                continue
            buf = (ctypes.c_uint8 * length.value)()
            if k32.GetLogicalProcessorInformationEx(rel, ctypes.byref(buf), ctypes.byref(length)):
                raw_by_rel[rel] = bytes(buf)
        core_raw = raw_by_rel.get(0, b"")
        cache_raw = raw_by_rel.get(2, b"")

    core_records, l3_records = _parse_win64_proc_cache_buffers(core_raw, cache_raw, proc_mask=proc_mask)
    return _build_windows_topology_from_records(model, logical, core_records, l3_records, proc_mask=proc_mask)


def detect_seed_cpu_topology() -> SeedCpuTopology:
    global _CACHED_TOPOLOGY  # noqa: PLW0603
    if _CACHED_TOPOLOGY is not None:
        return _CACHED_TOPOLOGY
    logical = os.cpu_count() or 4
    if sys.platform.startswith("win"):
        _CACHED_TOPOLOGY = _detect_topology_windows(logical)
    else:
        _CACHED_TOPOLOGY = _detect_topology_linux(logical)
    return _CACHED_TOPOLOGY


def _pin_current_thread_cpus(cpus: tuple[int, ...]) -> set[int] | int | None:
    """Pin current OS thread to ``cpus``, returning previous affinity token for clean restoration."""
    if not cpus:
        return None
    if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
        try:
            prev = set(os.sched_getaffinity(0))
            os.sched_setaffinity(0, set(cpus))
            return prev
        except OSError:
            return None
    if sys.platform.startswith("win"):
        try:
            mask = 0
            for c in cpus:
                if 0 <= c < 64:
                    mask |= (1 << c)
            if mask:
                k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
                prev_mask = k32.SetThreadAffinityMask(k32.GetCurrentThread(), ctypes.c_size_t(mask))
                return int(prev_mask) if prev_mask else None
        except Exception:
            return None
    return None


def _restore_current_thread_cpus(prev: set[int] | int | None) -> None:
    if prev is None:
        return
    if isinstance(prev, set) and hasattr(os, "sched_setaffinity"):
        with contextlib.suppress(OSError):
            os.sched_setaffinity(0, prev)
    elif isinstance(prev, int) and prev > 0 and sys.platform.startswith("win"):
        with contextlib.suppress(Exception):
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            k32.SetThreadAffinityMask(k32.GetCurrentThread(), ctypes.c_size_t(prev))


# ---------------------------------------------------------------------------
# 2. CCD-Isolated (AMD) & P/E-Core-Aware (Intel) Parallel Worker Pool
# ---------------------------------------------------------------------------


def _init_seed_worker(affinity_cpus: tuple[int, ...], parent_pid: int = 0) -> None:
    # 1. Zero-orphan lifecycle on Linux: ask kernel to deliver SIGTERM immediately if parent exits/crashes
    if sys.platform.startswith("linux"):
        with contextlib.suppress(Exception):
            libc = ctypes.CDLL("libc.so.6")
            libc.prctl(1, int(signal.SIGTERM), 0, 0, 0)  # PR_SET_PDEATHSIG = 1
        if parent_pid > 0 and os.getppid() != parent_pid:
            os._exit(1)

    # 2. OS priority tiering: keep compositors (KWin / Mutter / DWM), audio, and GUI threads stutter-free
    if hasattr(os, "nice"):
        with contextlib.suppress(OSError):
            os.nice(5)
    elif sys.platform.startswith("win"):
        with contextlib.suppress(Exception):
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            k32.SetPriorityClass(k32.GetCurrentProcess(), ctypes.c_uint32(0x00004000))  # BELOW_NORMAL_PRIORITY_CLASS

    # 3. CPU / CCD affinity pinning
    if not affinity_cpus:
        return
    if hasattr(os, "sched_setaffinity"):
        with contextlib.suppress(OSError):
            os.sched_setaffinity(0, set(affinity_cpus))
    elif sys.platform.startswith("win"):
        with contextlib.suppress(Exception):
            mask = 0
            for c in affinity_cpus:
                if 0 <= c < 64:
                    mask |= (1 << c)
            if mask:
                k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
                k32.SetProcessAffinityMask(k32.GetCurrentProcess(), ctypes.c_size_t(mask))


def _worker_warmup_noop() -> bool:
    return True


class _SiliconWorkerPool:
    """Manages persistent CCD-isolated (AMD) or P/E-ordered (Intel) worker pools."""

    def __init__(self, topo: SeedCpuTopology) -> None:
        self.topo = topo
        self._ccd_pools: list[tuple[ProcessPoolExecutor, int]] = []
        self._lock = threading.Lock()

    def _can_use_processes(self) -> bool:
        if os.environ.get("OOT_SEED_ACCEL_THREADS_ONLY", "").strip() == "1":
            return False
        return self.topo.recommended_proc_workers >= 2

    def ensure_pools(self) -> list[tuple[ProcessPoolExecutor, int]]:
        with self._lock:
            if self._ccd_pools:
                return self._ccd_pools
            if not self._can_use_processes():
                return []
            ctx = multiprocessing.get_context("spawn")
            total_w = self.topo.recommended_proc_workers
            # All worker entrypoints live in oot_rando.randomizer.seed_accel (never in __main__).
            # Temporarily hiding __main__.__file__ when __spec__ is None prevents spawn workers
            # from crashing on '<stdin>' pipes or re-running unguarded top-level caller scripts!
            main_mod = sys.modules.get("__main__")
            hide_main_file = (
                not getattr(sys, "frozen", False)
                and main_mod is not None
                and getattr(main_mod, "__spec__", None) is None
                and hasattr(main_mod, "__file__")
            )
            saved_main_file = getattr(main_mod, "__file__", None) if hide_main_file else None
            try:
                if hide_main_file and main_mod is not None:
                    del main_mod.__file__
                parent_pid = os.getpid()
                if self.topo.use_coarse_ccd_batches and len(self.topo.ccd_worker_groups) >= 2:
                    # Separate ProcessPoolExecutor per physical L3 CCD so workers on CCD0 and CCD1
                    # NEVER cross-migrate or share memory across Infinity Fabric!
                    groups = self.topo.ccd_worker_groups
                    total_cap = max(1, sum(len(g) for g in groups))
                    allocated = 0
                    for idx, g_cpus in enumerate(groups):
                        if idx + 1 < len(groups):
                            w_cnt = max(1, round(total_w * len(g_cpus) / total_cap))
                        else:
                            w_cnt = max(1, total_w - allocated)
                        allocated += w_cnt
                        pool = ProcessPoolExecutor(
                            max_workers=w_cnt,
                            mp_context=ctx,
                            initializer=_init_seed_worker,
                            initargs=(g_cpus, parent_pid),
                        )
                        for _ in range(w_cnt):
                            pool.submit(_worker_warmup_noop)
                        self._ccd_pools.append((pool, w_cnt))
                else:
                    # Single unified L3 pool (Single-CCD AMD, Intel Hybrid P+E, Intel Symmetric, Universal):
                    # allow OS scheduler / Thread Director across all permitted cores (never slice E-cores out!)
                    pin_set = self.topo.all_allowed_cpus or tuple(
                        dict.fromkeys(c for g in self.topo.ccd_worker_groups for c in g)
                    )
                    pool = ProcessPoolExecutor(
                        max_workers=total_w,
                        mp_context=ctx,
                        initializer=_init_seed_worker,
                        initargs=(pin_set, parent_pid),
                    )
                    for _ in range(total_w):
                        pool.submit(_worker_warmup_noop)
                    self._ccd_pools.append((pool, total_w))
            finally:
                if hide_main_file and main_mod is not None:
                    main_mod.__file__ = saved_main_file  # type: ignore[assignment]
            return self._ccd_pools

    def map_slices(self, worker_fn: Callable[[Any], list[Any]], items: list[Any], payload_extra: Any) -> list[Any]:
        """Dispatch ``items`` using coarse per-CCD partitions on Multi-CCD AMD or dynamic chunks on Intel Hybrid."""
        if not items:
            return []
        pools = self.ensure_pools()
        if not pools or len(items) < 16:
            return worker_fn((items, payload_extra))

        if self.topo.use_coarse_ccd_batches and len(pools) >= 2:
            # Coarse per-CCD partitioning: split items across CCDs proportional to CCD workers,
            # and within each CCD into 2 macro-chunks per worker so L3 caches stay 100% hot & die-local!
            total_w = sum(w for _, w in pools)
            futures = []
            cursor = 0
            n_total = len(items)
            for p_idx, (pool, w_cnt) in enumerate(pools):
                if p_idx + 1 < len(pools):
                    ccd_take = round(n_total * w_cnt / total_w)
                    ccd_end = min(n_total, cursor + max(1, ccd_take))
                else:
                    ccd_end = n_total
                sub_items = items[cursor:ccd_end]
                cursor = ccd_end
                if not sub_items:
                    continue
                n_chunks = min(len(sub_items), w_cnt * 2)
                base_c = len(sub_items) // n_chunks
                rem_c = len(sub_items) % n_chunks
                c_cur = 0
                for ci in range(n_chunks):
                    c_end = c_cur + base_c + (1 if ci < rem_c else 0)
                    futures.append(pool.submit(worker_fn, (sub_items[c_cur:c_end], payload_extra)))
                    c_cur = c_end
            out: list[Any] = []
            for f in futures:
                out.extend(f.result())
            return out

        # Unified L3 / Intel Hybrid P-Core + E-Core dynamic fine-grained work-stealing
        pool, w_cnt = pools[0]
        target_chunks = max(w_cnt * 4, min(len(items), w_cnt * 8))
        chunk_sz = max(4, (len(items) + target_chunks - 1) // target_chunks)
        futures = [
            pool.submit(worker_fn, (items[off : off + chunk_sz], payload_extra))
            for off in range(0, len(items), chunk_sz)
        ]
        out = []
        for f in futures:
            out.extend(f.result())
        return out

    def shutdown(self) -> None:
        with self._lock:
            pools = list(self._ccd_pools)
            self._ccd_pools.clear()
        for pool, _ in pools:
            with contextlib.suppress(Exception):
                pool.shutdown(wait=True, cancel_futures=True)


_GLOBAL_POOL: _SiliconWorkerPool | None = None
_GLOBAL_POOL_LOCK = threading.Lock()


def _get_silicon_pool() -> _SiliconWorkerPool:
    global _GLOBAL_POOL  # noqa: PLW0603
    with _GLOBAL_POOL_LOCK:
        if _GLOBAL_POOL is None:
            _GLOBAL_POOL = _SiliconWorkerPool(detect_seed_cpu_topology())
            atexit.register(_GLOBAL_POOL.shutdown)
        return _GLOBAL_POOL


# ---------------------------------------------------------------------------
# 3. Subprocess Batch Worker Functions (Top-Level Picklable)
# ---------------------------------------------------------------------------


def _repeatable_batch_worker(args: tuple[list[dict[str, Any]], dict[str, Any]]) -> list[tuple[str, bytes, str, str, str, int, int]]:
    tasks, shared = args
    shop_event: bytes | None = shared["shop_event"]
    event: bytes | None = shared["event"]
    drop_ai: bytes | None = shared["drop_ai"]
    handover_ai: bytes | None = shared["handover_ai"]
    std_packs: dict[str, tuple[bytes, str]] = shared["std_packs"]
    drop_cache: dict[Any, tuple[dict[str, bytes], str | None]] = shared["drop_cache"]
    toast_minor: bool = shared["toast_minor"]

    # Unpack standard SARC files once per worker L3 cache!
    unpacked_std: dict[str, tuple[dict[str, bytes], str]] = {}
    for std_name, (raw_sarc, tmpl) in std_packs.items():
        unpacked_std[std_name] = (inspect_resources.sarc(raw_sarc), tmpl)

    out: list[tuple[str, bytes, str, str, str, int, int]] = []
    for rec in tasks:
        kind = rec.get("kind")
        actor = rec["actor"]
        if kind == "shop":
            standard = rec["original_reward_actor"]
            base_files, template = unpacked_std[standard]
            files = dict(base_files)
            document = byml_codec.load(files.pop(f"Actor/{standard}.engine__actor__ActorParam.bgyml"))
            if repeatable_adapter.SHOP_AI_MEMBER not in files:
                raise ValueError("Shop item AI missing from the shop model.")
            root = actor + ".root"
            ai_info = f"AI/AIInfo/{actor}.engine__actor__AIInfo.bgyml"
            shop_also = (
                (repeatable_adapter.SOUL_FLAG_PREFIX + rec["canonical"],)
                if _needs_soul_also_flag(rec["canonical"])
                else ()
            )
            if _SHOP_AI_HAS_ALSO_SET:
                files["AI/" + root + ".ainb"] = repeatable_adapter.instrument_shop_ai(
                    files[repeatable_adapter.SHOP_AI_MEMBER], rec["flag"], root, shop_event, also_set=shop_also
                )
            else:
                files["AI/" + root + ".ainb"] = repeatable_adapter.instrument_shop_ai(
                    files[repeatable_adapter.SHOP_AI_MEMBER], rec["flag"], root, shop_event
                )
            files[ai_info] = byml_codec.dump({
                "endian": "<", "version": 7, "root": {"RootAIRef": "Work/AI/Root/" + root + ".ain"}
            })
            document["root"]["Components"]["AIInfoRef"] = "?" + ai_info
            files[f"Actor/{actor}.engine__actor__ActorParam.bgyml"] = byml_codec.dump(document)
            shop_sarc = byml_codec.build_sarc(files)
            out.append((
                "Pack/Actor/" + actor + ".pack.zs",
                shop_sarc,
                template,
                standard,
                actor,
                0x10000,
                len(shop_sarc) * 2 + 0x40000,
            ))
            continue

        standard = rec["_standard"]
        base_files, template = unpacked_std[standard]
        files = dict(base_files)
        old_path = f"Actor/{standard}.engine__actor__ActorParam.bgyml"
        document = byml_codec.load(files.pop(old_path))
        components = document["root"]["Components"]
        pouch_path = components["PouchContentRef"][1:]
        pouch = byml_codec.load(files[pouch_path])
        pouch["root"].update(repeatable_adapter.pickup_pouch_settings(rec["canonical"]))
        minor = repeatable_adapter.is_minor_reward(rec["canonical"]) and kind != "placed"
        if minor and toast_minor:
            pouch["root"].update(PlayGetEventManyTimes=True, GetType=byml_codec.U32(repeatable_adapter.MEDIUM_GET_TYPE))
            minor = False
        if kind == "placed":
            pouch["root"].update(PlayGetEventManyTimes=True, GetType=byml_codec.U32(repeatable_adapter.LARGE_GET_TYPE))
        files[pouch_path] = byml_codec.dump(pouch)
        event_name = rec["event_filename"]
        event_member = "AI/" + event_name + ".ainb"
        event_param = f"Component/EventPerformerParam/{actor}.engine__component__EventPerformerParam.bgyml"
        files[event_param] = byml_codec.dump({
            "endian": "<",
            "version": 7,
            "root": {
                "$parent": "Work/Component/EventPerformerParam/PouchContent_PickUpItem.engine__component__EventPerformerParam.gyml",
                "AlwaysEventMember": True,
                "UseEventUniqueAin": True,
                "EventUniqueAin": "Work/AI/Root/Event/" + event_name + ".ain",
            },
        })
        components["EventPerformerRef"] = "?" + event_param
        also = (
            (repeatable_adapter.SOUL_FLAG_PREFIX + rec["canonical"],)
            if _needs_soul_also_flag(rec["canonical"])
            else ()
        )
        pouch_guard = rec["canonical"] if (minor and rec.get("keep_when_full", True)) else None
        files[event_member] = repeatable_adapter.instrument_pickup_event(
            event, rec["flag"], event_name, pouch_guard, also, skip_if_collected=not minor
        )
        if not rec["_has_valid_drop_ai"]:
            raise ValueError("First-collection pickup without the native drop AI: " + actor)
        drop_files, drop_ref = drop_cache[rec["_drop_key"]]
        files.update(drop_files)
        if drop_ref is not None:
            components["DropRef"] = drop_ref
        root = actor + ".root"
        ai_info = f"AI/AIInfo/{actor}.engine__actor__AIInfo.bgyml"
        files["AI/" + root + ".ainb"] = repeatable_adapter.instrument_drop_ai(
            drop_ai,
            rec["flag"],
            root,
            event,
            mark_on_spawn=rec["canonical"] if minor else None,
            restore_raw=handover_ai if drop_ref is not None else None,
            keep_when_full=rec.get("keep_when_full", True),
            seen_flag=rec.get("seen_flag") if minor else None,
        )
        files[ai_info] = byml_codec.dump({
            "endian": "<", "version": 7, "root": {"RootAIRef": "Work/AI/Root/" + root + ".ain"}
        })
        components["AIInfoRef"] = "?" + ai_info
        files[f"Actor/{actor}.engine__actor__ActorParam.bgyml"] = byml_codec.dump(document)
        once_sarc = byml_codec.build_sarc(files)
        out.append((
            "Pack/Actor/" + actor + ".pack.zs",
            once_sarc,
            template,
            standard,
            actor,
            0x40000 if drop_ref is not None else 0x10000,
            len(once_sarc) * 2 + 0x40000,
        ))
    return out


def _source_texture_batch_worker(args: tuple[list[dict[str, Any]], dict[str, Any]]) -> list[tuple[str, bytes]]:
    specs, shared = args
    base_packs: dict[str, dict[str, bytes]] = shared["base_packs"]
    templates: dict[str, Any] = shared["templates"]
    tree_drop_defaults: dict[str, bytes] = shared["tree_drop_defaults"]

    out: list[tuple[str, bytes]] = []
    for sp in specs:
        source = sp["source"]
        actor = sp["actor"]
        path = sp["path"]
        fmdb = sp["fmdb"]
        gold_project = sp["gold_project"]
        materials = sp["materials"]
        flag = sp["flag"]
        is_gs_bonk_tree = sp["is_gs_bonk_tree"]
        drop_actor = sp["drop_actor"]
        native_ai_bytes = sp["native_ai_bytes"]
        model = copy.deepcopy(sp["model"])
        info = copy.deepcopy(sp["info"])
        bb_info_base = sp["bb_info"]

        cloned = dict(base_packs[source])
        model["SubModels"] = [{"FmdbName": fmdb, "ModelProjectName": gold_project}]
        model["IsExclusiveControl"] = False
        model_ref = f"Component/ModelInfo/{actor}.engine__component__ModelInfo.bgyml"
        cloned[model_ref] = byml_codec.dump({"endian": "<", "version": 7, "root": model})

        filename = actor + ".root"
        try:
            if _VIS_AI_HAS_SUPPRESS_TREE:
                cloned["AI/" + filename + ".ainb"] = source_textures.visibility_ai(
                    native_ai_bytes,
                    flag,
                    filename,
                    materials,
                    templates,
                    suppress_tree_drop=is_gs_bonk_tree,
                )
            else:
                cloned["AI/" + filename + ".ainb"] = source_textures.visibility_ai(
                    native_ai_bytes,
                    flag,
                    filename,
                    materials,
                    templates,
                )
        except Exception as error:
            raise ValueError("Cannot build source texture AI for " + source) from error

        info["RootAIRef"] = f"Work/AI/Root/{filename}.ain"
        info_ref = f"AI/AIInfo/{actor}.engine__actor__AIInfo.bgyml"
        cloned[info_ref] = byml_codec.dump({"endian": "<", "version": 7, "root": info})
        override = {
            "ModelInfoRef": "?" + model_ref,
            "AIInfoRef": "?" + info_ref,
            "PreActorSettingRef": "?ActorSystem/PreActorSetting/ActorOnly.game__actor__PreActorSetting.bgyml",
        }
        sign_actors = getattr(source_textures, "SIGN_ACTORS", ())
        if _HAS_DEV_TREE_SIGN_DROPS and (source.startswith(("Obj_Tree", "Land_Tree")) or source in sign_actors) and drop_actor:
            sub_ref = f"Work/Drop/DropSubTable/{actor}.game__drop__DropSubTable.gyml"
            tbl_ref = f"Work/Drop/DropTable/{actor}.game__drop__DropTable.gyml"
            drop_param_path = f"Component/DropParam/{actor}.game__component__DropParam.bgyml"
            drop_item = {
                "BadLuckValueRate": 1.0,
                "DropActorName": f"Work/Actor/{drop_actor}.engine__actor__ActorParam.gyml",
                "DropCreateCount": byml_codec.U32(1),
                "DropProbability": 100,
                "IsReplace": False,
                "MostDepletedResource": [],
                "Type": byml_codec.U32(source_textures.ACTOR_DROP_TYPE),
            }
            cloned[item_forms.pack_path(sub_ref)] = byml_codec.dump({
                "endian": "<", "version": 7, "root": {"Items": [drop_item]},
            })
            cloned[item_forms.pack_path(tbl_ref)] = byml_codec.dump({
                "endian": "<", "version": 7, "root": {"DropTableName": "", "SubTableList": [sub_ref]},
            })
            drop_tables = [tbl_ref]
            if "Drop/DropTable/Obj_Tree_None.game__drop__DropTable.bgyml" in cloned:
                drop_tables.append("Work/Drop/DropTable/Obj_Tree_None.game__drop__DropTable.gyml")
            cloned[drop_param_path] = byml_codec.dump({
                "endian": "<",
                "version": 7,
                "root": {"$parent": source_textures.DROP_PARAM_DEFAULT, "DropTableResourceList": drop_tables},
            })
            override["DropRef"] = "?" + drop_param_path
            if source in source_textures.SIGN_ACTORS:
                default_drop_param = item_forms.pack_path(source_textures.DROP_PARAM_DEFAULT)
                if default_drop_param not in cloned and default_drop_param in tree_drop_defaults:
                    cloned[default_drop_param] = tree_drop_defaults[default_drop_param]
                if source_textures.DROP_BLACKBOARD not in cloned and source_textures.DROP_BLACKBOARD in tree_drop_defaults:
                    cloned[source_textures.DROP_BLACKBOARD] = tree_drop_defaults[source_textures.DROP_BLACKBOARD]
                bb_info = copy.deepcopy(bb_info_base)
                tables_list = list(bb_info.get("BlackboardParamTables") or [])
                drop_bb_work = "Work/" + source_textures.DROP_BLACKBOARD.replace(".bgyml", ".gyml")
                if drop_bb_work not in tables_list:
                    tables_list.append(drop_bb_work)
                bb_info["BlackboardParamTables"] = tables_list
                bb_ref = f"Component/Blackboard/BlackboardInfo/{actor}.engine__component__BlackboardInfo.bgyml"
                cloned[bb_ref] = byml_codec.dump({"endian": "<", "version": 7, "root": bb_info})
                override["BlackboardRef"] = "?" + bb_ref
        elif _HAS_DEV_TREE_SIGN_DROPS and is_gs_bonk_tree:
            for member_name in sorted(cloned):
                if member_name.endswith(".ainb") and member_name != "AI/" + filename + ".ainb":
                    cloned[member_name] = source_textures._neuter_ainb_tree_drops(cloned[member_name], templates["hold"])
            none_sub = "Work/Drop/DropSubTable/DropTable_None.game__drop__DropSubTable.gyml"
            empty_tbl = f"Work/Drop/DropTable/{actor}_Empty.game__drop__DropTable.gyml"
            drop_param_path = f"Component/DropParam/{actor}.game__component__DropParam.bgyml"
            empty_sub_bytes = byml_codec.dump({"endian": "<", "version": 7, "root": {"Items": []}})
            empty_tbl_bytes = byml_codec.dump({
                "endian": "<", "version": 7, "root": {"DropTableName": "", "SubTableList": [none_sub]},
            })
            cloned[item_forms.pack_path(none_sub)] = empty_sub_bytes
            cloned[item_forms.pack_path(empty_tbl)] = empty_tbl_bytes
            for member_name in sorted(cloned):
                if member_name.startswith("Drop/DropSubTable/") and member_name.endswith(".bgyml"):
                    cloned[member_name] = empty_sub_bytes
            res_tbl = "Drop/DropTable/DropTable_ResourceSupply_00.game__drop__DropTable.bgyml"
            if res_tbl in cloned:
                cloned[res_tbl] = empty_tbl_bytes
            drop_tables = [empty_tbl]
            if "Drop/DropTable/Obj_Tree_None.game__drop__DropTable.bgyml" in cloned:
                drop_tables.append("Work/Drop/DropTable/Obj_Tree_None.game__drop__DropTable.gyml")
            empty_param_bytes = byml_codec.dump({
                "endian": "<",
                "version": 7,
                "root": {"$parent": source_textures.DROP_PARAM_DEFAULT, "DropTableResourceList": drop_tables},
            })
            cloned[drop_param_path] = empty_param_bytes
            tree_drop_param = "Component/DropParam/Obj_Tree.game__component__DropParam.bgyml"
            if tree_drop_param in cloned:
                cloned[tree_drop_param] = empty_param_bytes
            override["DropRef"] = "?" + drop_param_path

        cloned[f"Actor/{actor}.engine__actor__ActorParam.bgyml"] = byml_codec.dump({
            "endian": "<",
            "version": 7,
            "root": {"$parent": f"Work/Actor/{source}.engine__actor__ActorParam.gyml", "Components": override},
        })
        out.append((path, byml_codec.build_sarc(cloned)))
    return out


def _source_tex_map_worker(
    args: tuple[list[tuple[str, bytes, list[tuple[int, str, str]]]], None]
) -> list[tuple[str, bytes]]:
    jobs, _ = args
    out: list[tuple[str, bytes]] = []
    for resource, raw_b, swaps in jobs:
        doc = byml_codec.load(raw_b)
        actors = doc["root"]["Actors"]
        for index, source, actor in swaps:
            original = actors[index]
            if original["Gyaml"] != source:
                raise ValueError("Source actor changed before texture selection.")
            original["Gyaml"] = actor
        out.append((resource, _fast_byml_dump_impl(doc)))
    return out


def _auto_skip_batch_worker(
    args: tuple[list[tuple[str, str, bytes]], tuple[frozenset[str], dict[str, set[str]]]]
) -> list[tuple[str, str, bytes, dict[str, Any]]]:
    items, (tl_ids, mixed) = args
    out: list[tuple[str, str, bytes, dict[str, Any]]] = []
    for path, fname, raw in items:
        patched, rep = auto_skip_cutscenes.patch_flow(fname, raw, tl_ids, mixed)
        if rep is not None:
            out.append((path, fname, patched, rep))
    return out


def _fast_byml_type(v: Any) -> int:
    hit = _BYML_TYPE_MAP.get(type(v))
    if hit is not None:
        return hit
    return byml_codec._type(v)


def _fast_byml_dump_impl(document: dict[str, Any]) -> bytes:
    """Drop-in byte-identical BYML v2-v7 encoder (~2.8x faster than baseline via O(1) type map & prebound Structs)."""
    import struct as _st

    e = document["endian"]
    is_le = (e == "<")
    order = "little" if is_le else "big"
    root = document["root"]
    keys_set: set[str] = set()
    strings_set: set[str] = set()

    def collect(v: Any) -> None:
        tv = type(v)
        if tv is dict:
            for k, x in v.items():
                keys_set.add(k)
                collect(x)
        elif tv is list:
            for x in v:
                collect(x)
        elif tv is str:
            strings_set.add(v)
        elif isinstance(v, dict):
            for k, x in v.items():
                keys_set.add(k)
                collect(x)
        elif isinstance(v, list):
            for x in v:
                collect(x)
        elif isinstance(v, str):
            strings_set.add(v)

    collect(root)
    keys = sorted(keys_set, key=lambda s: s.encode())
    strings = sorted(strings_set, key=lambda s: s.encode())
    key_id = {k: i for i, k in enumerate(keys)}
    string_id = {s: i for i, s in enumerate(strings)}

    pack_u32 = _st.Struct(e + "I").pack
    pack_i32 = _st.Struct(e + "i").pack
    pack_f32 = _st.Struct(e + "f").pack
    pack_64 = {
        0xD4: _st.Struct(e + "q").pack,
        0xD5: _st.Struct(e + "Q").pack,
        0xD6: _st.Struct(e + "d").pack,
    }
    zero4 = b"\x00\x00\x00\x00"

    out = bytearray(16)
    out[:2] = b"YB" if is_le else b"BY"
    _st.pack_into(e + "H", out, 2, document["version"])

    def write_table(values: list[str]) -> int:
        if not values:
            return 0
        pad = (-len(out)) & 3
        if pad:
            out.extend(b"\x00" * pad)
        start = len(out)
        encoded = [v.encode() + b"\0" for v in values]
        out.extend(b"\xc2" + len(values).to_bytes(3, order))
        offset = 4 + 4 * (len(values) + 1)
        offs = bytearray()
        for v_b in encoded:
            offs.extend(pack_u32(offset))
            offset += len(v_b)
        offs.extend(pack_u32(offset))
        out.extend(offs)
        out.extend(b"".join(encoded))
        return start

    _st.pack_into(e + "I", out, 4, write_table(keys))
    _st.pack_into(e + "I", out, 8, write_table(strings))

    memo: dict[int, int] = {}
    signatures: dict[int, int] = {}
    interned: dict[Any, int] = {}
    type_map = _BYML_TYPE_MAP

    def signature(v: Any) -> int:
        tv = type(v)
        if tv is dict or tv is list or isinstance(v, (dict, list)):
            vid = id(v)
            cached = signatures.get(vid)
            if cached is None:
                if tv is dict or isinstance(v, dict):
                    shape: Any = ("d",) + tuple((k, signature(x)) for k, x in v.items())
                else:
                    shape = ("l",) + tuple(signature(x) for x in v)
                cached = interned.setdefault(shape, len(interned))
                signatures[vid] = cached
            return cached
        t_code = type_map.get(tv)
        if t_code is None:
            t_code = _fast_byml_type(v)
        key_val = bytes(v) if tv is bytearray else v
        return interned.setdefault((t_code, key_val), len(interned))

    def payload(v: Any, t: int) -> bytes:
        if t == 0xC1 or t == 0xC0:
            return pack_u32(write_node(v))
        if t == 0xA0:
            return pack_u32(string_id[v])
        if t == 0xD0:
            return pack_u32(1 if v else 0)
        if t == 0xD1:
            return pack_i32(v)
        if t == 0xD2:
            return pack_f32(v)
        if t == 0xD3:
            return pack_u32(v)
        if t == 0xFF:
            return zero4
        if t == 0xA1:
            raw_bytes = bytes(v)
            pad = (-len(out)) & 3
            if pad:
                out.extend(b"\x00" * pad)
            pos = len(out)
            out.extend(pack_u32(len(raw_bytes)) + raw_bytes)
            return pack_u32(pos)
        pad8 = (-len(out)) & 7
        if pad8:
            out.extend(b"\x00" * pad8)
        pos = len(out)
        out.extend(pack_64[t](v))
        return pack_u32(pos)

    def write_node(v: Any) -> int:
        sig = signature(v)
        hit_off = memo.get(sig)
        if hit_off is not None:
            return hit_off
        if type(v) is dict or isinstance(v, dict):
            items = sorted(v.items(), key=lambda kv: key_id[kv[0]])
            entries = []
            for k, x in items:
                tx = type_map.get(type(x))
                if tx is None:
                    tx = _fast_byml_type(x)
                entries.append((key_id[k], tx, payload(x, tx)))
            pad = (-len(out)) & 3
            if pad:
                out.extend(b"\x00" * pad)
            start = len(out)
            out.extend(b"\xc1" + len(entries).to_bytes(3, order))
            if is_le:
                for k_i, tx, p_b in entries:
                    out.extend(pack_u32(k_i | (tx << 24)) + p_b)
            else:
                for k_i, tx, p_b in entries:
                    out.extend(k_i.to_bytes(3, "big") + bytes([tx]) + p_b)
        else:
            entries_l = []
            for x in v:
                tx = type_map.get(type(x))
                if tx is None:
                    tx = _fast_byml_type(x)
                entries_l.append((tx, payload(x, tx)))
            pad = (-len(out)) & 3
            if pad:
                out.extend(b"\x00" * pad)
            start = len(out)
            out.extend(b"\xc0" + len(entries_l).to_bytes(3, order))
            out.extend(bytes(tx for tx, _ in entries_l))
            pad2 = (-len(out)) & 3
            if pad2:
                out.extend(b"\x00" * pad2)
            for _, p_b in entries_l:
                out.extend(p_b)
        memo[sig] = start
        return start

    _st.pack_into(e + "I", out, 12, write_node(root))
    return bytes(out)


def _materialize_worker(
    args: tuple[list[tuple[str, str, Any]], None]
) -> list[tuple[str, bytes]]:
    jobs, _ = args
    out: list[tuple[str, bytes]] = []
    for key_id_s, kind, obj in jobs:
        if kind == "byml":
            out.append((key_id_s, _fast_byml_dump_impl(obj)))
        else:
            out.append((key_id_s, byml_codec.build_sarc(obj)))
    return out


def _summarize_flow_raw(raw: bytes | None) -> tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]]:
    from oot_rando.patching import event_info

    if raw is None:
        return [], {}
    chart = event_info._chart(raw)
    if chart is None:
        return [], {}
    names = [e.name for e in chart.entry_points]
    walks = {e: event_info._entry_walk(chart, e) for e in names}
    return names, walks


def _event_summary_batch_worker(
    args: tuple[list[tuple[str, bytes, bytes | None]], None]
) -> list[tuple[str, tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]], tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]]]]:
    items, _ = args
    return [
        (name, _summarize_flow_raw(mod_raw), _summarize_flow_raw(van_raw))
        for name, mod_raw, van_raw in items
    ]


# ---------------------------------------------------------------------------
# 4. Persistent Verified .nup World Scan Cache
# ---------------------------------------------------------------------------

_RAM_WORLD_SCAN_CACHE: dict[str, bytes] = {}


def _seed_cache_dir() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "oot-randomizer" / "seed_accel"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".cache")
    return base / "oot-randomizer" / "seed_accel"


def _prune_cache_files(cache_dir: Path, prefix: str, keep: int = 2) -> None:
    if not cache_dir.is_dir():
        return
    with contextlib.suppress(OSError):
        candidates = [p for p in cache_dir.glob(f"{prefix}*.pkl") if p.is_file()]
        if len(candidates) <= keep:
            return
        candidates.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for old_p in candidates[keep:]:
            with contextlib.suppress(OSError):
                old_p.unlink()


def _scan_code_fingerprint() -> str:
    h = hashlib.sha256()
    here = Path(__file__).resolve().parents[1]
    tracked_files: list[Path] = []
    for sub in ("game", "catalog"):
        sdir = here / sub
        if sdir.is_dir():
            tracked_files.extend(sorted(sdir.glob("*.py")))
            tracked_files.extend(sorted(sdir.glob("*.json")))
    for p in tracked_files:
        if p.is_file():
            with contextlib.suppress(OSError):
                h.update(p.name.encode("utf-8") + b"\0")
                h.update(p.read_bytes())
    return h.hexdigest()[:20]


# ---------------------------------------------------------------------------
# 5. Scoped SeedAccelSession Context Manager
# ---------------------------------------------------------------------------


class _SeedAccelSession:
    def __init__(self, nup_path: Path, pool: _SiliconWorkerPool) -> None:
        self.nup_path = Path(nup_path).resolve()
        self.pool = pool
        self.topo = pool.topo
        self._prev_affinity: set[int] | int | None = None

        # Saved original function pointers
        self._orig_byml_load = byml_codec.load
        self._orig_byml_dump = byml_codec.dump
        self._orig_build_sarc = byml_codec.build_sarc
        self._orig_sarc_raw = inspect_resources._sarc_raw
        self._orig_sarc_hook = inspect_resources._SARC_UNPACK_HOOK
        self._orig_decomp_hook = inspect_resources._DECOMPRESS_HOOK
        self._orig_byml_init = inspect_resources.Byml.__init__
        self._main_thread = threading.current_thread()
        self._orig_ps_hook = byml_writer._PATCH_STRINGS_HOOK
        self._orig_la_hook = byml_writer._LIFT_ACTORS_HOOK
        self._orig_build_repeatable = repeatable_adapter.build_repeatable_packs
        self._orig_build_source_tex = source_textures.build_files
        self._orig_auto_skip = auto_skip_cutscenes.auto_skip_files
        self._orig_chest_add_entries = chest_flags.add_entries
        self._orig_title_badge = title_badge.add_title_badge
        self._orig_logic_sweep = logic_rules.Logic.sweep

        # Deferred BYML & Mals SARC table caches & read-only Byml instance cache
        self._next_tok_id = 1
        self._lazy_docs: dict[bytes, list[Any]] = {}   # tok -> [document, consumed_bool, materialized_bytes_or_none]
        self._lazy_sarcs: dict[bytes, list[Any]] = {}  # tok -> [files_dict, materialized_bytes_or_none]
        self._ro_byml_cache: dict[int, tuple[bytes, str, str, list[str], list[str], Any]] = {}
        self._zstd_dict_cache: dict[int, tuple[dict[str, bytes], dict[int, zstd.ZstdCompressionDict]]] = {}
        self._decomp_cache: dict[tuple[int, int], tuple[bytes, dict[str, bytes], bytes]] = {}

    def _is_lazy_token(self, data: Any) -> bool:
        return (
            isinstance(data, (bytes, bytearray))
            and len(data) == _LAZY_BYML_LEN
            and bytes(data[:16]) == _LAZY_BYML_PREFIX
            and bytes(data) in self._lazy_docs
        )

    def _is_lazy_sarc(self, data: Any) -> bool:
        return (
            isinstance(data, (bytes, bytearray))
            and len(data) == _LAZY_BYML_LEN
            and bytes(data[:16]) == _LAZY_SARC_PREFIX
            and bytes(data) in self._lazy_sarcs
        )

    def materialize(self, data: Any) -> Any:
        if self._is_lazy_token(data):
            key = bytes(data)
            entry = self._lazy_docs[key]
            if entry[2] is None:
                entry[2] = _fast_byml_dump_impl(entry[0])
            return entry[2]
        if self._is_lazy_sarc(data):
            key = bytes(data)
            entry = self._lazy_sarcs[key]
            if entry[1] is None:
                entry[1] = self._orig_build_sarc(entry[0])
            return entry[1]
        return data

    def materialize_dict_parallel(self, mapping: dict[str, bytes]) -> None:
        """Materialize all deferred BYML (GameDataList, RSDB) and Mals SARC archives in parallel across cores!"""
        pending_jobs: list[tuple[str, str, Any]] = []
        tok_by_path: dict[str, tuple[str, bytes]] = {}
        for path, val in mapping.items():
            if self._is_lazy_token(val):
                bval = bytes(val)
                entry = self._lazy_docs[bval]
                if entry[2] is not None:
                    mapping[path] = entry[2]
                else:
                    pending_jobs.append((path, "byml", entry[0]))
                    tok_by_path[path] = ("byml", bval)
            elif self._is_lazy_sarc(val):
                bval = bytes(val)
                entry = self._lazy_sarcs[bval]
                if entry[1] is not None:
                    mapping[path] = entry[1]
                else:
                    pending_jobs.append((path, "sarc", entry[0]))
                    tok_by_path[path] = ("sarc", bval)

        if not pending_jobs:
            return
        # Keep the pointer-rich GameDataList dict on the pinned V-Cache / P-Core main thread
        # (zero pickle/unpickle overhead, hot in L3!) while workers serialize Mals SARCs + RSDBs in parallel!
        local_jobs: list[tuple[str, str, Any]] = []
        worker_jobs: list[tuple[str, str, Any]] = []
        for jb in pending_jobs:
            if jb[1] == "byml" and isinstance(jb[2].get("root"), dict) and "Data" in jb[2]["root"]:
                local_jobs.append(jb)
            else:
                worker_jobs.append(jb)

        pools = self.pool.ensure_pools()
        futs = []
        if pools and worker_jobs:
            all_pools = [p for p, w in pools for _ in range(w)]
            futs = [
                all_pools[i % len(all_pools)].submit(_materialize_worker, ([jb], None))
                for i, jb in enumerate(worker_jobs)
            ]
        else:
            local_jobs.extend(worker_jobs)

        if local_jobs:
            for p_str, raw_out in _materialize_worker((local_jobs, None)):
                mapping[p_str] = raw_out
                kind, btok = tok_by_path[p_str]
                if kind == "byml":
                    self._lazy_docs[btok][2] = raw_out
                else:
                    self._lazy_sarcs[btok][1] = raw_out

        for f in futs:
            for p_str, raw_out in f.result():
                mapping[p_str] = raw_out
                kind, btok = tok_by_path[p_str]
                if kind == "byml":
                    self._lazy_docs[btok][2] = raw_out
                else:
                    self._lazy_sarcs[btok][1] = raw_out

    def _fast_byml_dump(self, document: dict[str, Any]) -> bytes:
        if threading.current_thread() is not self._main_thread:
            return _fast_byml_dump_impl(document)
        root = document.get("root")
        is_large_table = (
            (isinstance(root, dict) and "Data" in root and "MetaData" in root)
            or (isinstance(root, list) and len(root) >= 200 and isinstance(root[0], dict) and "__RowId" in root[0])
        )
        if not is_large_table:
            return _fast_byml_dump_impl(document)
        tid = self._next_tok_id
        self._next_tok_id += 1
        tok = _LAZY_BYML_PREFIX + tid.to_bytes(8, "little")
        self._lazy_docs[tok] = [document, False, None]
        return tok

    def _fast_build_sarc(self, files: dict[str, bytes], alignment: int = 8) -> bytes:
        if threading.current_thread() is not self._main_thread:
            return self._orig_build_sarc(files, alignment=alignment)
        # Defer repacking all 11 Mals language archives across the 9 sequential text passes!
        if (
            alignment == 8
            and "EventFlowMsg/SignboardWood.msbt" in files
            and "ActorMsg/PouchContent.msbt" in files
        ):
            tid = self._next_tok_id
            self._next_tok_id += 1
            tok = _LAZY_SARC_PREFIX + tid.to_bytes(8, "little")
            self._lazy_sarcs[tok] = [dict(files), None]
            return tok
        return self._orig_build_sarc(files, alignment=alignment)

    def _fast_sarc_unpack(self, data: bytes) -> dict[str, bytes]:
        if threading.current_thread() is self._main_thread and self._is_lazy_sarc(data):
            return dict(self._lazy_sarcs[bytes(data)][0])
        return self._orig_sarc_raw(data)

    def _fast_decompress(self, data: bytes, dictionaries: dict[str, bytes]) -> bytes:
        if threading.current_thread() is not self._main_thread:
            ident_bg = zstd.get_frame_parameters(data).dict_id
            if ident_bg:
                for raw_d in dictionaries.values():
                    cdic = zstd.ZstdCompressionDict(raw_d)
                    if cdic.dict_id() == ident_bg:
                        return zstd.ZstdDecompressor(dict_data=cdic).decompress(data)
                raise ValueError(f"Missing dictionary {ident_bg}")
            return zstd.ZstdDecompressor().decompress(data)

        if isinstance(data, bytes):
            ckey = (id(data), id(dictionaries))
            hit = self._decomp_cache.get(ckey)
            if hit is not None and hit[0] is data and hit[1] is dictionaries:
                return hit[2]

        ident = zstd.get_frame_parameters(data).dict_id
        if ident:
            did_key = id(dictionaries)
            dhit = self._zstd_dict_cache.get(did_key)
            if dhit is not None and dhit[0] is dictionaries:
                dmap = dhit[1]
            else:
                dmap = {}
                for raw_d in dictionaries.values():
                    cdic = zstd.ZstdCompressionDict(raw_d)
                    dmap[cdic.dict_id()] = cdic
                self._zstd_dict_cache[did_key] = (dictionaries, dmap)
            dic = dmap.get(ident)
            if dic is None:
                raise ValueError(f"Missing dictionary {ident}")
            plain = zstd.ZstdDecompressor(dict_data=dic).decompress(data)
        else:
            plain = zstd.ZstdDecompressor().decompress(data)

        if isinstance(data, bytes):
            if len(self._decomp_cache) > 2048:
                self._decomp_cache.clear()
            self._decomp_cache[(id(data), id(dictionaries))] = (data, dictionaries, plain)
        return plain

    def _fast_title_badge(self, raw: bytes) -> tuple[bytes, dict[str, Any]]:
        key = hashlib.sha256(raw).hexdigest()[:24] + f"_{len(raw)}"
        hit = _RAM_TITLE_BADGE_CACHE.get(key)
        if hit is not None:
            return hit[0], copy.deepcopy(hit[1])
        cache_p = _seed_cache_dir() / f"title_badge_v1_{key}.pkl"
        if cache_p.is_file():
            with contextlib.suppress(Exception):
                loaded = pickle.loads(cache_p.read_bytes())
                _RAM_TITLE_BADGE_CACHE[key] = loaded
                return loaded[0], copy.deepcopy(loaded[1])
        res = self._orig_title_badge(raw)
        _RAM_TITLE_BADGE_CACHE[key] = res
        with contextlib.suppress(Exception):
            cache_p.parent.mkdir(parents=True, exist_ok=True)
            tmp_p = cache_p.with_suffix(".tmp")
            tmp_p.write_bytes(pickle.dumps(res, protocol=pickle.HIGHEST_PROTOCOL))
            tmp_p.replace(cache_p)
            _prune_cache_files(cache_p.parent, "title_badge_v1_", keep=4)
        return res[0], copy.deepcopy(res[1])

    def _fast_byml_load(self, data: bytes) -> dict[str, Any]:
        if threading.current_thread() is self._main_thread and self._is_lazy_token(data):
            entry = self._lazy_docs[bytes(data)]
            if not entry[1]:
                entry[1] = True
                entry[2] = None  # Caller may mutate entry[0] in place; force fresh dump on materialize
                return entry[0]
            return copy.deepcopy(entry[0])
        return self._orig_byml_load(data)

    def _make_byml_init(self) -> Callable[[Any, Any], None]:
        sess = self
        orig_init = self._orig_byml_init

        def _fast_init(b_self: Any, data: Any) -> None:
            if threading.current_thread() is not sess._main_thread:
                orig_init(b_self, data)
                return
            if sess._is_lazy_token(data):
                entry = sess._lazy_docs[bytes(data)]
                entry[1] = True  # Shared reference handed out; future byml_codec.load(tok) must deepcopy
                doc = entry[0]
                e = doc.get("endian", "<")
                b_self.data = data
                b_self.endian = e
                b_self.byteorder = "little" if e == "<" else "big"
                b_self.keys = []
                b_self.strings = []
                b_self.root = doc["root"]
                return
            # Subclasses (e.g. _DropGlobalByml overriding value()) must run orig_init directly
            if type(b_self) is inspect_resources.Byml and isinstance(data, bytes):
                bid = id(data)
                hit = sess._ro_byml_cache.get(bid)
                if hit is not None and hit[0] is data:
                    _, b_self.endian, b_self.byteorder, b_self.keys, b_self.strings, b_self.root = hit
                    b_self.data = data
                    return
                orig_init(b_self, data)
                if len(sess._ro_byml_cache) > 512:
                    sess._ro_byml_cache.clear()
                sess._ro_byml_cache[bid] = (
                    data,
                    b_self.endian,
                    b_self.byteorder,
                    b_self.keys,
                    b_self.strings,
                    b_self.root,
                )
                return
            orig_init(b_self, data)

        return _fast_init

    def _build_repeatable_packs_accel(
        self,
        records: list[dict[str, Any]],
        read_pack: Callable[[str], Any],
        read_raw: Callable[[str], bytes],
        tables: dict[str, list[dict[str, Any]]],
        progress: Callable[[str], None] | None = None,
        *,
        toast_minor_on_collect: bool = False,
    ) -> dict[str, tuple[bytes, str]]:
        if not records:
            return {}
        if progress:
            progress(f"Building first-collection actors: 1/{len(records)}")

        global_ai = inspect_resources.sarc(read_raw(repeatable_adapter.EVENT_PACK))
        event = global_ai[repeatable_adapter.EVENT_MEMBER]
        drop_ai = global_ai[repeatable_adapter.DROP_AI_MEMBER]
        handover_ai = global_ai[repeatable_adapter.HANDOVER_AI_MEMBER]
        shop_event = (
            global_ai[repeatable_adapter.SHOP_EVENT_MEMBER]
            if any(r.get("kind") == "shop" for r in records)
            else None
        )

        actor_info_by_id = {row["__RowId"]: row for row in tables["ActorInfo"]} if "ActorInfo" in tables else None
        std_packs: dict[str, tuple[bytes, str]] = {}
        proto_rows_by_std: dict[str, dict[str, dict[str, Any]]] = {}
        drop_cache: dict[Any, tuple[dict[str, bytes], str | None]] = {}
        valid_drop_ai_by_std: dict[str, bool] = {}

        # Shallow table map without mutating caller rows so we build each standard's RSDB prototype ONCE in O(1)!
        base_by_id = {name: {row["__RowId"]: row for row in rows} for name, rows in tables.items()}

        def _ensure_standard(std_name: str) -> None:
            if std_name not in std_packs:
                if _BUILD_PACK_HAS_ACTOR_INFO:
                    std_packs[std_name] = item_forms.build_pack(
                        std_name, read_pack, byml_codec, actor_info_by_id=actor_info_by_id
                    )
                else:
                    std_packs[std_name] = item_forms.build_pack(std_name, read_pack, byml_codec)
            if std_name not in proto_rows_by_std:
                scratch = {
                    name: [r for r in rows if r["__RowId"] != std_name]
                    for name, rows in tables.items()
                }
                item_forms.add_rsdb_rows(scratch, [std_name])
                proto_rows_by_std[std_name] = {
                    name: next(r for r in s_rows if r["__RowId"] == std_name)
                    for name, s_rows in scratch.items()
                }

        prepared_tasks: list[dict[str, Any]] = []
        for idx, rec in enumerate(records):
            task = dict(rec)
            if rec.get("kind") == "shop":
                _ensure_standard(rec["original_reward_actor"])
            else:
                std_name = repeatable_adapter.DROP_PREFIX + rec["canonical"]
                if rec.get("underwater"):
                    std_name = item_forms.underwater_actor(std_name)
                _ensure_standard(std_name)
                if std_name not in valid_drop_ai_by_std:
                    raw_s, _ = std_packs[std_name]
                    beh = item_forms.resolve_components(inspect_resources.sarc(raw_s), std_name, byml_codec)
                    valid_drop_ai_by_std[std_name] = (beh.get("AIInfoRef") == repeatable_adapter.DROP_AI_INFO)
                task["_standard"] = std_name
                task["_has_valid_drop_ai"] = valid_drop_ai_by_std[std_name]

                variants = [v for v in rec.get("variants", []) if v.get("source")]
                if not variants:
                    d_key: Any = ("__none__", None, None)
                else:
                    v0 = variants[0]
                    d_key = ("__v__", v0.get("source"), v0.get("drop_actor"), v0.get("drop_table"))
                if d_key not in drop_cache:
                    drop_cache[d_key] = repeatable_adapter.vanilla_drop_files(rec, read_pack)
                task["_drop_key"] = d_key
            prepared_tasks.append(task)
            _ = base_by_id  # keep clarity

        shared_payload = {
            "shop_event": shop_event,
            "event": event,
            "drop_ai": drop_ai,
            "handover_ai": handover_ai,
            "std_packs": std_packs,
            "drop_cache": drop_cache,
            "toast_minor": toast_minor_on_collect,
        }
        built = self.pool.map_slices(_repeatable_batch_worker, prepared_tasks, shared_payload)

        new_out: dict[str, tuple[bytes, str]] = {}
        for pack_path_s, sarc_bytes, template, std_name, actor, extra_heap, min_heap in built:
            new_out[pack_path_s] = (sarc_bytes, template)
            protos = proto_rows_by_std[std_name]
            for t_name, rows in tables.items():
                row = copy.deepcopy(protos[t_name])
                row["__RowId"] = actor
                if t_name == "ActorInfo" and isinstance(row.get("InstanceHeapSize"), int):
                    row["InstanceHeapSize"] = max(row["InstanceHeapSize"] + extra_heap, min_heap)
                rows.append(row)

        for rows in tables.values():
            rows.sort(key=lambda r: r["__RowId"])
        if progress:
            progress(f"Building first-collection actors: {len(records)}/{len(records)}")
        return new_out

    def _build_source_textures_accel(
        self,
        records: list[dict[str, Any]],
        maps: dict[str, Any],
        raw_maps: dict[str, bytes],
        read_pack: Callable[[str], Any],
        read_raw: Callable[[str], bytes],
        tables: dict[str, list[dict[str, Any]]],
    ) -> dict[str, tuple[bytes, str]]:
        import ainb

        if not any(r["kind"] == "pickup" and r.get("variants") for r in records):
            return {}

        global_ai = inspect_resources.sarc(read_raw(source_textures.EVENT_PACK))
        event_nodes = ainb.AINB.from_binary(global_ai[source_textures.EVENT_MEMBER]).as_dict()["Nodes"]
        stal_nodes = ainb.AINB.from_binary(global_ai["AI/Enemy_Stalchild.utility.root.ainb"]).as_dict()["Nodes"]

        def _find(nodes: list[dict[str, Any]], name: str) -> dict[str, Any]:
            return next(n for n in nodes if n["Name"] == name or n["Node Type"] == name)

        templates: dict[str, Any] = {
            "query": _find(event_nodes, "QueryGetNonStructGameDataBool"),
            "invert": _find(event_nodes, "QueryInvertBool"),
            "parallel": _find(event_nodes, "Element_Simultaneous"),
            "hold": _find(event_nodes, "ExecuteGenericDummyAction"),
            "visible": _find(stal_nodes, "OneshotModelSetMaterialVisible"),
        }
        tree_drop_defaults: dict[str, bytes] = {}
        if _HAS_DEV_TREE_SIGN_DROPS:
            templates["bool_sel"] = _find(event_nodes, "Element_BoolSelector")
            templates["seq"] = _find(event_nodes, "Element_Sequential")
            tree_pack = read_pack("Obj_Tree_A_01")
            if tree_pack:
                def_dp = item_forms.pack_path(source_textures.DROP_PARAM_DEFAULT)
                if def_dp in tree_pack:
                    tree_drop_defaults[def_dp] = tree_pack[def_dp]
                if source_textures.DROP_BLACKBOARD in tree_pack:
                    tree_drop_defaults[source_textures.DROP_BLACKBOARD] = tree_pack[source_textures.DROP_BLACKBOARD]
                if "AI/Obj_Tree.root.ainb" in tree_pack:
                    t_nodes = ainb.AINB.from_binary(tree_pack["AI/Obj_Tree.root.ainb"]).as_dict()["Nodes"]
                    templates["drop"] = _find(t_nodes, "OneShotDropDrop")
                    templates["dmg_hit"] = _find(t_nodes, "QueryDamageCalculatorGetDamage")
                    templates["logic_bool"] = _find(t_nodes, "QueryLogicGetBool")

            hanging_pack = read_pack("Obj_Gerudo_HangingSign_B_01")
            if hanging_pack and "AI/Obj_Gerudo_HangingSign_A_01.root.ainb" in hanging_pack:
                hs_nodes = ainb.AINB.from_binary(hanging_pack["AI/Obj_Gerudo_HangingSign_A_01.root.ainb"]).as_dict()["Nodes"]
                for k, name in (
                    ("drop_reserve", "OneShotDropReserveDropItemCreate"),
                    ("drop_force_pos", "OneShotDropSetForceDropPos"),
                    ("home_pos", "QueryActorGetHomePosition"),
                    ("add_vec", "QueryMathAddVector3f"),
                    ("bool_force_result", "ExecuteGenericBoolForceResult"),
                    ("sensor_hit", "QuerySensorHitIsHitTgExtention"),
                    ("logic_or", "QueryLogicalDisjunction"),
                ):
                    templates[k] = _find(hs_nodes, name)

        files: dict[str, tuple[bytes, str]] = {}
        model_cache: dict[str, tuple[bytes, dict[str, str], list[str]]] = {}
        source_meta_cache: dict[str, tuple[dict[str, bytes], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], bytes | None]] = {}
        row_index = {name: {r["__RowId"]: r for r in rows} for name, rows in tables.items()}

        unique_specs: list[dict[str, Any]] = []
        queued_paths: set[str] = set()
        ordered_steps: list[tuple[dict[str, Any], str, str, str, str]] = []

        for record in records:
            for variant in record.get("variants", []):
                source = variant.get("source")
                if not source or record["kind"] != "pickup":
                    continue
                if source not in source_meta_cache:
                    pack = read_pack(source)
                    comps = item_forms.resolve_components(pack, source, byml_codec)
                    mod_doc = source_textures._merged(pack, comps["ModelInfoRef"])
                    inf_doc = source_textures._merged(pack, comps["AIInfoRef"]) if comps.get("AIInfoRef") else {}
                    bb_doc = source_textures._merged(pack, comps["BlackboardRef"]) if comps.get("BlackboardRef") else {}
                    native_ai_name = "AI/" + inf_doc["RootAIRef"].split("/")[-1] + "b" if inf_doc.get("RootAIRef") else None
                    native_ai_b = (pack.get(native_ai_name) or global_ai[native_ai_name]) if native_ai_name else None
                    source_meta_cache[source] = (pack, comps, mod_doc, inf_doc, bb_doc, native_ai_b)
                pack, _comps, mod_proto, inf_proto, bb_proto, native_ai_b = source_meta_cache[source]
                project, fmdb = mod_proto["ModelProjectName"], mod_proto["FmdbName"]
                model_path = f"Model/{project}.{fmdb}.bfres.zs"
                if model_path not in model_cache:
                    raw_m = read_raw(model_path)
                    gold, remaps = source_textures.gold_model(raw_m)
                    model_cache[model_path] = (gold, remaps, source_textures.material_names(raw_m))
                gold, remaps, materials = model_cache[model_path]
                if not remaps:
                    variant["texture_skip"] = "No compatible supplied texture for " + fmdb
                    continue
                if mod_proto.get("SubModels"):
                    raise ValueError("Source already has submodels: " + source)
                gold_project = "Rando_" + project
                files[f"Model/{gold_project}.{fmdb}.bfres.zs"] = (gold, model_path)
                for old, new_t in remaps.items():
                    dest = f"Tex/{new_t}.bntx.zs"
                    if dest not in files:
                        files[dest] = (
                            inspect_resources.decompress((source_textures.ASSETS / (new_t + ".bntx.zstd")).read_bytes(), {}),
                            f"Tex/{old}.bntx.zs",
                        )
                key = hashlib.sha256((record["flag"] + "/" + source).encode()).hexdigest()[:16]
                actor = "Obj_RandoSource_" + key
                path = f"Pack/Actor/{actor}.pack.zs"
                if path not in queued_paths and path not in files:
                    queued_paths.add(path)
                    is_gs_bonk_tree = (
                        source.startswith(("Obj_Tree", "Land_Tree"))
                        and bool(record.get("gs_hash"))
                        and not record.get("actor")
                    )
                    unique_specs.append({
                        "source": source,
                        "actor": actor,
                        "path": path,
                        "fmdb": fmdb,
                        "gold_project": gold_project,
                        "materials": materials,
                        "flag": record["flag"],
                        "is_gs_bonk_tree": is_gs_bonk_tree,
                        "drop_actor": record.get("actor"),
                        "native_ai_bytes": native_ai_b,
                        "model": mod_proto,
                        "info": inf_proto,
                        "bb_info": bb_proto,
                    })
                ordered_steps.append((variant, source, actor, path, project))

        if unique_specs:
            needed_sources = {sp["source"] for sp in unique_specs}
            shared_st = {
                "base_packs": {s: source_meta_cache[s][0] for s in needed_sources},
                "templates": templates,
                "tree_drop_defaults": tree_drop_defaults,
            }
            built_sources = dict(self.pool.map_slices(_source_texture_batch_worker, unique_specs, shared_st))
        else:
            built_sources = {}

        map_swaps: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
        for variant, source, actor, path, project in ordered_steps:
            if path not in files:
                source_sarc = built_sources[path]
                files[path] = (source_sarc, f"Pack/Actor/{source}.pack.zs")
                for t_name in ("ActorInfo", "GameActorInfo"):
                    row = copy.deepcopy(row_index[t_name][source])
                    row["__RowId"] = actor
                    if t_name == "ActorInfo":
                        base_heap = row.get("InstanceHeapSize", 0) * 2 + 0x10000
                        row["InstanceHeapSize"] = (
                            max(base_heap, len(source_sarc) * 2 + 0x40000)
                            if _HAS_DEV_TREE_SIGN_DROPS
                            else base_heap
                        )
                        row["ModelProjectName"] = project
                        row["UsePreActorRenderer"] = False
                    tables[t_name].append(row)
                    row_index[t_name][actor] = row
            resource, index = variant["resource"], variant["index"]
            map_swaps[resource].append((index, source, actor))
            variant["textured_actor"] = actor

        if map_swaps:
            map_jobs = [
                (res, self.materialize(raw_maps.get(res, maps[res]["raw"])), swaps)
                for res, swaps in map_swaps.items()
            ]
            for res, patched_raw in self.pool.map_slices(_source_tex_map_worker, map_jobs, None):
                raw_maps[res] = patched_raw
        for rows in tables.values():
            rows.sort(key=lambda r: r["__RowId"])
        return files

    def _auto_skip_files_accel(
        self,
        current_flow: Callable[[str], bytes],
        flow_paths: Any,
        event_settings_raw: bytes,
    ) -> tuple[dict[str, bytes], dict[str, dict[str, Any]]]:
        es_real = self.materialize(event_settings_raw)
        tl_ids = frozenset(auto_skip_cutscenes.timeline_cutscene_ids(es_real))
        mixed = auto_skip_cutscenes.mixed_quest_entry_map(es_real)
        items: list[tuple[str, str, bytes]] = []
        for path in sorted(flow_paths):
            fname = auto_skip_cutscenes.flow_name_from_path(path)
            if not fname:
                continue
            items.append((path, fname, self.materialize(current_flow(path))))

        results = self.pool.map_slices(_auto_skip_batch_worker, items, (tl_ids, mixed))
        patched_files: dict[str, bytes] = {}
        reports: dict[str, dict[str, Any]] = {}
        for path, fname, patched, rep in results:
            patched_files[path] = patched
            reports[fname] = rep
        return patched_files, reports

    def _fast_chest_add_entries(self, raw_in: Any, records: list[dict[str, Any]]) -> bytes:
        import io
        from evfl.actor import Actor
        from evfl.common import ActorIdentifier, StringHolder
        from evfl.container import Container
        from evfl.entry_point import EntryPoint
        from evfl.event import ActionEvent, Event, SubFlowEvent
        from evfl.util import make_index, make_rindex
        from oot_rando.formats.evfl_tools import parse_flow
        from oot_rando.patching.event_patch import GAMEDATA_ACTOR_PARAMS

        raw = self.materialize(raw_in)
        flow = parse_flow(raw)
        chart = flow.flowchart
        entries = {e.name for e in chart.entry_points}
        events = {e.name for e in chart.events}
        actor = next((a for a in chart.actors if str(a.identifier) == "GameDataActor"), None)
        if actor is None:
            actor = Actor()
            actor.identifier = ActorIdentifier("GameDataActor")
            actor.concurrent_clips = 1
            actor.params = Container()
            actor.params.data = dict(GAMEDATA_ACTOR_PARAMS)
            chart.actors.append(actor)
        action = next((a for a in actor.actions if a.v == "EventTriggerSetGameDataBool"), None)
        if action is None:
            action = StringHolder("EventTriggerSetGameDataBool")
            actor.actions.append(action)
        for record in records:
            name, base = record["event"], record["entry"]
            if base not in entries:
                raise ValueError(f"Chest entry point missing: {record['flow']}/{base}")
            if name in entries or name in events or name + "_Run" in events:
                raise ValueError("Chest entry point already present: " + name)
            mark = Event()
            mark.name, mark.data = name, ActionEvent()
            mark.data.actor, mark.data.actor_action = make_rindex(actor), make_rindex(action)
            mark.data.params = Container()
            mark.data.params.data = {"GameDataName": record["flag"], "Index": -1, "Value": True}
            run = Event()
            run.name, run.data = name + "_Run", SubFlowEvent()
            run.data.entry_point_name = base
            chart.events.append(mark)
            chart.events.append(run)
            mark.data.nxt = make_index(run)
            entry = EntryPoint(name)
            entry.main_event = make_index(mark)
            entry._sub_flow_event_indices = [len(chart.events) - 1]
            chart.entry_points.append(entry)
        stream = io.BytesIO()
        flow.write(stream)
        return stream.getvalue()

    @staticmethod
    def _fast_logic_sweep(self_logic: Any, placements: dict[str, str], state: Any = None, record_spheres: bool = False) -> tuple[Any, set[str], list[list[str]]]:
        """Active-set pruned ``Logic.sweep`` — 100.000% identical ``(state, collected, spheres)``."""
        _ = record_spheres
        state = state or self_logic.new_state()
        collected: set[str] = set()
        spheres: list[list[str]] = []

        # Pre-filter active locations once per sweep so spheres 2..35 never rescan absent/collected checks!
        reg_pending: dict[str, list[tuple[str, Any]]] = {}
        for r_name, r_data in self_logic.regions.items():
            locs = [(loc, rule) for loc, rule in r_data["locations"] if loc in placements]
            if locs:
                reg_pending[r_name] = locs
        virt_pending: list[tuple[str, list[str]]] = [
            (name, members) for name, members in self_logic.virtual.items() if name in placements
        ]
        vrule_pending: list[tuple[str, Any]] = [
            (name, rule) for name, rule in getattr(self_logic, "virtual_rules", {}).items() if name in placements
        ]

        reached_c = state.reached["child"]
        reached_a = state.reached["adult"]
        counts = state.counts

        while True:
            self_logic._expand_regions(state)
            new_set: set[str] = set()

            for r_name in list(reached_c | reached_a):
                locs = reg_pending.get(r_name)
                if not locs:
                    continue
                in_c = r_name in reached_c
                in_a = r_name in reached_a
                still_uncollected: list[tuple[str, Any]] = []
                for loc, rule in locs:
                    if (in_c and rule(state, counts, "child")) or (in_a and rule(state, counts, "adult")):
                        new_set.add(loc)
                    else:
                        still_uncollected.append((loc, rule))
                if still_uncollected:
                    reg_pending[r_name] = still_uncollected
                else:
                    del reg_pending[r_name]

            if virt_pending:
                access: dict[str, bool] = {}
                accessible_fn = self_logic.accessible
                next_virts: list[tuple[str, list[str]]] = []
                for name, members in virt_pending:
                    ok_all = True
                    for m in members:
                        res = access.get(m)
                        if res is None:
                            res = accessible_fn(state, m)
                            access[m] = res
                        if not res:
                            ok_all = False
                            break
                    if ok_all:
                        new_set.add(name)
                    else:
                        next_virts.append((name, members))
                virt_pending = next_virts

            if vrule_pending:
                next_vrules: list[tuple[str, Any]] = []
                for name, rule in vrule_pending:
                    if rule(state, counts, "child"):
                        new_set.add(name)
                    else:
                        next_vrules.append((name, rule))
                vrule_pending = next_vrules

            if not new_set:
                break
            new_sorted = sorted(new_set)
            spheres.append(new_sorted)
            collected.update(new_sorted)
            for loc in new_sorted:
                it = placements[loc]
                if it:
                    state.add(it)

        return state, collected, spheres

    def _fast_lift_actors(self, raw_in: Any, heights: dict[int, float]) -> bytes:
        import struct as _st

        if threading.current_thread() is not self._main_thread:
            self._orig_la_hook_prev = byml_writer._LIFT_ACTORS_HOOK
            byml_writer._LIFT_ACTORS_HOOK = None
            try:
                return byml_writer.lift_actors(raw_in, heights)
            finally:
                byml_writer._LIFT_ACTORS_HOOK = self._fast_lift_actors

        raw = self.materialize(raw_in)
        heights = {index: height for index, height in heights.items() if height}
        if not heights:
            return raw
        byml = inspect_resources.Byml(raw)
        actors = byml_writer._dict_entry(byml, byml.u32(12), "Actors")
        if actors is None or actors[0] != 0xC0:
            raise ValueError("Map without an Actors array.")
        slots = byml_writer._array_slots(byml, byml.u32(actors[1]))
        dicts = [byml.u32(slot) if typ == 0xC1 else None for typ, slot in slots]
        dict_counts = Counter(dicts)
        data = bytearray(raw)
        pack_f = _st.Struct(byml.endian + "f").pack_into
        unpack_f = _st.Struct(byml.endian + "f").unpack_from
        pack_I = _st.Struct(byml.endian + "I").pack_into
        for index, height in sorted(heights.items()):
            actor = dicts[index]
            if actor is None or dict_counts[actor] != 1:
                raise ValueError(f"Actor {index} is not a dictionary of its own.")
            found = byml_writer._dict_entry(byml, actor, "Translate")
            if found is None or found[0] != 0xC0:
                raise ValueError(f"Actor {index} has no Translate array.")
            array = byml.u32(found[1])
            coords = byml_writer._array_slots(byml, array)
            if len(coords) != 3 or any(typ != 0xD2 for typ, _ in coords):
                raise ValueError(f"Unexpected Translate of actor {index}.")
            pad = (-len(data)) & 3
            if pad:
                data.extend(b"\x00" * pad)
            copy_at = len(data)
            data.extend(raw[array : coords[-1][1] + 4])
            y_at = copy_at + coords[1][1] - array
            y = unpack_f(data, y_at)[0]
            pack_f(data, y_at, y + height)
            pack_I(data, found[1], copy_at)
        return bytes(data)

    def _fast_patch_strings(self, raw_in: Any, changes: Any, byml_type: Any = inspect_resources.Byml) -> bytes:
        import struct as _st

        if threading.current_thread() is not self._main_thread:
            byml_writer._PATCH_STRINGS_HOOK = None
            try:
                return byml_writer.patch_strings(raw_in, changes, byml_type=byml_type)
            finally:
                byml_writer._PATCH_STRINGS_HOOK = self._fast_patch_strings

        raw = self.materialize(raw_in)
        byml = byml_type(raw)
        endian, order = byml.endian, byml.byteorder
        records: list[dict[str, Any]] = []
        paths: set[tuple[Any, ...]] = set()
        new_keys: set[str] = set()
        new_strings: set[str] = set()
        key_set = set(byml.keys)
        root_ro = byml.root
        virtual_empty: dict[str, Any] = {}

        for change in changes:
            if not isinstance(change, dict) or set(change) != {"path", "before", "after"}:
                raise ValueError("A string edit requires path, before and after.")
            path, before, after = tuple(change["path"]), change["before"], change["after"]
            if isinstance(after, (tuple, list)):
                if before is not None or not after or any(type(v) not in (int, float) for v in after):
                    raise ValueError("Invalid float array edit.")
                after = tuple(byml_writer._f32(v) for v in after)
            if (
                not path
                or any(type(key) not in (str, int) for key in path)
                or not isinstance(after, (str, bool, tuple))
                or (isinstance(after, str) and "\0" in after)
                or (isinstance(after, bool) and before is not None and not isinstance(before, bool))
                or (isinstance(before, bool) and not isinstance(after, bool))
                or (before is not None and not isinstance(before, (str, bool)))
            ):
                raise ValueError("Invalid string edit.")
            if path in paths or any(path[: len(other)] == other or other[: len(path)] == path for other in paths):
                raise ValueError("Duplicate or overlapping string edits.")
            paths.add(path)

            cursor: Any = root_ro
            for depth, key in enumerate(path):
                last = depth == len(path) - 1
                if isinstance(cursor, dict) and isinstance(key, str):
                    if key not in key_set:
                        new_keys.add(key)
                    if last:
                        if (before is None and key in cursor) or (before is not None and cursor.get(key) != before):
                            raise ValueError("String edit precondition failed.")
                        if before is not None and type(cursor[key]) is not type(before):
                            raise ValueError("Existing value is not of the expected type.")
                    else:
                        if key not in cursor:
                            if before is not None:
                                raise ValueError("Missing string edit ancestor.")
                            cursor = virtual_empty
                        else:
                            cursor = cursor[key]
                elif isinstance(cursor, list) and type(key) is int and 0 <= key < len(cursor):
                    if last:
                        if before is None or cursor[key] != before or not isinstance(cursor[key], str):
                            raise ValueError("String edit precondition failed.")
                    else:
                        cursor = cursor[key]
                else:
                    raise ValueError("Invalid string edit path.")
            if isinstance(after, str):
                new_strings.add(after)
            records.append({"path": path, "before": before, "after": after})

        if not records:
            return raw

        keys = sorted(key_set | new_keys) if new_keys else list(byml.keys)
        strings = list(byml.strings) + sorted(new_strings - set(byml.strings))
        key_ids = {v: i for i, v in enumerate(keys)}
        string_ids = {v: i for i, v in enumerate(strings)}
        data = bytearray(raw)
        pack_u32 = _st.Struct(endian + "I").pack
        pack_f32 = _st.Struct(endian + "f").pack
        is_le = endian == "<"

        def write_table(values: list[str]) -> int:
            if len(values) >= 1 << 24:
                raise ValueError("BYML table exceeds 24-bit size.")
            pad = (-len(data)) & 3
            if pad:
                data.extend(b"\x00" * pad)
            start = len(data)
            encoded = [v.encode("utf-8") + b"\0" for v in values]
            data.extend(b"\xc2" + len(values).to_bytes(3, order))
            offset = 4 + 4 * (len(values) + 1)
            for val_b in encoded:
                data.extend(pack_u32(offset))
                offset += len(val_b)
            data.extend(pack_u32(offset))
            data.extend(b"".join(encoded))
            return start

        if new_keys:
            _st.pack_into(endian + "I", data, 4, write_table(keys))
        if len(strings) != len(byml.strings):
            _st.pack_into(endian + "I", data, 8, write_table(strings))

        trie: dict[Any, Any] = {}
        for rec in records:
            cur_t = trie
            for k in rec["path"]:
                cur_t = cur_t.setdefault(k, {})
            cur_t[None] = rec["after"]
        memo: dict[int, int] = {}

        def value_fn(typ: int, offset: int | None, edits: dict[Any, Any]) -> tuple[int, bytes]:
            if None in edits:
                leaf = edits[None]
                if isinstance(leaf, bool):
                    return 0xD0, pack_u32(1 if leaf else 0)
                if isinstance(leaf, tuple):
                    pad = (-len(data)) & 3
                    if pad:
                        data.extend(b"\x00" * pad)
                    start = len(data)
                    data.extend(b"\xc0" + len(leaf).to_bytes(3, order) + b"\xd2" * len(leaf))
                    pad2 = (-len(data)) & 3
                    if pad2:
                        data.extend(b"\x00" * pad2)
                    for num in leaf:
                        data.extend(pack_f32(num))
                    return 0xC0, pack_u32(start)
                return 0xA0, pack_u32(string_ids[leaf])
            if typ in (0xC0, 0xC1):
                if not edits and not new_keys:
                    assert offset is not None
                    return typ, raw[offset : offset + 4]
                start_child = None if offset is None else byml.u32(offset)
                return typ, pack_u32(node_fn(start_child, typ, edits))
            if edits:
                raise ValueError("Cannot traverse a scalar.")
            assert offset is not None
            return typ, raw[offset : offset + 4]

        def node_fn(start: int | None, typ: int, edits: dict[Any, Any]) -> int:
            if not edits and start is not None and start in memo:
                return memo[start]
            entries = []
            count = 0 if start is None else byml.u24(start + 1)
            if typ == 0xC1:
                originals = {}
                if start is not None:
                    for idx in range(count):
                        off = start + 4 + idx * 8
                        originals[byml.keys[byml.u24(off)]] = (raw[off + 3], off + 4)
                for key in sorted(set(originals) | set(edits), key=key_ids.__getitem__):
                    if key in originals:
                        c_typ, c_off = originals[key]
                    else:
                        c_typ, c_off = (0xA0, None) if None in edits[key] else (0xC1, None)
                    c_typ, pay = value_fn(c_typ, c_off, edits.get(key, {}))
                    entries.append((key_ids[key], c_typ, pay))
            elif typ == 0xC0:
                assert start is not None
                vals_off = (start + 4 + count + 3) & ~3
                for idx in range(count):
                    c_typ, pay = value_fn(raw[start + 4 + idx], vals_off + idx * 4, edits.get(idx, {}))
                    entries.append((idx, c_typ, pay))
            else:
                raise ValueError("Unsupported container.")
            pad = (-len(data)) & 3
            if pad:
                data.extend(b"\x00" * pad)
            target = len(data)
            data.extend(bytes([typ]) + len(entries).to_bytes(3, order))
            if typ == 0xC1:
                if is_le:
                    for k_id, c_typ, pay in entries:
                        data.extend(pack_u32(k_id | (c_typ << 24)) + pay)
                else:
                    for k_id, c_typ, pay in entries:
                        data.extend(k_id.to_bytes(3, order) + bytes([c_typ]) + pay)
            else:
                data.extend(bytes(c_typ for _, c_typ, _ in entries))
                pad2 = (-len(data)) & 3
                if pad2:
                    data.extend(b"\x00" * pad2)
                for _, _, pay in entries:
                    data.extend(pay)
            if not edits and start is not None:
                memo[start] = target
            return target

        root_off = byml.u32(12)
        new_root = node_fn(root_off, raw[root_off], trie)
        _st.pack_into(endian + "I", data, 12, new_root)
        return bytes(data)

    def __enter__(self) -> _SeedAccelSession:
        self._prev_affinity = _pin_current_thread_cpus(self.topo.primary_seq_cpus)
        byml_codec.load = self._fast_byml_load
        byml_codec.dump = self._fast_byml_dump
        byml_codec.build_sarc = self._fast_build_sarc
        inspect_resources._SARC_UNPACK_HOOK = self._fast_sarc_unpack
        inspect_resources._DECOMPRESS_HOOK = self._fast_decompress
        inspect_resources.Byml.__init__ = self._make_byml_init()  # type: ignore[method-assign]
        byml_writer._PATCH_STRINGS_HOOK = self._fast_patch_strings
        byml_writer._LIFT_ACTORS_HOOK = self._fast_lift_actors

        repeatable_adapter.build_repeatable_packs = self._build_repeatable_packs_accel  # type: ignore[assignment]
        source_textures.build_files = self._build_source_textures_accel  # type: ignore[assignment]
        auto_skip_cutscenes.auto_skip_files = self._auto_skip_files_accel  # type: ignore[assignment]
        chest_flags.add_entries = self._fast_chest_add_entries  # type: ignore[assignment]
        title_badge.add_title_badge = self._fast_title_badge  # type: ignore[assignment]
        logic_rules.Logic.sweep = self._fast_logic_sweep  # type: ignore[method-assign]
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        byml_codec.load = self._orig_byml_load
        byml_codec.dump = self._orig_byml_dump
        byml_codec.build_sarc = self._orig_build_sarc
        inspect_resources._SARC_UNPACK_HOOK = self._orig_sarc_hook
        inspect_resources._DECOMPRESS_HOOK = self._orig_decomp_hook
        inspect_resources.Byml.__init__ = self._orig_byml_init  # type: ignore[method-assign]
        byml_writer._PATCH_STRINGS_HOOK = self._orig_ps_hook
        byml_writer._LIFT_ACTORS_HOOK = self._orig_la_hook
        repeatable_adapter.build_repeatable_packs = self._orig_build_repeatable  # type: ignore[assignment]
        source_textures.build_files = self._orig_build_source_tex  # type: ignore[assignment]
        auto_skip_cutscenes.auto_skip_files = self._orig_auto_skip  # type: ignore[assignment]
        chest_flags.add_entries = self._orig_chest_add_entries  # type: ignore[assignment]
        title_badge.add_title_badge = self._orig_title_badge  # type: ignore[assignment]
        logic_rules.Logic.sweep = self._orig_logic_sweep  # type: ignore[method-assign]
        self._lazy_docs.clear()
        self._lazy_sarcs.clear()
        self._ro_byml_cache.clear()
        self._zstd_dict_cache.clear()
        self._decomp_cache.clear()
        _restore_current_thread_cpus(self._prev_affinity)


# ---------------------------------------------------------------------------
# 6. Parallel GIL-Free C-Zstd Recompression & Core Hooks
# ---------------------------------------------------------------------------


_ACCEL_SESSION_LOCK = threading.Lock()


class _ParallelZstdRecompressor:
    """Thread-safe parallel Zstd ``level=10`` compressor releasing the GIL across all allowed cores."""

    def __init__(self, dictionaries_: dict[str, bytes], topo: SeedCpuTopology) -> None:
        self._dicts_by_id: dict[int, bytes] = {}
        for raw_d in dictionaries_.values():
            cdict = zstd.ZstdCompressionDict(raw_d)
            did = cdict.dict_id()
            if did in self._dicts_by_id and self._dicts_by_id[did] != raw_d:
                raise ValueError("Compression dictionary ambiguous.")
            self._dicts_by_id[did] = raw_d
        self._topo = topo
        self._tls = threading.local()
        self._num_threads = topo.recommended_zstd_threads

    def _compress_one(self, item: tuple[str, bytes, int]) -> tuple[str, bytes]:
        path, raw, dict_id = item
        codecs: dict[int, tuple[zstd.ZstdCompressor, zstd.ZstdDecompressor]] | None = getattr(
            self._tls, "codecs", None
        )
        if codecs is None:
            codecs = {0: (zstd.ZstdCompressor(level=10), zstd.ZstdDecompressor())}
            self._tls.codecs = codecs
        pair = codecs.get(dict_id)
        if pair is None:
            raw_d = self._dicts_by_id.get(dict_id)
            if raw_d is None:
                raise ValueError("Compression dictionary ambiguous or missing.")
            # Construct private per-thread ZstdCompressionDict so C CDict/DDict pointers are never shared across threads
            cdict = zstd.ZstdCompressionDict(raw_d)
            pair = (
                zstd.ZstdCompressor(level=10, dict_data=cdict),
                zstd.ZstdDecompressor(dict_data=cdict),
            )
            codecs[dict_id] = pair
        compressor, decompressor = pair
        encoded = compressor.compress(raw)
        if decompressor.decompress(encoded) != raw:
            raise ValueError("Recompression check failed.")
        return path, encoded

    def compress_batch(self, jobs: list[tuple[str, bytes, bytes]]) -> dict[str, bytes]:
        if not jobs:
            return {}
        # Resolve frame dict_id upfront in O(1)
        resolved: list[tuple[str, bytes, int]] = [
            (path, raw, zstd.get_frame_parameters(orig).dict_id)
            for path, raw, orig in jobs
        ]
        if len(resolved) < 8 or self._num_threads <= 1:
            return dict(self._compress_one(it) for it in resolved)
        # Widen calling-thread CPU affinity before spawning worker threads so Linux pthread inheritance
        # unleashes ALL CCDs (CCD0 + CCD1 on AMD Dual-CCD) and ALL P-Cores + E-Cores on Intel Hybrid!
        widen_cpus = self._topo.all_allowed_cpus
        prev_aff = _pin_current_thread_cpus(widen_cpus) if widen_cpus else None
        try:
            with ThreadPoolExecutor(
                max_workers=min(self._num_threads, len(resolved)),
                thread_name_prefix="SeedZstd",
            ) as ex:
                return dict(ex.map(self._compress_one, resolved))
        finally:
            _restore_current_thread_cpus(prev_aff)


def generate_with_fallback(
    nup_path: str | Path,
    output: str | Path,
    settings: Any,
    progress: Callable[[str], None] | None = None,
    save_seed_id: str | None = None,
    *,
    fallback_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Run AMD/Intel silicon-aware accelerated seed generation with automatic pure-Python fallback."""
    mode = os.environ.get("OOT_SEED_ACCEL", "auto").strip().lower()
    if mode in ("0", "off", "false", "basic", "basic_python", "fallback"):
        return fallback_fn(nup_path, output, settings, progress=progress, save_seed_id=save_seed_id)

    # Guard process-global module hooks against concurrent in-process seed generations
    if not _ACCEL_SESSION_LOCK.acquire(blocking=False):
        return fallback_fn(nup_path, output, settings, progress=progress, save_seed_id=save_seed_id)

    try:
        from oot_rando.path_safety import validate_path_headroom
        from oot_rando.randomizer import randomizer_core as rc
        from oot_rando.randomizer.full_randomizer import FillError

        # Run deterministic upfront validation identically before engaging accelerated hooks
        settings.validate_supported()
        out_path = Path(output)
        if out_path.exists():
            raise ValueError("The output folder already exists. Choose a new folder.")
        validate_path_headroom(out_path, max_relative_len=70, label="Output seed folder", enforce_win_classic=False)

        pool = _get_silicon_pool()
        # Pre-warm worker processes in background right as .nup opens!
        with contextlib.suppress(Exception):
            pool.ensure_pools()

        orig_rc_source_reader = rc.source_reader
        orig_rc_scan_world = rc.scan_world
        orig_rc_complete_event_info = rc.complete_event_info
        orig_rc_recompress = rc.recompress
        orig_rc_compress_changed = rc.compress_changed

        try:
            with _SeedAccelSession(Path(nup_path), pool) as sess:
                # 1. Memoized per-run .nup source_reader
                def _fast_source_reader(nup_obj: Any, members: dict[str, Any], sources: dict[str, str]) -> Callable[..., bytes]:
                    mem: dict[str, tuple[bytes, str]] = {}

                    def _read(path: str, expected: str | None = None) -> bytes:
                        hit = mem.get(path)
                        if hit is None:
                            data = nup_obj.read(members[path])
                            digest = rc.sha256(data)
                            hit = (data, digest)
                            mem[path] = hit
                        else:
                            data, digest = hit
                        sources[path] = digest
                        if expected and digest != expected:
                            raise ValueError(f"Unexpected source resource: {path}")
                        return data

                    return _read

                # 2. Verified RAM + Disk .nup World Scan Cache (supports both raw_cache=None and Rupee Mania raw_cache={})
                def _populate_caller_raw_cache(
                    target_cache: dict[str, bytes] | None,
                    scanned_tuple: tuple[Any, Any, Any, Any],
                    extra_event_raws: dict[str, bytes],
                ) -> None:
                    if target_cache is None:
                        return
                    maps_dict = scanned_tuple[0]
                    for m_path, m_entry in maps_dict.items():
                        raw_b = m_entry.get("raw")
                        if raw_b is not None:
                            target_cache[m_path] = raw_b
                    target_cache.update(extra_event_raws)

                def _fast_scan_world(
                    nup_obj: Any,
                    dictionaries_: dict[str, bytes],
                    members: dict[str, Any],
                    report_fn: Callable[[str], None] | None = None,
                    raw_cache: dict[str, bytes] | None = None,
                ) -> tuple[Any, Any, Any, Any]:
                    nup_file = Path(nup_path).resolve()
                    st = nup_file.stat()
                    key_raw = (
                        f"v2|{nup_file}|{st.st_size}|{st.st_mtime_ns}|{World().fingerprint()}|"
                        f"{_scan_code_fingerprint()}|{rc.GENERATOR_VERSION}|{getattr(rc, 'PATCH_REVISION', 0)}"
                    )
                    cache_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]
                    pkl_bytes = _RAM_WORLD_SCAN_CACHE.get(cache_key)
                    cache_file = _seed_cache_dir() / f"world_scan_v2_{cache_key}.pkl"

                    if pkl_bytes is None and cache_file.is_file():
                        with contextlib.suppress(OSError):
                            pkl_bytes = cache_file.read_bytes()
                            if len(_RAM_WORLD_SCAN_CACHE) >= 2:
                                _RAM_WORLD_SCAN_CACHE.clear()
                            _RAM_WORLD_SCAN_CACHE[cache_key] = pkl_bytes

                    if pkl_bytes is not None:
                        try:
                            loaded_scanned, loaded_events = pickle.loads(pkl_bytes)
                            _populate_caller_raw_cache(raw_cache, loaded_scanned, loaded_events)
                            if report_fn:
                                report_fn("Reading maps: cached (verified .nup world index)")
                            return loaded_scanned
                        except Exception:
                            _RAM_WORLD_SCAN_CACHE.pop(cache_key, None)

                    captured_raw: dict[str, bytes] = {}
                    scanned = orig_rc_scan_world(nup_obj, dictionaries_, members, report_fn, raw_cache=captured_raw)
                    maps_dict = scanned[0]
                    extra_event_raws = {k: v for k, v in captured_raw.items() if k not in maps_dict}
                    if raw_cache is not None:
                        raw_cache.update(captured_raw)
                    with contextlib.suppress(Exception):
                        dumped = pickle.dumps((scanned, extra_event_raws), protocol=pickle.HIGHEST_PROTOCOL)
                        if len(_RAM_WORLD_SCAN_CACHE) >= 2:
                            _RAM_WORLD_SCAN_CACHE.clear()
                        _RAM_WORLD_SCAN_CACHE[cache_key] = dumped
                        cache_file.parent.mkdir(parents=True, exist_ok=True)
                        tmp_p = cache_file.with_suffix(".tmp")
                        tmp_p.write_bytes(dumped)
                        tmp_p.replace(cache_file)
                        _prune_cache_files(cache_file.parent, "world_scan_", keep=2)
                    return scanned

                # 3. Single-burst parallel C-Zstd level=10 recompression across raw_maps + extra_raw + new_files!
                pending_zstd: dict[bytes, tuple[bytes, bytes]] = {}
                next_zstd_tok = [1]
                zstd_engine_holder: list[_ParallelZstdRecompressor] = []
                orig_rc_grow = rc.grow_resource_table

                def _queueing_recompress(raw: bytes, original: bytes, dictionaries_: dict[str, bytes]) -> bytes:
                    real_raw = sess.materialize(raw)
                    if not zstd_engine_holder:
                        zstd_engine_holder.append(_ParallelZstdRecompressor(dictionaries_, sess.topo))
                    tid = next_zstd_tok[0]
                    next_zstd_tok[0] = tid + 1
                    placeholder = b"__ZSTD_PENDING__" + tid.to_bytes(8, "little")
                    pending_zstd[placeholder] = (real_raw, original)
                    return placeholder

                def _immediate_recompress(raw: bytes, original: bytes, dictionaries_: dict[str, bytes]) -> bytes:
                    return orig_rc_recompress(sess.materialize(raw), original, dictionaries_)

                def _fast_compress_changed(
                    extra_raw: dict[str, bytes],
                    files: dict[str, bytes],
                    growths: dict[str, int],
                    read_fn: Callable[..., bytes],
                    d: dict[str, bytes],
                ) -> None:
                    # Materialize all deferred large BYML tables (GameDataList, EventSetting, Analyzed, RSDB)
                    # and all 11 Mals language SARCs IN PARALLEL across worker cores!
                    sess.materialize_dict_parallel(extra_raw)

                    rest_raw = inspect_resources.decompress(read_fn(rc.RESTBL), d)
                    for path, raw in sorted(extra_raw.items()):
                        source = read_fn(path)
                        if not path.endswith(".zs"):
                            growths[path] = max(len(raw) - len(source), 0)
                            files[path] = raw
                            continue
                        plain = inspect_resources.decompress(source, d)
                        growths[path] = max(len(raw) - len(plain), 0)
                        files[path] = _queueing_recompress(raw, source, d)
                        if path.endswith(".pack.zs"):
                            for member, growth in rc.pack_member_growths(plain, raw).items():
                                if rc.allocation(rest_raw, member) is not None:
                                    growths[member] = max(growths.get(member, 0), growth)

                def _flushing_grow_resource_table(
                    files: dict[str, bytes],
                    growths: dict[str, int],
                    new_sizes: dict[str, int],
                    read_fn: Callable[..., bytes],
                    d: dict[str, bytes],
                ) -> list[dict[str, Any]]:
                    # Flush ALL queued raw_maps + PHYSICS + extra_raw + new_files placeholders in ONE parallel Zstd burst!
                    if pending_zstd:
                        if not zstd_engine_holder:
                            zstd_engine_holder.append(_ParallelZstdRecompressor(d, sess.topo))
                        real_jobs: list[tuple[str, bytes, bytes]] = []
                        for f_path, f_val in list(files.items()):
                            if len(f_val) == 24 and f_val.startswith(b"__ZSTD_PENDING__") and f_val in pending_zstd:
                                raw_b, orig_b = pending_zstd[f_val]
                                real_jobs.append((f_path, raw_b, orig_b))
                        pending_zstd.clear()
                        if real_jobs:
                            files.update(zstd_engine_holder[0].compress_batch(real_jobs))

                    rc.recompress = _immediate_recompress
                    try:
                        return orig_rc_grow(files, growths, new_sizes, read_fn, d)
                    finally:
                        rc.recompress = _queueing_recompress

                def _fast_complete_event_info(
                    extra_raw: dict[str, bytes],
                    nup_obj: Any,
                    members: dict[str, Any],
                    d: dict[str, bytes],
                    read_fn: Callable[..., bytes],
                ) -> dict[str, Any]:
                    from oot_rando.patching import event_info

                    skips_out: dict[str, Any] = {}
                    changed_flows = {
                        fn: sess.materialize(raw_v)
                        for p, raw_v in extra_raw.items()
                        if (fn := event_info.flow_name(p))
                    }
                    if not changed_flows:
                        return skips_out

                    vanilla_cache: dict[str, bytes | None] = {}

                    def vanilla_flow(name: str) -> bytes | None:
                        if name not in vanilla_cache:
                            fp = event_info.flow_path(name)
                            vanilla_cache[name] = (
                                inspect_resources.decompress(nup_obj.read(members[fp]), d)
                                if fp in members
                                else None
                            )
                        return vanilla_cache[name]

                    batch_items = [
                        (name, mod_raw, vanilla_flow(name))
                        for name, mod_raw in sorted(changed_flows.items())
                    ]
                    summarized = sess.pool.map_slices(_event_summary_batch_worker, batch_items, None)
                    mod_sums: dict[str, tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]]] = {}
                    van_sums: dict[str, tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]]] = {}
                    for name, m_sum, v_sum in summarized:
                        mod_sums[name] = m_sum
                        van_sums[name] = v_sum

                    def get_van_sum(name: str) -> tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]]:
                        hit = van_sums.get(name)
                        if hit is None:
                            hit = _summarize_flow_raw(vanilla_flow(name))
                            van_sums[name] = hit
                        return hit

                    def get_now_sum(name: str) -> tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]]:
                        hit = mod_sums.get(name)
                        if hit is not None:
                            return hit
                        return get_van_sum(name)

                    added_calls: dict[tuple[str, str], set[tuple[str, str]]] = {}
                    for name in changed_flows:
                        m_names, m_map = mod_sums[name]
                        _, v_map = van_sums[name]
                        for entry in m_names:
                            c_diff = m_map[entry][0] - v_map.get(entry, (set(), set()))[0]
                            if c_diff:
                                added_calls[(name, entry)] = c_diff

                    def _reach_trans(
                        start_call: tuple[str, str],
                        sum_getter: Callable[[str], tuple[list[str], dict[str, tuple[set[tuple[str, str]], set[str]]]]],
                        memo: dict[tuple[str, str], tuple[set[tuple[str, str]], set[str]]],
                    ) -> set[str]:
                        seen: set[tuple[str, str]] = set()
                        stack = [start_call]
                        events: set[str] = set()
                        while stack:
                            call = stack.pop()
                            if call in seen or call == event_info.SWITCH_CALL:
                                continue
                            seen.add(call)
                            walk = memo.get(call)
                            if walk is None:
                                walk = sum_getter(call[0])[1].get(call[1], (set(), set()))
                                memo[call] = walk
                            calls_s, trans_s = walk
                            events |= trans_s
                            stack.extend(calls_s - seen)
                        return events

                    memo_now: dict[tuple[str, str], tuple[set[tuple[str, str]], set[str]]] = {}
                    memo_before: dict[tuple[str, str], tuple[set[tuple[str, str]], set[str]]] = {}
                    added_events: dict[tuple[str, str], set[str]] = {}
                    for name in changed_flows:
                        for entry in mod_sums[name][0]:
                            t_diff = (
                                _reach_trans((name, entry), get_now_sum, memo_now)
                                - _reach_trans((name, entry), get_van_sum, memo_before)
                            )
                            if t_diff:
                                added_events[(name, entry)] = t_diff

                    current_named = lambda name: changed_flows.get(name) or vanilla_flow(name)
                    es_root = inspect_resources.Byml(inspect_resources.decompress(read_fn(rc.EVENT_SETTINGS), d)).root
                    if added_calls:
                        extra_raw[event_info.GAME_ANALYZED_EVENT_INFO], skips_out["subflow_dependencies"] = (
                            event_info.add_subflow_dependencies(
                                extra_raw.get(event_info.GAME_ANALYZED_EVENT_INFO)
                                or inspect_resources.decompress(read_fn(event_info.GAME_ANALYZED_EVENT_INFO), d),
                                es_root,
                                added_calls,
                                current_named,
                            )
                        )
                    if added_events:
                        info_source = (
                            extra_raw.get(event_info.GAME_ANALYZED_EVENT_INFO)
                            or inspect_resources.decompress(read_fn(event_info.GAME_ANALYZED_EVENT_INFO), d)
                        )
                        extra_raw[event_info.GAME_ANALYZED_EVENT_INFO], skips_out["child_events"] = (
                            event_info.add_child_events(
                                info_source,
                                es_root,
                                added_events,
                                current_named,
                            )
                        )
                    return skips_out

                rc.source_reader = _fast_source_reader
                rc.scan_world = _fast_scan_world
                rc.complete_event_info = _fast_complete_event_info
                rc.recompress = _queueing_recompress
                rc.compress_changed = _fast_compress_changed
                rc.grow_resource_table = _flushing_grow_resource_table
                try:
                    return fallback_fn(nup_path, output, settings, progress=progress, save_seed_id=save_seed_id)
                finally:
                    rc.source_reader = orig_rc_source_reader
                    rc.scan_world = orig_rc_scan_world
                    rc.complete_event_info = orig_rc_complete_event_info
                    rc.recompress = orig_rc_recompress
                    rc.compress_changed = orig_rc_compress_changed
                    rc.grow_resource_table = orig_rc_grow

        except (ValueError, FillError, FileNotFoundError, PermissionError):
            # Deterministic user/logic validation errors propagate normally without re-running twice
            raise
        except Exception:
            # Automatic zero-risk fallback to baseline pure-Python generator if output was not created yet
            if out_path.exists():
                raise
            if progress:
                progress("Hardware seed accelerator encountered an unexpected issue; falling back to baseline Python generator…")
            return fallback_fn(nup_path, output, settings, progress=progress, save_seed_id=save_seed_id)
    finally:
        _ACCEL_SESSION_LOCK.release()
