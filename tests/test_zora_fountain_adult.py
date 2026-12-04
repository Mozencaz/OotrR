"""Native adult fountain access is exposed without changing the child letter quest."""
import _src_path  # noqa: F401
from collections import Counter
import os
import unittest

from oot_rando.archipelago import bridge
from oot_rando.logic import rando_options
from oot_rando.logic.rules import Logic
from oot_rando.logic.world import World
from oot_rando.patching import world_openings
from oot_rando.randomizer.full_randomizer import ruto_letter_removed

NUP = os.environ.get('OOT_NUP')


class ZoraFountainAdultOptionTest(unittest.TestCase):
    def test_selectable_and_legacy_archipelago_indices(self):
        opts = rando_options.validate({'zora_fountain': 'adult'}, supported_only=True)
        self.assertIn('adult', rando_options.BY_NAME['zora_fountain'].experimental)
        spec = next(spec for spec in bridge.ap_option_specs() if spec['name'] == 'zora_fountain')
        self.assertEqual(spec['values'], ['closed', 'open', 'adult'])
        self.assertFalse(ruto_letter_removed(opts))

    def test_fountain_route_depends_on_age_and_letter(self):
        starting_items = {'Ocarina': 1, 'Zeldas Lullaby': 1, 'Bomb Bag': 1, 'Progressive Scale': 1}
        world = World()
        for age, letter, fountain, delivered in (
                ('child', False, False, False), ('child', True, True, True),
                ('adult', False, True, False), ('adult', True, True, False)):
            with self.subTest(age=age, letter=letter):
                items = dict(starting_items)
                if letter:
                    items['Rutos Letter'] = 1
                logic = Logic(world, {'starting_age': age, 'open_forest': 'closed_deku',
                                      'zora_fountain': 'adult'})
                state, collected, _ = logic.sweep({'Deliver Rutos Letter': 'Deliver Letter'},
                                                  logic.new_state(Counter(items)))
                self.assertIn('Zoras Domain', state.reached[age])
                self.assertEqual('Zoras Fountain' in state.reached[age], fountain)
                self.assertEqual('Deliver Rutos Letter' in collected, delivered)

    def test_adult_option_does_not_write_world_openings(self):
        def read(path):
            self.fail(f'Unexpected resource read: {path}')

        opts = rando_options.validate({'zora_fountain': 'adult'}, supported_only=True)
        self.assertEqual(world_openings.apply_openings(opts, read, b'GameData', b'Challenges'),
                         (b'GameData', {}, {}))


@unittest.skipUnless(NUP, 'OOT_NUP is not configured')
class NativeZoraFountainRouteTest(unittest.TestCase):
    def test_native_domain_placements_and_entrance(self):
        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import Byml, decompress, dictionaries
        from oot_rando.game.world_maps import effective_members

        nup = Nup(NUP)
        self.addCleanup(nup.stream.close)
        members = effective_members(nup)
        dictionary = dictionaries(nup)

        def actors(age, kind):
            member = f'Banc/ZoraDomain/ZoraDomain_{age}_{kind}.bcett.byml.zs'
            return Byml(decompress(nup.read(members[member]), dictionary)).root['Actors']

        def entrance(entries):
            return next(actor for actor in entries if actor.get('Dynamic', {}).get('FirstEventName')
                        == 'Dm_SY_BancChangeGo_ZoraFountain')

        def gates(entries):
            return [a for a in entries if a.get('Gyaml', '').startswith('FldObj_AirWall')
                    and a.get('Presence', {}).get('FlagName') == world_openings.ZORA_MOVED]

        child = actors('Child', 'Static')
        child_entrance = entrance(child)
        child_king = next(a for a in child if a.get('Gyaml') == 'Npc_Zora_KingZora_child')
        self.assertAlmostEqual(child_king['Translate'][2], child_entrance['Translate'][2], places=2)
        child_gate, = gates(child + actors('Child', 'Dynamic'))
        self.assertTrue(child_gate['Presence']['IsNegation'])

        for age in ('Adult', 'Adult_Alternative'):
            with self.subTest(age=age):
                adult = actors(age, 'Static')
                adult_entrance = entrance(adult)
                adult_king = next(a for a in adult if a.get('Gyaml') == 'Npc_Zora_KingZora_adult')
                self.assertGreater(abs(adult_king['Translate'][2] - adult_entrance['Translate'][2]), 3)
                self.assertEqual(adult_entrance['Dynamic']['NextBancParamNameAdult'], 'ZoraFountain_Adult')
                self.assertNotIn('Presence', adult_entrance)
                self.assertEqual(gates(adult + actors(age, 'Dynamic')), [])
