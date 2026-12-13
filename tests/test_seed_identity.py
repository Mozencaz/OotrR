"""Frozen seed identities (no game needed).

``settings_identity`` hashes ``Settings.to_dict()``: the seed id of every installed seed,
party and Archipelago slot depends on its exact shape (omitted defaults, legacy names,
sorted lists). A refactor of ``Settings`` or ``rando_options`` must keep these values.

If one changes on purpose (a new option recorded in every seed, a preset changed), bump
``GENERATOR_VERSION`` in randomizer_core.py and update the value here in the same commit.
"""
import _src_path  # noqa: F401
import unittest

from oot_rando.logic import rando_options
from oot_rando.randomizer.randomizer_core import Settings, settings_identity

EXPECTED = {
    'prudent_default': 'a280da56243598d2469066cba429ca2a95b01e61a30e25257be7ba28d3191787',
    'no_chests': 'bbd0ec1f72cc2708fb351baef03e79c6be9b6e1d09805bf8a553584bfbbe9cff',
    'skips': '0275deda9945d927524541c6168306b8cdba519f9b600ae149966f679fc6bbea',
    'full_ap_defaults': 'ed577ec981d0eb3abe6d1a358213de134118f49a449d7f41d5ea18e38ae20c8c',
    'full_everything': '6d6840c237598af4897bed9c2099de27367bac53ef8b7e502afc818edc1093ea',
    'full_prudent': '7faca842fd9332bdfd610a416d137ec8057c7a70e5158f15f779c40b960672d4',
}


def cases():
    found = {
        'prudent_default': Settings('identity'),
        'no_chests': Settings('identity', randomize_chests=False),
        'skips': Settings('identity', skip_locked_cutscenes=True, skip_chest_cutscenes=True,
                          skulltulas_always_present=True),
    }
    for preset in ('ap_defaults', 'everything', 'prudent'):
        found['full_' + preset] = Settings('identity', randomize_chests=False, full=rando_options.preset(preset))
    return found


class SeedIdentityTest(unittest.TestCase):
    def test_identities_are_frozen(self):
        for name, settings in cases().items():
            with self.subTest(name):
                # Fixed generator/adapter versions: only the settings serialization is frozen here.
                self.assertEqual(settings_identity(settings, 'frozen', 'frozen'), EXPECTED[name])

    def test_round_trip_keeps_the_identity(self):
        for name, settings in cases().items():
            with self.subTest(name):
                again = Settings.from_dict(settings.to_dict())
                self.assertEqual(settings_identity(again), settings_identity(settings))

    def test_serialization_does_not_change_the_settings(self):
        for name, settings in cases().items():
            with self.subTest(name):
                before = settings.to_dict()
                settings.to_dict()
                settings.validate()
                self.assertEqual(settings.to_dict(), before)

    def test_removed_legacy_skip_keys_rejected_and_seed_is_outdated_flags_stale(self):
        from oot_rando import __version__ as app_version
        from oot_rando.randomizer.artifact import seed_is_outdated
        from oot_rando.randomizer.randomizer_core import GENERATOR_VERSION

        for removed_key in ('skip_intro', 'skip_saria_dialogue', 'skip_npc_dialogues'):
            with self.subTest(removed_key=removed_key), self.assertRaises(ValueError):
                Settings.from_dict({'seed': 'legacy-rejected', removed_key: True})

        base_manifest = {
            'seed_id': 'a' * 64,
            'app_version': app_version,
            'generator_version': GENERATOR_VERSION,
        }
        self.assertFalse(seed_is_outdated(base_manifest))
        self.assertTrue(seed_is_outdated(dict(base_manifest, generator_version='0.10.0')))
        self.assertTrue(seed_is_outdated(dict(base_manifest, app_version='0.7.0')))

if __name__ == '__main__':
    unittest.main()
