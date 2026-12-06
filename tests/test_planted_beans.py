"""Pre-planted Magic Beans: solver and native GameData agree."""
import _src_path  # noqa: F401
from collections import Counter
import os
from pathlib import Path
import tempfile
import unittest

from oot_rando.archipelago.bridge import ap_option_specs
from oot_rando.formats import byml_codec
from oot_rando.formats.inspect_nup import Nup
from oot_rando.formats.inspect_resources import decompress, dictionaries
from oot_rando.game.world_maps import effective_members
from oot_rando.logic import rando_options
from oot_rando.logic.rules import Logic
from oot_rando.logic.world import World
from oot_rando.patching import game_defaults, planted_beans
from oot_rando.patching.soul_adapter import murmur3
from oot_rando.randomizer import verify
from oot_rando.randomizer.randomizer_core import Settings, generate, settings_identity


NUP = os.environ.get('OOT_NUP')


class Options(unittest.TestCase):
    def test_inactive_is_not_recorded_and_active_round_trips(self):
        def seed(settings):
            return Settings(seed='pre-planted-beans-id', randomize_chests=False, full=settings)

        vanilla = seed({})
        disabled = seed({'plant_beans': False})
        active = seed({'plant_beans': True})
        self.assertNotIn('plant_beans', vanilla.to_dict()['full'])
        self.assertEqual(vanilla.to_dict(), disabled.to_dict())
        self.assertEqual(settings_identity(vanilla), settings_identity(disabled))
        self.assertNotEqual(settings_identity(vanilla), settings_identity(active))
        active.validate_supported()
        self.assertTrue(Settings.from_dict(active.to_dict()).full['plant_beans'])
        spec = next(spec for spec in ap_option_specs() if spec['name'] == 'plant_beans')
        self.assertFalse(spec['default'])

    def test_adult_rides_without_a_bean(self):
        world = World()
        checks = {'LH Freestanding PoH', 'Graveyard Freestanding PoH'}
        for active in (False, True):
            with self.subTest(active=active):
                options = rando_options.validate({'starting_age': 'adult', 'plant_beans': active},
                                                 supported_only=True)
                logic = Logic(world, rando_options.ap_settings(options, open_forest=True))
                _, reached, _ = logic.sweep(dict.fromkeys(checks),
                                            logic.new_state(Counter({'Megaton Hammer': 1})))
                self.assertEqual(checks.intersection(reached), checks if active else set())

    def test_native_struct_mismatch_is_rejected(self):
        fake = byml_codec.dump({'endian': '<', 'version': 7, 'root': {'Data': {
            'Struct': [{'Hash': byml_codec.U32(murmur3(planted_beans.PLANTED_STRUCT)), 'DefaultValue': []}],
        }}})
        with self.assertRaisesRegex(ValueError, 'plant struct layout'):
            planted_beans.apply(fake)


@unittest.skipUnless(NUP, 'OOT_NUP not set')
class NativeGame(unittest.TestCase):
    def test_only_saved_plant_defaults_change(self):
        nup = Nup(NUP)
        with nup.stream:
            members = effective_members(nup)
            original = decompress(nup.read(members[game_defaults.GAMEDATA]), dictionaries(nup))
        patched = planted_beans.apply(original)
        planted_beans.check_applied(patched)
        with self.assertRaisesRegex(ValueError, 'Magic Bean defaults'):
            planted_beans.check_applied(original)
        before, after = [byml_codec.load(raw)['root']['Data'] for raw in (original, patched)]
        changed = {murmur3(name) for name in planted_beans.PLANTED_NAMES}
        self.assertEqual(len(changed), 11)
        # Compare every row, including all bug/Skulltula flags, and all non-Bool sections.
        for table in set(before) | set(after):
            if table != 'Bool':
                self.assertEqual(before[table], after[table])
                continue
            expected = [dict(row, DefaultValue=True) if row['Hash'] in changed else row for row in before[table]]
            self.assertEqual(expected, after[table])

    def test_generate_and_replay_native_seed(self):
        settings = Settings(seed='pre-planted-beans', randomize_chests=False, full={'plant_beans': True})
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'seed'
            manifest = generate(NUP, output, settings)
            self.assertTrue(manifest['settings']['full']['plant_beans'])
            self.assertTrue(manifest['full_randomizer']['new_save_required'])
            self.assertTrue(verify.verify(NUP, output)['beatable'])


if __name__ == '__main__':
    unittest.main()
