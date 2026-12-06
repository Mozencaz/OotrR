"""Independent ocarina checks, verified using the committed AP catalog."""
import _src_path  # noqa: F401

from copy import deepcopy
import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from oot_rando.archipelago.bridge import PlayerWorld, to_ap_yaml
from oot_rando.logic import rando_options
from oot_rando.logic.world import World
from oot_rando.randomizer.full_randomizer import OCARINA_CHECKS, prepare
from oot_rando.seed_loadouts import coerce_full_options


class OcarinaOptionTest(unittest.TestCase):
    def test_old_settings_and_loadouts_still_follow_quest(self):
        old = {'shuffle_ocarinas': False, 'shuffle_quest_rewards': True}
        values = rando_options.validate(old, supported_only=True)
        self.assertEqual(values['shuffle_ocarinas'], 'quest')
        self.assertEqual(rando_options.recorded(values)['shuffle_ocarinas'], False)
        self.assertEqual(coerce_full_options(old), (values, []))
        legacy, notes = rando_options.from_ap_yaml(
            'OoT Remake:\n  shuffle_quest_rewards: true\n'
            'OoT Remake application:\n  shuffle_ocarinas: false\n'
        )
        self.assertEqual((legacy, notes), (values, []))

    def test_yaml_round_trip_and_original_toggle(self):
        for mode in ('quest', 'on', 'off'):
            with self.subTest(mode=mode):
                values = rando_options.validate({'shuffle_ocarinas': mode}, supported_only=True)
                self.assertEqual(rando_options.from_ap_yaml(to_ap_yaml(values)), (values, []))
        for spelling, expected in (('false', 'off'), ('true', 'on')):
            values, notes = rando_options.from_ap_yaml(f'Ocarina of Time:\n  shuffle_ocarinas: {spelling}\n')
            self.assertEqual(notes, [])
            self.assertEqual(values['shuffle_ocarinas'], expected)

    def test_shuffle_selects_only_the_named_checks(self):
        archive = Path(__file__).resolve().parents[1] / 'apworld' / 'oot_remake.apworld'
        with ZipFile(archive) as world:
            catalog = json.loads(world.read('oot_remake/catalog.json'))
        data = World()
        expected_ocarinas = {'quest#' + location for location in OCARINA_CHECKS}
        for quest, mode, shuffle_ocarinas in (
            (False, 'quest', False), (True, 'quest', True),
            (False, 'on', True), (True, 'on', True),
            (False, 'off', False), (True, 'off', False),
        ):
            with self.subTest(quest=quest, mode=mode):
                values = {'shuffle_quest_rewards': quest, 'shuffle_ocarinas': mode}
                result = prepare(data, values, deepcopy(catalog['groups']), deepcopy(catalog['enemies']),
                                 'ocarina-test', extra=deepcopy(catalog['extra']))
                selected = {gid for gid, entry in result.shuffled.items() if entry['source'] == 'quest'}
                self.assertEqual(selected & expected_ocarinas, expected_ocarinas if shuffle_ocarinas else set())
                self.assertEqual('quest#ToT Light Arrows Cutscene' in selected, quest)
                self.assertNotIn('quest#HC Zeldas Letter', selected)
        player = PlayerWorld(catalog, {'shuffle_ocarinas': 'on'}, 'ocarina-test')
        self.assertLessEqual(expected_ocarinas, set(player.c.shuffled))
        self.assertNotIn('quest#ToT Light Arrows Cutscene', player.c.shuffled)
