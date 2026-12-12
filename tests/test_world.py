"""The logic world shipped with the application (no Archipelago installation)."""
import _src_path  # noqa: F401  (src on sys.path)
import builtins
import unittest
from pathlib import Path
from unittest.mock import patch

from oot_rando.logic import world as world_module
from oot_rando.logic.rules import Logic
from oot_rando.logic.world import World

PACKAGE = Path(world_module.__file__).resolve().parent


class WorldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.world = World()

    def test_the_fingerprint_matches_the_membership_logic(self):
        # Installed seeds keep it (tracker accessibility) and Archipelago patches compare it.
        # Updated for 2026 remake rules: Bombchu Bowling First/Second Prize (is_child),
        # KF Shop Blue Rupee (is_child), Graveyard Dampe Race Chest event, Goron City fixes,
        # Bombchu logic gated behind Bomb Bag, and age-scoped Child/Adult Can Cut Signs.
        # Change this value on purpose only, when the logic files change.
        self.assertEqual(self.world.fingerprint(), '4472925f9786234b201b4cf65f1e9bbd4e86f9f6d2ae0f7e0fffba63f704a17e')

    def test_tables_and_regions(self):
        self.assertEqual(len(self.world.location_table), 1707)
        self.assertEqual(len(self.world.item_table), 225)
        self.assertEqual(self.world.vanilla_item('GV Chest'), 'Rupees (50)')
        self.assertEqual(self.world.location_type('GV Chest'), 'Chest')
        self.assertEqual(self.world.location_areas('GV Chest'), ('Gerudo Valley', 'Gerudo'))
        self.assertEqual(self.world.location_areas('Links Pocket'), ())
        self.assertTrue(self.world.is_progression('Progressive Hookshot'))
        self.assertFalse(self.world.is_progression('Rupees (5)'))
        names = {r['region_name'] for r in self.world.regions}
        self.assertIn('Root', names)
        self.assertFalse(any('MQ' in n for n in names))

    def test_remake_layer(self):
        self.assertEqual(world_module.REMAKE_LOCATION_RULES['Links Pocket'], 'Time_Travel')
        self.assertEqual(world_module.REMAKE_LOCATION_REGIONS['LW Near Shortcuts Grotto Chest'],
                         ('LW Near Shortcuts Grotto', 'Lost Woods'))
        self.assertTrue((PACKAGE / 'world' / 'LICENSE-archipelago-oot.txt').is_file())

    def test_redead_grottos_share_one_rule_and_gtg_toilet_takes_aps(self):
        # Ryan 12/12: the Hammer kills Redeads (Bombs stay out); the GTG chest above the
        # water room takes AP's Underwater Silver Rupee Chest rule, in the Lava Room only.
        weapons = ("has_adult_sword or can_use(Sticks) or can_use(Kokiri_Sword) or can_use(Dins_Fire)"
                   " or can_use(Megaton_Hammer)")
        events = self.world.remake['events']
        # The team's event owns the chest (remake_world.CHEST_RULE_EVENTS); OOTRR's copy matches.
        from oot_rando.game.remake_world import CHEST_RULE_EVENTS
        self.assertEqual(CHEST_RULE_EVENTS['HyruleField#5755485285664292988'], 'HF Redead Grotto Chest')
        self.assertEqual(events['HF Near Kak Grotto']['HF Redead Grotto Chest'], weapons)
        for event in ('HF Redead Grotto', 'HF Redead Grotto Near Kak Reach'):
            self.assertEqual(events['Hyrule Field'][event], f'can_open_storm_grotto and ({weapons})')
        self.assertEqual(self.world.remake['location_rules']['Kak Redead Grotto Chest'], weapons)
        regions = [r for r, e in events.items() if 'GTG Toilet Chest Reach' in e]
        self.assertEqual(regions, ['Gerudo Training Ground Lava Room'])
        self.assertNotIn('is_adult or Kokiri_Sword',
                         events['Gerudo Training Ground Lava Room']['GTG Toilet Chest Reach'])

    def test_grottos_need_no_stone_of_agony(self):
        # The remake's grottos are in plain sight (Ryan, 11/12; OOTRR's default too).
        self.assertEqual(self.world.helpers['can_open_storm_grotto'], 'can_play(Song_of_Storms)')
        self.assertEqual(self.world.helpers['can_open_bomb_grotto'], 'can_blast_or_smash')

    def test_fingerprint_is_stable_and_content_based(self):
        self.assertEqual(World().fingerprint(), self.world.fingerprint())
        self.assertIn(self.world.fingerprint()[:12], self.world.version)

    def test_logic_compiles_and_reads_only_the_package(self):
        real_open = builtins.open
        outside = []

        def guarded(file, *args, **kwargs):
            path = Path(file).resolve() if isinstance(file, (str, Path)) else None
            if path is not None and PACKAGE not in path.parents:
                outside.append(path)
            return real_open(file, *args, **kwargs)

        with patch('builtins.open', guarded), patch('io.open', guarded):
            logic = Logic(World(), {'open_forest': 'closed_deku'})
        self.assertEqual(outside, [])
        self.assertIn('LW Near Shortcuts Grotto Chest', logic.location_names())


if __name__ == '__main__':
    unittest.main()
