import inspect
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import _src_path  # noqa: F401

from PySide6.QtWidgets import QApplication, QMessageBox
from oot_rando.gui_qt import main_window as mw_mod
from oot_rando.gui_qt import midna_bridge
from oot_rando.gui_qt.new_seed_page_qt import NewSeedPageQt
from oot_rando.gui_qt.spoiler_page_qt import SpoilerPageQt
from oot_rando.gui_qt.state import QtAppState
from oot_rando.parties import PartyLibrary
from oot_rando.randomizer import spoiler_report
from oot_rando.randomizer.randomizer_core import Settings, settings_identity


def _ensure_qapp():
    return QApplication.instance() or QApplication([])


def _make_valid_settings(seed: str = "SEED1234") -> Settings:
    tmp_page = NewSeedPageQt(QtAppState())
    tmp_page.seed_edit.setText(seed)
    base = tmp_page.build_settings()
    data = base.to_dict()
    data["seed"] = seed
    st = Settings.from_dict(data)
    st.validate_supported()
    return st


def _find_main_window_cls():
    from PySide6.QtWidgets import QMainWindow
    for _name, obj in inspect.getmembers(mw_mod, inspect.isclass):
        if obj.__module__ == mw_mod.__name__ and issubclass(obj, QMainWindow):
            return obj
    raise AssertionError("Main window class not found")


