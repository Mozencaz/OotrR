"""Fully open fortress: cardinal one-time start grant, not a removed shuffled reward."""
import _src_path  # noqa: F401
import json
import os
from pathlib import Path
import unittest
from zipfile import ZipFile

from oot_rando.archipelago import bridge
from oot_rando.catalog.gerudo import CARD_ACTOR, CARD_ITEM, CARD_LOCATION
from oot_rando.logic import rando_options
from oot_rando.patching import game_defaults, gerudo_fortress as g, world_openings as w
from oot_rando.randomizer.randomizer_core import starting_pouch_items

NUP = os.environ.get('OOT_NUP')


class FortressOpenTest(unittest.TestCase):
    def test_choice_rejects_shuffle_and_grants_unique_card(self):
        full = rando_options.validate({'gerudo_fortress': 'open'}, supported_only=True)
        with self.assertRaisesRegex(ValueError, 'Membership Card'):
            rando_options.validate(dict(full, shuffle_gerudo_card=True), supported_only=True)
        self.assertEqual(starting_pouch_items({'options': full}).count(CARD_ACTOR), 1)
        self.assertEqual(starting_pouch_items({'options': full,
                                              'starting': [{'item': CARD_ITEM, 'actor': CARD_ACTOR}]}).count(CARD_ACTOR), 1)
        self.assertNotIn(CARD_ACTOR, starting_pouch_items({'options': {'gerudo_fortress': 'fast'}}))

    def test_archipelago_prepares_fortress_without_phantom_card(self):
        path = Path(__file__).resolve().parents[1] / 'apworld' / 'oot_remake.apworld'
        with ZipFile(path) as apworld:
            catalog = json.loads(apworld.read('oot_remake/catalog.json'))
        options = {'gerudo_fortress': 'open', 'starting_age': 'adult'}
        player = bridge.PlayerWorld(catalog, options, 'fortress open test')
        self.assertEqual(player.c.starting[CARD_ITEM], 1)
        self.assertIsNone(player.c.base.get(CARD_LOCATION))
        self.assertNotIn(CARD_ITEM, player.pool)
        state, _, _ = player.c.sweep({})
        self.assertIn('GF Outside Gate', state.reached['adult'])
        self.assertIn('Gerudo Training Ground Lobby', state.reached['adult'])


@unittest.skipUnless(NUP, 'OOT_NUP is not configured')
class NativeFortressOpenTest(unittest.TestCase):
    def test_patch_native_open_state_does_not_precollect_keys(self):
        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import Byml, decompress, dictionaries
        from oot_rando.game.world_maps import effective_members

        nup = Nup(NUP)
        self.addCleanup(nup.stream.close)
        members = effective_members(nup)
        dictionary = dictionaries(nup)

        def read(path):
            return nup.read(members[path])

        original = decompress(read(game_defaults.GAMEDATA), dictionary)
        opts = rando_options.validate({'gerudo_fortress': 'open'}, supported_only=True)
        patched, resources, openings = w.apply_openings(
            opts, lambda path: decompress(read(path), dictionary), original, b'', read)
        defaults = openings['gerudo_fortress']['defaults']
        self.assertEqual(set(resources), {g.CELL_MODULE, g.UNLOCK_FLOW})
        self.assertEqual(game_defaults.read_defaults(patched, defaults), defaults)
        self.assertTrue(defaults[g.CARD])
        self.assertEqual(defaults['Step_SageOfSpirit'], 'Step02')
        self.assertEqual(defaults[w.CARPENTERS_HELPED], 4)
        self.assertEqual(defaults[w.CARPENTERS_LEFT], 0)
        self.assertTrue(all(defaults[flag] for flag in g.released_flags()))
        self.assertFalse(any('SmallKey' in flag for flag in defaults))
        room_path = 'Banc/GerudoFortress/GerudoFortress_Adult_Static.bcett.byml.zs'
        actors = Byml(decompress(read(room_path), dictionary)).root['Actors']
        keys = [a for a in actors if a.get('Name', '').startswith('SmallKeyForEvent_')]
        self.assertEqual(len(keys), 4)
        self.assertEqual({a['Presence']['FlagName'] for a in keys},
                         {flag for flag in defaults if 'DestroyGerudoThief' in flag})
        self.assertFalse(any(a['Presence']['IsNegation'] for a in keys))
