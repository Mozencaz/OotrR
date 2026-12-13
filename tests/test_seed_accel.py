"""Regression tests for AMD Multi-CCD/X3D & Intel Hybrid P/E seed acceleration and pure-Python fallback."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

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
