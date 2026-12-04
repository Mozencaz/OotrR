"""Cross-check solo generation and Archipelago against the committed game catalog."""
import _src_path  # noqa: F401
from copy import deepcopy
import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from oot_rando.archipelago import bridge
from oot_rando.logic.world import World
from oot_rando.randomizer import full_randomizer


class SimpleOptionsTests(unittest.TestCase):
    def test_fill_replay_and_ap_agree(self):
        path = Path(__file__).resolve().parents[1] / 'apworld' / 'oot_remake.apworld'
        with ZipFile(path) as apworld:
            catalog = json.loads(apworld.read('oot_remake/catalog.json'))
        data = World()
        # Seed-key fixtures exercising both outcomes of the random draw.
        for mode, age, key in (('open', 'child', 'smoke-3'), ('stones', 'adult', 'smoke-0')):
            with self.subTest(bridge=mode, age=age):
                options = dict(shopsanity='2', shuffled_shop_price=73, bridge=mode, starting_age='random')

                def game():
                    return deepcopy(catalog['groups']), deepcopy(catalog['enemies'])

                generated = full_randomizer.plan(data, options, *game(), key, extra=deepcopy(catalog['extra']))
                assigned = {p['id']: p['ap_item'] for p in generated['spoiler']}
                replay = full_randomizer.replay(data, options, *game(), assigned, seed_key=key,
                                                extra=deepcopy(catalog['extra']))
                self.assertTrue(replay['beatable'])
                self.assertEqual(generated['options'], replay['options'])
                self.assertTrue(any(p['source'] == 'shop' for p in generated['placements']))
                player = bridge.PlayerWorld(catalog, options, key)
                placements = {gid: {'item': 'Rupees (5)', 'own': True} for gid in player.c.shuffled}
                patch = player.patch(placements, [], 'test', 'test', 1, catalog['game_build'])
                bridge.check_patch(patch)
                for resolved in (generated['options'], patch['options']):
                    self.assertEqual(resolved['starting_age'], age)
                    self.assertEqual(resolved['open_door_of_time'], age == 'adult')
                    self.assertEqual(resolved['shuffled_shop_price'], 73)
                    self.assertEqual(resolved['bridge'], mode)
