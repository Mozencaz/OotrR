"""Regression tests for AMD Multi-CCD/X3D & Intel Hybrid P/E seed acceleration and pure-Python fallback."""
from __future__ import annotations

import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest import mock

import zstandard as zstd

import _src_path  # noqa: F401

from oot_rando.formats import byml_codec, byml_writer, inspect_resources
from oot_rando.logic import rando_options
from oot_rando.randomizer import randomizer_core, seed_accel


class SeedAccelUnitTests(unittest.TestCase):
    def test_topology_detection_invariants(self) -> None:
        topo = seed_accel.detect_seed_cpu_topology()
        self.assertIn(topo.vendor, ("amd", "intel", "other"))
        self.assertIn(
            topo.engine_kind,
            (
                "amd_x3d_multi_ccd",
                "amd_multi_ccd",
                "amd_single_ccd",
                "intel_hybrid",
                "intel_symmetric",
                "universal_multicore",
            ),
        )
        self.assertGreaterEqual(topo.logical_threads, 1)
        self.assertGreaterEqual(topo.physical_cores, 1)
        self.assertGreaterEqual(len(topo.primary_seq_cpus), 1)
        self.assertGreaterEqual(len(topo.ccd_worker_groups), 1)
        if topo.engine_kind in ("amd_x3d_multi_ccd", "amd_multi_ccd"):
            self.assertTrue(topo.use_coarse_ccd_batches)
            self.assertGreaterEqual(topo.ccd_count, 2)
        elif topo.vendor == "intel":
            self.assertFalse(topo.use_coarse_ccd_batches)
        self.assertGreaterEqual(len(topo.all_allowed_cpus), 1)
        self.assertTrue(set(topo.primary_seq_cpus).issubset(set(topo.all_allowed_cpus)))

    def test_win64_proc_cache_buffer_parsing_across_amd_and_intel_cpus(self) -> None:
        def make_core_rec(eff_cls: int, mask: int, group: int = 0) -> bytes:
            # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX (RelationProcessorCore = 0, Size = 48)
            buf = bytearray(48)
            struct.pack_into("<II", buf, 0, 0, 48)
            buf[8] = 1 if (mask & (mask - 1)) else 0
            buf[9] = eff_cls
            struct.pack_into("<H", buf, 30, 1)  # GroupCount = 1
            struct.pack_into("<QH", buf, 32, mask, group)
            return bytes(buf)

        def make_l3_rec(size_bytes: int, mask: int, group: int = 0, level: int = 3) -> bytes:
            # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX (RelationCache = 2, Size = 56)
            buf = bytearray(56)
            struct.pack_into("<II", buf, 0, 2, 56)
            buf[8] = level
            buf[9] = 16
            struct.pack_into("<H", buf, 10, 64)
            struct.pack_into("<I", buf, 12, size_bytes)  # CacheSize at +12
            struct.pack_into("<I", buf, 16, 0)           # CacheUnified == 0 at +16 (regression trap!)
            struct.pack_into("<H", buf, 38, 1)           # GroupCount = 1 at +38
            struct.pack_into("<QH", buf, 40, mask, group)  # GroupMask.Mask at +40, Group at +48
            return bytes(buf)

        # 1. AMD Ryzen 9 9950X3D (CCD0 = 96 MB V-Cache on 0..7 + 16..23; CCD1 = 32 MB on 8..15 + 24..31)
        core_9950 = b"".join(make_core_rec(0, (1 << c) | (1 << (c + 16))) for c in range(16))
        ccd0_mask = sum((1 << c) | (1 << (c + 16)) for c in range(8))
        ccd1_mask = sum((1 << c) | (1 << (c + 16)) for c in range(8, 16))
        cache_9950 = make_l3_rec(32 * 1024 * 1024, ccd1_mask) + make_l3_rec(96 * 1024 * 1024, ccd0_mask)
        c_recs, l3_recs = seed_accel._parse_win64_proc_cache_buffers(core_9950, cache_9950)
        t_9950 = seed_accel._build_windows_topology_from_records(
            "AMD Ryzen 9 9950X3D 16-Core Processor", 32, c_recs, l3_recs
        )
        self.assertEqual(t_9950.engine_kind, "amd_x3d_multi_ccd")
        self.assertEqual(t_9950.ccd_count, 2)
        self.assertTrue(t_9950.use_coarse_ccd_batches)
        self.assertEqual(t_9950.primary_seq_cpus, tuple(range(8)))
        self.assertEqual(set(t_9950.ccd_worker_groups[0]), set(range(8)) | set(range(16, 24)))
        self.assertEqual(set(t_9950.ccd_worker_groups[1]), set(range(8, 16)) | set(range(24, 32)))
        self.assertEqual(len(t_9950.all_allowed_cpus), 32)
        self.assertEqual(t_9950.recommended_zstd_threads, 32)

        # 2. Single-CCD AMD Ryzen 7 9800X3D (96 MB L3, 8 cores / 16 threads)
        core_9800 = b"".join(make_core_rec(0, (1 << c) | (1 << (c + 8))) for c in range(8))
        cache_9800 = make_l3_rec(96 * 1024 * 1024, (1 << 16) - 1)
        c_recs2, l3_recs2 = seed_accel._parse_win64_proc_cache_buffers(core_9800, cache_9800)
        t_9800 = seed_accel._build_windows_topology_from_records(
            "AMD Ryzen 7 9800X3D 8-Core Processor", 16, c_recs2, l3_recs2
        )
        self.assertEqual(t_9800.engine_kind, "amd_single_ccd")
        self.assertFalse(t_9800.use_coarse_ccd_batches)
        self.assertEqual(t_9800.primary_seq_cpus, tuple(range(8)))
        self.assertEqual(len(t_9800.all_allowed_cpus), 16)

        # 3. Intel Core i9-14900K Hybrid (8 P-cores eff=1 w/ HT on 0..15 + 16 E-cores eff=0 on 16..31)
        core_14900 = b"".join(make_core_rec(1, (1 << (2 * c)) | (1 << (2 * c + 1))) for c in range(8)) + b"".join(
            make_core_rec(0, 1 << c) for c in range(16, 32)
        )
        cache_14900 = make_l3_rec(36 * 1024 * 1024, (1 << 32) - 1)
        c_recs3, l3_recs3 = seed_accel._parse_win64_proc_cache_buffers(core_14900, cache_14900)
        t_14900 = seed_accel._build_windows_topology_from_records(
            "Intel(R) Core(TM) i9-14900K", 32, c_recs3, l3_recs3
        )
        self.assertEqual(t_14900.engine_kind, "intel_hybrid")
        self.assertFalse(t_14900.use_coarse_ccd_batches)
        self.assertEqual(t_14900.primary_seq_cpus, tuple(2 * c for c in range(8)))
        self.assertEqual(len(t_14900.all_allowed_cpus), 32)
        self.assertEqual(t_14900.recommended_proc_workers, 16)

    def test_parallel_zstd_recompressor_widens_affinity_and_restores(self) -> None:
        topo = seed_accel.detect_seed_cpu_topology()
        raw_samples = [f"zelda-seed-zstd-block-{i}-".encode() * 64 for i in range(16)]
        c0 = zstd.ZstdCompressor(level=3)
        jobs = [(f"file_{i}.byml.zs", raw, c0.compress(raw)) for i, raw in enumerate(raw_samples)]
        engine = seed_accel._ParallelZstdRecompressor({}, topo)

        if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity") and len(topo.all_allowed_cpus) >= 2:
            orig_aff = set(os.sched_getaffinity(0))
            single_cpu = {topo.all_allowed_cpus[0]}
            observed_worker_affs: list[int] = []
            orig_compress_one = engine._compress_one

            def probe_compress_one(item):
                observed_worker_affs.append(len(os.sched_getaffinity(0)))
                return orig_compress_one(item)

            try:
                os.sched_setaffinity(0, single_cpu)
                with mock.patch.object(engine, "_compress_one", side_effect=probe_compress_one):
                    out = engine.compress_batch(jobs)
                self.assertEqual(set(os.sched_getaffinity(0)), single_cpu)
                self.assertTrue(all(n == len(topo.all_allowed_cpus) for n in observed_worker_affs))
            finally:
                os.sched_setaffinity(0, orig_aff)
        else:
            out = engine.compress_batch(jobs)

        self.assertEqual(len(out), 16)
        d0 = zstd.ZstdDecompressor()
        for i, raw in enumerate(raw_samples):
            self.assertEqual(d0.decompress(out[f"file_{i}.byml.zs"]), raw)

    def test_non_main_thread_hook_safety_and_lazy_token_mutation_invalidation(self) -> None:
        pool = seed_accel._SiliconWorkerPool(seed_accel.detect_seed_cpu_topology())
        try:
            with seed_accel._SeedAccelSession(Path("."), pool) as sess:
                large_doc = {
                    "endian": "<",
                    "version": 7,
                    "root": {"Data": {"Bool": [{"Hash": 1, "Value": False}]}, "MetaData": {}},
                }
                tok = byml_codec.dump(large_doc)
                self.assertTrue(sess._is_lazy_token(tok))
                # Pre-materialize, then load & mutate in place -> materialize MUST reflect the mutation!
                first_bytes = sess.materialize(tok)
                loaded = byml_codec.load(tok)
                loaded["root"]["Data"]["Bool"][0]["Value"] = True
                second_bytes = sess.materialize(tok)
                self.assertNotEqual(first_bytes, second_bytes)
                self.assertTrue(sess._orig_byml_load(second_bytes)["root"]["Data"]["Bool"][0]["Value"])

                # Background thread calling byml_codec.dump must receive real BYML bytes, never a lazy token!
                bg_out: list[bytes] = []

                def bg_worker() -> None:
                    bg_out.append(byml_codec.dump(large_doc))

                t = threading.Thread(target=bg_worker)
                t.start()
                t.join()
                self.assertEqual(len(bg_out), 1)
                self.assertFalse(sess._is_lazy_token(bg_out[0]))
                self.assertEqual(bg_out[0][:2], b"YB")
        finally:
            pool.shutdown()

    def test_fast_byml_dump_byte_identical_across_all_types_and_endians(self) -> None:
        shared_leaf = {"Tag": "Shared", "Count": byml_codec.U32(7)}
        for endian in ("<", ">"):
            doc = {
                "endian": endian,
                "version": 7,
                "root": {
                    "Actors": [
                        {
                            "Flag": True,
                            "ZeroFlag": False,
                            "Signed": -42,
                            "Unsigned": byml_codec.U32(0xDEADBEEF),
                            "Hash": byml_codec.U64(0xCAFEBABE12345678),
                            "Signed64": byml_codec.I64(-9000000000),
                            "Float32": 1.5,
                            "Float64": byml_codec.F64(3.141592653589793),
                            "Empty": None,
                            "Blob": b"\x01\x02\x03\x04\x05",
                            "MutBlob": bytearray(b"\x09\x08"),
                            "RefA": shared_leaf,
                            "RefB": shared_leaf,
                        }
                    ],
                    "EmptyList": [],
                },
            }
            expected = byml_codec.dump(doc)
            actual = seed_accel._fast_byml_dump_impl(doc)
            self.assertEqual(actual, expected, f"Mismatch for endian={endian}")

    def test_fast_patch_strings_and_lift_actors_byte_identical(self) -> None:
        base_doc = {
            "endian": "<",
            "version": 7,
            "root": {
                "Actors": [
                    {
                        "Gyaml": "Item_Rupee_Green",
                        "Hash": byml_codec.U64(101),
                        "Translate": [1.0, 2.0, 3.0],
                    },
                    {
                        "Gyaml": "Obj_TBox_A_01",
                        "Hash": byml_codec.U64(202),
                        "Translate": [1.0, 2.0, 3.0],
                        "Dynamic": {"DropActor": "Item_DekuNut"},
                    },
                ]
            },
        }
        raw = byml_codec.dump(base_doc)
        edits = [
            {"path": ("Actors", 0, "Gyaml"), "before": "Item_Rupee_Green", "after": "Obj_Rando_Heart_Piece"},
            {"path": ("Actors", 0, "Scale"), "before": None, "after": (1.25, 1.25, 1.25)},
            {"path": ("Actors", 0, "Dynamic", "GetEventName"), "before": None, "after": "RandoChest_Test"},
            {"path": ("Actors", 1, "Dynamic", "DropActor"), "before": "Item_DekuNut", "after": "Item_Bomb"},
            {"path": ("Actors", 1, "Presence", "IsNegation"), "before": None, "after": True},
        ]

        ref_patched = byml_writer.patch_strings(raw, edits)
        ref_lifted = byml_writer.lift_actors(ref_patched, {0: 0.35})

        pool = seed_accel._SiliconWorkerPool(seed_accel.detect_seed_cpu_topology())
        try:
            with seed_accel._SeedAccelSession(Path("."), pool):
                acc_patched = byml_writer.patch_strings(raw, edits)
                acc_lifted = byml_writer.lift_actors(acc_patched, {0: 0.35})
                self.assertEqual(acc_patched, ref_patched)
                self.assertEqual(acc_lifted, ref_lifted)
                with self.assertRaises(ValueError):
                    byml_writer.patch_strings(
                        raw,
                        [{"path": ("Actors", 0, "Gyaml"), "before": "Wrong_Before", "after": "Item_Bomb"}],
                    )
        finally:
            pool.shutdown()

        # Verify all hooks cleanly restored after context exit
        self.assertIsNone(inspect_resources._SARC_UNPACK_HOOK)
        self.assertIsNone(inspect_resources._DECOMPRESS_HOOK)
        self.assertIsNone(byml_writer._PATCH_STRINGS_HOOK)
        self.assertIsNone(byml_writer._LIFT_ACTORS_HOOK)

    def test_explicit_disable_and_fault_injection_fallback(self) -> None:
        calls: list[str] = []

        def fake_fallback(nup_path, output, settings, progress=None, save_seed_id=None):
            calls.append("fallback")
            return {"ok": True, "mode": "fallback"}

        dummy_settings = randomizer_core.Settings(seed="unit-fallback")
        with tempfile.TemporaryDirectory() as tmp:
            out_a = Path(tmp) / "OutA"
            with mock.patch.dict(os.environ, {"OOT_SEED_ACCEL": "0"}):
                res = seed_accel.generate_with_fallback(
                    Path(tmp) / "fake.nup",
                    out_a,
                    dummy_settings,
                    fallback_fn=fake_fallback,
                )
            self.assertEqual(res, {"ok": True, "mode": "fallback"})
            self.assertEqual(calls, ["fallback"])

            # Fault injection inside _SeedAccelSession.__enter__ -> automatic clean fallback
            calls.clear()
            out_b = Path(tmp) / "OutB"
            msgs: list[str] = []
            with (
                mock.patch.dict(os.environ, {"OOT_SEED_ACCEL": "auto"}),
                mock.patch.object(seed_accel._SeedAccelSession, "__enter__", side_effect=RuntimeError("boom")),
            ):
                res2 = seed_accel.generate_with_fallback(
                    Path(tmp) / "fake.nup",
                    out_b,
                    dummy_settings,
                    progress=msgs.append,
                    fallback_fn=fake_fallback,
                )
            self.assertEqual(res2, {"ok": True, "mode": "fallback"})
            self.assertEqual(calls, ["fallback"])
            self.assertTrue(any("falling back to baseline Python generator" in m for m in msgs))

            # Validation error when output folder already exists must propagate directly
            out_b.mkdir()
            with mock.patch.dict(os.environ, {"OOT_SEED_ACCEL": "auto"}):
                with self.assertRaises(ValueError):
                    seed_accel.generate_with_fallback(
                        Path(tmp) / "fake.nup",
                        out_b,
                        dummy_settings,
                        fallback_fn=fake_fallback,
                    )

    @unittest.skipUnless(
        bool(os.environ.get("OOT_NUP")) and Path(os.environ.get("OOT_NUP", "")).is_file(),
        "Requires OOT_NUP environment variable pointing to clean base .nup",
    )
    def test_end_to_end_nup_byte_for_byte_parity_between_accel_and_fallback(self) -> None:
        nup = Path(os.environ["OOT_NUP"])
        opts = rando_options.preset("prudent")
        extra_kw = {}
        if "in_game_toasts" in randomizer_core.Settings.__dataclass_fields__:
            extra_kw["in_game_toasts"] = True
        settings = randomizer_core.Settings(
            seed="seed-accel-parity-regression",
            randomize_chests=False,
            avoid_vanilla=True,
            auto_skip_cutscenes=False,
            full=rando_options.validate(opts),
            **extra_kw,
        )
        with tempfile.TemporaryDirectory() as t_fb, tempfile.TemporaryDirectory() as t_acc:
            d_fb = Path(t_fb) / "Seed"
            d_acc = Path(t_acc) / "Seed"
            accel_msgs: list[str] = []
            with mock.patch.dict(os.environ, {"OOT_SEED_ACCEL": "0"}):
                randomizer_core.generate(nup, d_fb, settings)
            with mock.patch.dict(os.environ, {"OOT_SEED_ACCEL": "auto"}):
                randomizer_core.generate(nup, d_acc, settings, progress=accel_msgs.append)

            self.assertFalse(
                any("falling back to baseline" in m for m in accel_msgs),
                f"Accelerated generator unexpectedly fell back: {accel_msgs}",
            )

            fb_files = {p.relative_to(d_fb).as_posix(): p.read_bytes() for p in sorted(d_fb.rglob("*")) if p.is_file()}
            acc_files = {p.relative_to(d_acc).as_posix(): p.read_bytes() for p in sorted(d_acc.rglob("*")) if p.is_file()}
            self.assertEqual(set(fb_files), set(acc_files))
            diffs = [k for k in fb_files if fb_files[k] != acc_files[k]]
            self.assertEqual(diffs, [], f"Byte-level mismatch between fallback and accel in: {diffs}")


if __name__ == "__main__":
    unittest.main()
