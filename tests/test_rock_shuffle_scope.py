"""Existing rock reward checks can be selected by their curated size labels."""
import _src_path  # noqa: F401
import copy
import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from oot_rando.archipelago import bridge
from oot_rando.game.extra_sources import rock_scope
from oot_rando.logic import rando_options
from oot_rando.logic.world import World
from oot_rando.randomizer import full_randomizer
from oot_rando.randomizer.randomizer_core import Settings


class RockShuffleScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apworld = Path(__file__).resolve().parents[1] / 'apworld' / 'oot_remake.apworld'
        with ZipFile(apworld) as archive:
            cls.catalog = json.loads(archive.read('oot_remake/catalog.json'))
        cls.rocks = {gid: entry for gid, entry in cls.catalog['extra'].items() if entry['source'] == 'rocks'}

    def test_curated_rock_labels_and_unclassified(self):
        self.assertEqual(rock_scope(self.rocks['KokiriForest#rocks#11881247981246911148']), 'small')
        self.assertEqual(rock_scope(self.rocks['GoronCity#rocks#6224093172612549845']), 'large')
        self.assertEqual(rock_scope(self.rocks['GoronCity#rocks#2214331431043654664']), 'large')
        self.assertIsNone(rock_scope(self.rocks['KokiriForest#rocks#4738397009648900238']))
        self.assertIsNone(rock_scope({'variants': [{'label': 'Small Rock'}, {'label': 'Big Rock'}]}))
        self.assertIsNone(rock_scope({'variants': [{'label': 'Small Rock'}, {}]}))

    def test_legacy_defaults_and_yaml_roundtrip(self):
        for enabled in (False, True):
            settings = Settings(seed='rock legacy', full={'shuffle_rocks': enabled}, randomize_chests=False)
            recorded = settings.to_dict()
            self.assertNotIn('rock_shuffle_scope', recorded['full'])
            self.assertEqual(Settings.from_dict(recorded).full['rock_shuffle_scope'], 'all')
            self.assertIs(Settings.from_dict(recorded).full['shuffle_rocks'], enabled)
        options = rando_options.validate({'shuffle_rocks': True, 'rock_shuffle_scope': 'large'})
        self.assertEqual(rando_options.from_ap_yaml(bridge.to_ap_yaml(options)), (options, []))

    def test_planner_and_archipelago_select_same_rock_checks(self):
        data = World()
        expected = {}
        for scope in ('small', 'large', 'all'):
            with self.subTest(scope=scope):
                options = {'shuffle_rocks': True, 'rock_shuffle_scope': scope}
                plan = full_randomizer.prepare(
                    data, options, copy.deepcopy(self.catalog['groups']), copy.deepcopy(self.catalog['enemies']),
                    'rock scope', extra=copy.deepcopy(self.catalog['extra']))
                player = bridge.PlayerWorld(self.catalog, options, 'rock scope')
                rock_ids = {gid for gid, entry in plan.shuffled.items() if entry['source'] == 'rocks'}
                ap_rocks = {gid for gid in player.c.shuffled if gid in self.rocks}
                self.assertEqual(rock_ids, ap_rocks)
                self.assertTrue(rock_ids)
                self.assertTrue(all(scope == 'all' or rock_scope(self.rocks[gid]) == scope for gid in rock_ids))
                expected[scope] = rock_ids
        self.assertFalse(expected['small'] & expected['large'])
        self.assertLess(expected['small'] | expected['large'], expected['all'])
        self.assertFalse(full_randomizer.enabled_sources({'shuffle_rocks': False, 'rock_shuffle_scope': 'small'}))