def _write_seed_files(
    seed_dir: Path, settings: Settings, seed_id: str, include_spoiler: bool = True
):
    seed_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "seed_id": seed_id,
        "settings": settings.to_dict(),
        "files": {},
    }
    checks = {
        "checks": [
            {
                "id": "KokiriForest#sword",
                "zone": "KokiriForest",
                "region": "Kokiri Forest",
                "name": "Kokiri Sword Chest",
            }
        ]
    }
    (seed_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    (seed_dir / "checks.json").write_text(
        json.dumps(checks, indent=2), encoding="utf-8"
    )
    if include_spoiler:
        spoiler = {
            "schema_version": 1,
            "seed_id": seed_id,
            "placements": [
                {
                    "id": "KokiriForest#sword",
                    "location": "Kokiri Sword Chest",
                    "item": "Kokiri Sword",
                    "source": "chest",
                    "sphere": 0,
                }
            ],
            "playthrough": [
                {"sphere": 0, "items": ["Kokiri Sword Chest: Kokiri Sword"]}
            ],
        }
        (seed_dir / "spoiler.json").write_text(
            json.dumps(spoiler, indent=2), encoding="utf-8"
        )
    return manifest


def _fake_read_artifact(directory):
    mf = json.loads((Path(directory) / "manifest.json").read_text(encoding="utf-8"))
    return mf, {}


class TestStep3RegenAndSpoilerQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = _ensure_qapp()

    def setUp(self):
        p_warn = patch.object(
            QMessageBox,
            "warning",
            side_effect=lambda *_a, **_kw: (_ for _ in ()).throw(
                AssertionError("Unexpected QMessageBox.warning: " + repr(_a[1:3]))
            ),
        )
        p_info = patch.object(
            QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok
        )
        p_warn.start()
        p_info.start()
        self.addCleanup(p_warn.stop)
        self.addCleanup(p_info.stop)

    def test_generate_for_party_preserves_spoiler_and_continues_active_party(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_root = root / "data"
            mods = root / "mods" / "0400486024DEC000"
            saves = root / "nand" / "0400486024DEC000"
            staged = root / "midna_staged"
            nup = root / "game.nup"
            mods.mkdir(parents=True)
            saves.mkdir(parents=True)
            staged.mkdir()
            nup.write_bytes(b"NUP0")

            settings = _make_valid_settings("REGEN123")
            sid1 = settings_identity(settings)[:16] + "1111111111111111"
            sid2 = settings_identity(settings)[:16] + "2222222222222222"
            mod_name = "OoT_Randomizer_" + settings_identity(settings)[:16]
            init_seed = root / "init_seed" / mod_name
            _write_seed_files(init_seed, settings, sid1)
            fake_midna = SimpleNamespace(
                cfg=SimpleNamespace(staged_for_generation_dir=str(staged))
            )

            with (
                patch("oot_rando.parties.running_game", return_value=None),
                patch("oot_rando.parties.read_artifact", side_effect=_fake_read_artifact),
                patch(
                    "oot_rando.parties.is_randomizer_seed",
                    side_effect=lambda p: (Path(p) / "manifest.json").is_file(),
                ),
                patch(
                    "oot_rando.randomizer.artifact.read_artifact",
                    side_effect=_fake_read_artifact,
                ),
                patch(
                    "oot_rando.randomizer.mods_folder.validate_nup_file",
                    return_value=nup,
                ),
                patch("oot_rando.gui_qt.midna_bridge.data_dir", return_value=data_root),
            ):
                lib = PartyLibrary(root / "Parties")
                p1 = lib.create("Run 1", init_seed, mods, saves)
                lib.activate(p1["id"])
                slot0 = saves / "slot_0"
                slot0.mkdir(parents=True)
                (slot0 / "progress.sav").write_bytes(b"SAVE_PROGRESS_V1")
                trk_dir = lib.tracker_dir(p1["id"])
                trk_dir.mkdir(parents=True, exist_ok=True)
                trk_file = trk_dir / "tracker.json"
                trk_file.write_text(
                    json.dumps({"seed_id": sid1, "checked": ["KokiriForest#sword"]}),
                    encoding="utf-8",
                )

                def _fake_gen(_nup, staging_mods, gen_settings, _archive, progress):
                    progress("Generating regenerated party seed...")
                    out = Path(staging_mods) / mod_name
                    _write_seed_files(out, gen_settings, sid2, include_spoiler=True)
                    return out

                with patch(
                    "oot_rando.gui.generation_worker.generate_isolated",
                    side_effect=_fake_gen,
                ):
                    p2, seed_dir, _note = midna_bridge.generate_for_party(
                        lib,
                        "Run 1 (regenerated)",
                        nup,
                        mods,
                        saves,
                        settings,
                        lambda _m: None,
                        midna_window=fake_midna,
                        continuing=True,
                        tracker=trk_file,
                    )

                archived_sp = data_root / "generated" / mod_name / "spoiler.json"
                self.assertTrue(archived_sp.is_file())
                snap_sp = lib.bundle(p2) / "seed" / "spoiler.json"
                self.assertTrue(snap_sp.is_file())
                imp_trk = lib.folder(p2["id"]) / "imported-tracker.json"
                self.assertTrue(imp_trk.is_file())
                imp_data = json.loads(imp_trk.read_text(encoding="utf-8"))
                self.assertEqual(imp_data["seed_id"], sid2)
                self.assertEqual(imp_data["checked"], ["KokiriForest#sword"])
                self.assertEqual(
                    (saves / "slot_0" / "progress.sav").read_bytes(),
                    b"SAVE_PROGRESS_V1",
                )

                live_sp = Path(seed_dir) / "spoiler.json"
                if live_sp.is_file():
                    live_sp.unlink()
                rep = spoiler_report.load_report(seed_dir, [data_root / "generated"])
                self.assertEqual(rep["seed_id"], sid2)

    def test_spoiler_page_search_roots_and_open_spoiler_text_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = _make_valid_settings("SPOIL777")
            sid = settings_identity(settings)[:16] + "abcdef0123456789"
            mod_name = "OoT_Randomizer_" + settings_identity(settings)[:16]
            live_dir = root / "mods" / mod_name
            _write_seed_files(live_dir, settings, sid, include_spoiler=False)
            uninstalled = root / "ArchivedSeeds" / mod_name
            _write_seed_files(uninstalled, settings, sid, include_spoiler=True)

            state = QtAppState()
            state.artifact = str(live_dir)
            state.artifact_manifest = {"seed_id": sid, "settings": settings.to_dict()}
            page = SpoilerPageQt(state)

            fake_cfg = SimpleNamespace(
                uninstalled_seeds_dir=str(root / "ArchivedSeeds"),
                custom_seed_folders=[],
                target_mods_dir=str(root / "mods"),
            )
            opened: list[Path] = []
            with (
                patch(
                    "oot_rando.midnas_devotion.core.config.AppConfig",
                    return_value=fake_cfg,
                ),
                patch(
                    "oot_rando.gui_qt.spoiler_page_qt.open_in_file_manager",
                    side_effect=lambda p: opened.append(Path(p)),
                ),
            ):
                page.open_spoiler_text()

            expected_txt = uninstalled / "spoiler.txt"
            self.assertTrue(expected_txt.is_file())
            self.assertEqual(opened, [expected_txt])
            self.assertIn("Kokiri Sword", expected_txt.read_text(encoding="utf-8"))

            expected_txt.unlink()
            opened.clear()
            real_write = spoiler_report.write_text
            fallback_state = root / "state_fallback"

            def _ro_first_write(rep, dest):
                if Path(dest).parent == uninstalled:
                    raise PermissionError("read-only archive")
                return real_write(rep, dest)

            with (
                patch(
                    "oot_rando.midnas_devotion.core.config.AppConfig",
                    return_value=fake_cfg,
                ),
                patch(
                    "oot_rando.gui_qt.spoiler_page_qt.state_dir",
                    return_value=fallback_state,
                ),
                patch(
                    "oot_rando.randomizer.spoiler_report.write_text",
                    side_effect=_ro_first_write,
                ),
                patch(
                    "oot_rando.gui_qt.spoiler_page_qt.open_in_file_manager",
                    side_effect=lambda p: opened.append(Path(p)),
                ),
            ):
                page.open_spoiler_text()

            self.assertEqual(len(opened), 1)
            self.assertEqual(opened[0].parent, fallback_state / "spoilers")
            self.assertTrue(opened[0].is_file())

    def test_outdated_seed_banner_points_to_new_seed_and_retires_regeneration(self):
        from oot_rando.gui_qt.home_page import HomePage

        win_cls = _find_main_window_cls()
        self.assertFalse(hasattr(win_cls, "regenerate_current_seed"))
        self.assertFalse(hasattr(win_cls, "_handle_regenerate"))
        self.assertFalse(hasattr(win_cls, "_offer_save_migration"))
        self.assertFalse(hasattr(NewSeedPageQt, "start_regeneration"))

        state = QtAppState()
        state.artifact = Path("/tmp/fake_seed")
        state.artifact_manifest = {"seed_id": "old_sid", "app_version": "0.8.0"}

        navigated = []
        home = HomePage(
            state,
            on_navigate=lambda key: navigated.append(key),
            on_open_seed=lambda: None,
            on_open_folder=lambda: None,
        )
        home.refresh()
        self.assertFalse(home.regen_box.isHidden())
        self.assertIn("roll a New Seed", home.regen_text_lbl.text())
        self.assertEqual(home.regen_btn.text(), "New seed")
        home.regen_btn.click()
        self.assertEqual(navigated, ["newseed"])

        shown = []
        fake_win = SimpleNamespace(
            parties_page=SimpleNamespace(
                last_switch_note="",
                render_parties=lambda: None,
            ),
            _on_party_activated=lambda _p, _s: None,
            show_page=lambda p: shown.append(p),
        )
        with patch("oot_rando.gui_qt.main_window.QMessageBox.information"):
            win_cls._on_party_generated(
                fake_win, {"name": "MyParty"}, "/tmp/new_seed", ""
            )
        self.assertEqual(shown, ["parties"])


if __name__ == "__main__":
    unittest.main()
