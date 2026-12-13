"""QoL controls survive imports and control the generated settings independently."""
import itertools
import tempfile
from pathlib import Path
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import _src_path  # noqa: F401
from oot_rando.archipelago.bridge import to_ap_yaml
from oot_rando.gui.randomizer_gui import (
    Application,
    GAME_CHOICE_OPTIONS,
    MANUAL_SKIP_KEYS,
    OPTIONS,
    SKIP_OPTIONS,
    SKIP_ROWS,
)
from oot_rando.logic import rando_options
from oot_rando.randomizer.randomizer_core import Settings
from oot_rando.randomizer import settings_string


class QolOptionsTests(unittest.TestCase):
    def setUp(self):
        self.tcl = tk.Tcl()
        self.app = Application.__new__(Application)
        self.app.seed = tk.StringVar(self.tcl, 'qol-options')
        self.app.game_choice_vars = {
            name: tk.StringVar(self.tcl, option.default)
            for name, option in GAME_CHOICE_OPTIONS.items()
        }
        self.app.game_choice_displays = {
            name: tk.StringVar(self.tcl, next(label for value, label, _ in option.values
                                              if value == option.default))
            for name, option in GAME_CHOICE_OPTIONS.items()
        }
        self.app.options = {name: tk.BooleanVar(self.tcl, True) for name, _ in OPTIONS}
        self.app.full_vars = {option.name: tk.BooleanVar(self.tcl, option.default)
                              for option in rando_options.OPTIONS if option.kind == 'bool'}
        self.app.categories = {}
        self.app.update_category_states = Mock()
        self.app.economy_preset = tk.StringVar(self.tcl, 'vanilla')
        self.app.economy_display = tk.StringVar(self.tcl, 'Vanilla')

    def test_economy_preset_round_trips_through_seed_settings(self):
        self.app.game_choice_vars['economy_preset'].set('vanilla')
        settings = self.app.get_settings()
        self.assertEqual(settings.economy_preset, 'vanilla')

        full = rando_options.preset('ap_defaults')
        self.app.apply_full = Mock()
        self.app.apply_settings(Settings('reloaded', randomize_chests=False, full=full,
                                         economy_preset='better_rupees'))
        self.assertEqual(self.app.game_choice_vars['economy_preset'].get(), 'better_rupees')
        self.assertEqual(
            self.app.game_choice_displays['economy_preset'].get(),
            next(label for value, label, _ in GAME_CHOICE_OPTIONS['economy_preset'].values
                 if value == 'better_rupees'))

    def test_custom_settings_are_loaded_and_only_emitted_in_custom_mode(self):
        values = {'Rupee (1)': ['Bombs (5)']}
        full = rando_options.preset('ap_defaults')
        self.app.apply_full = Mock()
        self.app.rupee_custom_panel = Mock()
        self.app.rupee_custom_panel.get_settings.return_value = values
        self.app.apply_settings(Settings('custom', randomize_chests=False, economy_preset='custom',
                                         full=full, custom_rupee_replacements=values))
        self.app.rupee_custom_panel.apply_settings.assert_called_once_with(values)
        self.app.full_values = Mock(return_value=full)
        self.assertEqual(self.app.get_settings().custom_rupee_replacements, values)
        for preset in ('vanilla', 'gold_rush'):
            with self.subTest(preset=preset):
                self.app.economy_preset.set(preset)
                self.assertEqual(self.app.get_settings().custom_rupee_replacements, {})

    def test_each_skip_combination_round_trips_without_forcing_on(self):
        for flags in itertools.product((False, True), repeat=len(SKIP_OPTIONS)):
            for (name, _), flag in zip(SKIP_OPTIONS, flags):
                self.app.options[name].set(flag)
            settings = self.app.get_settings()
            restored, _ = settings_string.decode(settings_string.encode(settings))
            self.app.apply_settings(restored)
            for (name, _), flag in zip(SKIP_OPTIONS, flags):
                self.assertEqual(self.app.options[name].get(), flag)
                self.assertEqual(getattr(self.app.get_settings(), name), flag)

    def test_one_manual_skip_switch_drives_both_skip_settings(self):
        self.app.manual_skip = tk.BooleanVar(self.tcl, True)
        self.app.bind_manual_skip()
        for on in (False, True):
            self.app.manual_skip.set(on)
            settings = self.app.get_settings()
            self.assertEqual((settings.skip_locked_cutscenes, settings.skip_auto_dialogues), (on, on))
        # A mixed pair (older seed) shows the switch off without rewriting the pair.
        self.app.options['skip_auto_dialogues'].set(False)
        self.assertFalse(self.app.manual_skip.get())
        self.assertTrue(self.app.options['skip_locked_cutscenes'].get())
        self.app.manual_skip.set(True)
        self.assertTrue(self.app.options['skip_auto_dialogues'].get())
        self.assertEqual({name for name, _ in SKIP_ROWS} & set(MANUAL_SKIP_KEYS), set())

    def test_old_fast_chests_import_can_be_turned_off(self):
        self.app.apply_full = Mock()
        self.app.apply_settings(Settings('legacy', randomize_chests=False,
                                         full=rando_options.validate({'fast_chests': True})))
        self.assertTrue(self.app.options['skip_chest_cutscenes'].get())
        for enabled in (False, True):
            self.app.options['skip_chest_cutscenes'].set(enabled)
            self.assertEqual(self.app.full_values()['fast_chests'], enabled)

    def test_turbo_a_ui_option_is_removed(self):
        self.assertFalse(hasattr(Application, 'start_turbo'))
        self.assertFalse(hasattr(Application, 'turbo_toggled'))
        self.assertFalse(hasattr(Application, 'heal_legacy_turbo_binds'))

    def test_yaml_import_updates_shared_chest_control_both_ways(self):
        self.app.apply_full = Mock()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'options.yaml'
            for enabled in (False, True):
                self.app.options['skip_chest_cutscenes'].set(not enabled)
                path.write_text(to_ap_yaml({'fast_chests': enabled}), encoding='utf-8')
                with patch('oot_rando.gui.randomizer_gui.filedialog.askopenfilename', return_value=str(path)), \
                     patch.object(self.app, 'notify'), patch.object(self.app, 'show_notice'):
                    self.app.import_ap_yaml()
                self.assertEqual(self.app.options['skip_chest_cutscenes'].get(), enabled)
                self.assertEqual(self.app.full_values()['fast_chests'], enabled)

    def test_game_choice_options_keys_in_copy(self):
        from oot_rando.gui.randomizer_gui import GAME_OPTION_COPY
        for key in GAME_CHOICE_OPTIONS:
            self.assertIn(key, GAME_OPTION_COPY)

if __name__ == '__main__':
    unittest.main()
