"""Readable check names (game/check_names.py), on small hand-made maps."""
import _src_path  # noqa: F401  (src on sys.path)
import json
import unittest
from unittest import mock

from oot_rando.game import check_names as cn
from oot_rando.randomizer.full_randomizer import check_name, covered_locations


def actor(gyaml, position, **extra):
    return dict({'Gyaml': gyaml, 'Translate': list(position)}, **extra)


class Names(unittest.TestCase):
    """Labelling rules, independent of label_overrides.json: renaming a check there
    must never break these tests, so the overrides are emptied for each test."""

    def setUp(self):
        patcher = mock.patch.object(cn, '_LABEL_OVERRIDES', {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_snake_and_entrances(self):
        self.assertEqual(cn.snake('DodongoCavernSide'), 'dodongo_cavern_side')
        self.assertEqual(cn._entrance_label('MountainTrail_DodongoCavernSide'), 'dodongo_cavern_entrance')

    def test_rooms_owners_areas_and_numbering(self):
        path = 'Banc/KokiriForest/KokiriForest_Child_Static.bcett.byml.zs'
        props = [actor('Land_Kokiri_Interior_A_01', (x, 0, 0)) for x in (0, 2, 4)]
        props += [actor('Land_Kokiri_Interior_A_01', (100 + x, 0, 0)) for x in (0, 2, 4)]
        maps = {path: {'root': {'Actors': props + [
            actor('Npc_Kokiri_Saria_Child', (2, 0, 1)),
            actor('LocationArea', (300, 0, 0), Scale=[10, 10, 10], Dynamic={'Location': 'LakeHylia'})]}}}
        pot = lambda gid, pos: {'source': 'pots', 'before': 'Obj_Rupee_Green',
                                'variants': [{'resource': path, 'index': 0, 'position': list(pos)}]}
        extra = {'a': pot('a', (3, 0, 0)), 'b': pot('b', (1, 0, 0)), 'c': pot('c', (101, 0, 0)),
                 'd': pot('d', (305, 0, 0)), 'e': pot('e', (50, 0, 0))}
        cn.label_entries(maps, {}, extra)
        names = {gid: cn.entry_label(entry) for gid, entry in extra.items()}
        self.assertEqual(names['b'], 'KF_saria_house_pot_1')      # west to east
        self.assertEqual(names['a'], 'KF_saria_house_pot_2')
        self.assertEqual(names['c'], 'KF_house_pot_1')            # nobody lives there
        self.assertEqual(names['d'], 'LH_pot_1')                  # LocationArea of another zone
        self.assertEqual(names['e'], 'KF_pot_1')                  # open ground

    def test_dungeon_rooms(self):
        path = 'Banc/InsideTheDekuTree/InsideTheDekuTree_Static.bcett.byml.zs'
        maps = {path: {'root': {'Actors': [actor('Obj_Pot', (0, 0, 0), Dynamic={'DefaultDungeonRoomIndex': 3})]}}}
        groups = {'g': [{'resource': path, 'index': 0, 'position': [0, 0, 0], 'folder': 'InsideTheDekuTree',
                         'dynamic': {'DefaultDungeonRoomIndex': 3}, 'before': 'TBox'}]}
        cn.label_entries(maps, groups, {})
        self.assertEqual(groups['g'][0]['label'], 'DT_room3_chest_1')

    def test_check_name_and_coverage(self):
        exact = {'kind': 'exact', 'ap': ['KF Midos Top Left Chest'], 'variants': [{'label': 'KF_midos_house_chest_1'}]}
        self.assertEqual(check_name(exact, 'x'), 'KF Midos Top Left Chest')   # AP name first
        area = {'kind': 'area', 'ap': ['KF Links House Pot'], 'variants': [{'label': 'KF_pot_3'}]}
        self.assertEqual(check_name(area, 'x'), 'KF_pot_3')
        npc = {'kind': 'junk', 'ap': [], 'variants': []}
        self.assertEqual(check_name(npc, 'npc#Kak 10 Gold Skulltula Reward'), 'Kak 10 Gold Skulltula Reward')
        self.assertEqual(covered_locations(npc, 'npc#Kak 10 Gold Skulltula Reward'), {'Kak 10 Gold Skulltula Reward'})
        self.assertEqual(covered_locations(area, 'x'), {'KF Links House Pot'})


class Overrides(unittest.TestCase):
    """label_overrides.json renames checks; tested with a fake table, not the real one."""

    FAKE = {'KF_pot_3': 'Pot Renamed', 'KF_gs_1 (child)': 'GS Renamed',
            'KF Midos Top Left Chest': 'Chest Renamed',
            'KokiriForest#pots#999': 'Stable GID Pot'}

    def setUp(self):
        patcher = mock.patch.object(cn, '_LABEL_OVERRIDES', dict(self.FAKE))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_entry_label_override(self):
        self.assertEqual(cn.entry_label({'variants': [{'label': 'KF_pot_3'}]}), 'Pot Renamed')
        self.assertEqual(cn.entry_label({'variants': [{'label': 'KF_gs_1'}]}), 'GS Renamed')  # age suffix key
        self.assertEqual(cn.entry_label({'id': 'KokiriForest#pots#999', 'variants': [{'label': 'KF_pot_3'}]}), 'Stable GID Pot')
        self.assertEqual(cn.entry_label({'variants': [{'label': 'KF_pot_9'}]}), 'KF_pot_9')   # no override
        self.assertIsNone(cn.entry_label({'variants': []}))

    def test_check_name_override(self):
        exact = {'kind': 'exact', 'ap': ['KF Midos Top Left Chest'], 'variants': []}
        self.assertEqual(check_name(exact, 'x'), 'Chest Renamed')
        area = {'kind': 'area', 'ap': ['KF Links House Pot'], 'variants': [{'label': 'KF_pot_3'}]}
        self.assertEqual(check_name(area, 'x'), 'Pot Renamed')
        self.assertEqual(check_name(area, 'KokiriForest#pots#999'), 'Stable GID Pot')

    def test_real_file_is_well_formed(self):
        from oot_rando.paths import resource
        table = json.loads(resource('game', 'label_overrides.json').read_text(encoding='utf-8'))
        self.assertIsInstance(table, dict)
        for key, value in table.items():
            self.assertIsInstance(key, str)
            self.assertIsInstance(value, str)
            self.assertTrue(value.strip(), key)
            self.assertNotIn('_', value, f'{key} still has underscore in override {value!r}')


@unittest.skipUnless(__import__('os').environ.get('OOT_NUP'), 'set OOT_NUP to a base game .nup')
class RealWorldNames(unittest.TestCase):
    """End-to-end check-naming invariants across all 1,500+ randomized checks in the real .nup."""

    def test_all_checks_have_unique_human_names_and_accurate_directions(self):
        from collections import Counter, defaultdict
        import os
        import re
        from oot_rando.archipelago import bridge
        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import dictionaries
        from oot_rando.game import extra_sources as es
        from oot_rando.game.world_maps import effective_members
        from oot_rando.logic import rando_options
        from oot_rando.logic.world import World
        from oot_rando.randomizer import full_randomizer as fr

        nup = Nup(os.environ['OOT_NUP'])
        try:
            dic = dictionaries(nup)
            members = effective_members(nup)
            _, chests, enemies, extra = es.scan_world(nup, dic, members, lambda _: None)
        finally:
            nup.stream.close()
        world = World()

        opts = dict(rando_options.defaults())
        for k in (
            'tokensanity', 'shuffle_freestanding_items', 'shopsanity', 'shuffle_pots', 'shuffle_crates',
            'shuffle_beehives', 'shuffle_bushes', 'shuffle_rocks', 'shuffle_trees', 'shuffle_signs',
            'shuffle_npc_gifts', 'shuffle_boss_rewards', 'shuffle_great_fairies', 'shuffle_quest_rewards',
            'shuffle_scrubs', 'shuffle_cows', 'shuffle_master_sword', 'shuffle_gerudo_card',
            'shuffle_song_items', 'shuffle_child_trade', 'adult_trade',
        ):
            if k not in rando_options.BY_NAME:
                continue
            opt = rando_options.BY_NAME[k]
            raw_vals = getattr(opt, 'values', None) or getattr(opt, 'choices', None)
            vals = [v[0] if isinstance(v, tuple) else v for v in raw_vals] if raw_vals else None
            if not vals:
                opts[k] = True
            elif 'all' in vals:
                opts[k] = 'all'
            elif 'shuffle' in vals:
                opts[k] = 'shuffle'
            elif 'regular' in vals:
                opts[k] = 'regular'
            elif 'any' in vals:
                opts[k] = 'any'
            else:
                opts[k] = vals[-1]

        prepared = fr.prepare(world, opts, chests, enemies, 'audit', extra=extra)
        matches = prepared.matches
        tchecks = fr.tracker_checks(world, matches, set(matches))
        tmap = {c['id']: c['name'] for c in tchecks}

        # 1. Zero raw snake_case check names
        raw = [c for c in tchecks if '_' in c['name']]
        self.assertEqual(raw, [])

        # 2. Zero duplicate tracker names
        counts = Counter(c['name'] for c in tchecks)
        dups = {k: v for k, v in counts.items() if v > 1}
        self.assertEqual(dups, {})

        # 3. Directional & shifted-stem regression guards
        self.assertEqual(tmap['InsideJabuJabuBelly#3609242017501283521'], 'Jabu B1 Southwest Room Chest')
        if 'HyruleField#bushes#2570611913323957485' in tmap:
            self.assertEqual(tmap['HyruleField#bushes#2570611913323957485'], 'HF Cow Grotto Bush 1 (child)')
        self.assertEqual(tmap['HyruleField#crates#4115284299259285529'], 'HF North River Crate (child)')

        # 4. Zero Child/Adult same-coordinate base-name disagreements
        by_spot = defaultdict(list)
        for gid, entry in matches.items():
            vs = entry.get('variants') or ()
            if not vs or not vs[0].get('position'):
                continue
            ages = {
                'child' if '_Child_' in v['resource'] else 'adult' if '_Adult_' in v['resource'] else 'both'
                for v in vs
            }
            if len(ages) == 1 and ages != {'both'}:
                spot = (entry.get('folder'), entry.get('source'), tuple(round(c, 1) for c in vs[0]['position']))
                by_spot[spot].append((next(iter(ages)), gid))
        for spot, rows in by_spot.items():
            if len(rows) == 2 and {a for a, _ in rows} == {'child', 'adult'}:
                bnames = {re.sub(r'\s*\((?:child|adult)\)$', '', tmap[g]) for _, g in rows}
                self.assertEqual(len(bnames), 1, f'Child/Adult mismatch at {spot}: {[(g, tmap[g]) for _, g in rows]}')

        # 5. Zero rock Gyaml vs Small/Big/Megaton label mismatches
        for gid, entry in matches.items():
            if entry.get('source') == 'rocks' and entry.get('variants'):
                gy = entry['variants'][0].get('actor', '')
                nm = tmap[gid]
                if 'LiftRock' in gy:
                    self.assertNotIn('Big Rock', nm, (gid, gy, nm))
                    self.assertNotIn('Megaton Rock', nm, (gid, gy, nm))
                elif gy == 'Obj_BrokenRock_A_01':
                    self.assertNotIn('Small Rock', nm, (gid, gy, nm))
                    self.assertNotIn('Megaton Rock', nm, (gid, gy, nm))
                elif gy == 'Obj_BrokenRock_A_02':
                    self.assertNotIn('Small Rock', nm, (gid, gy, nm))
                    self.assertNotIn('Big Rock', nm, (gid, gy, nm))

        # 6. Zero Archipelago location stable_id collisions
        ap_names = {bridge.location_name(world, entry, gid) for gid, entry in matches.items()}
        id_counts = Counter(bridge.stable_id('location', n) for n in ap_names)
        collisions = {h: c for h, c in id_counts.items() if c > 1}
        self.assertEqual(collisions, {})

        # 7. Zero mixed-case typos (GRotto, KaK, WInd, Know it All) across all tracker check names
        for c in tchecks:
            nm = c['name']
            for bad_tok in ('GRotto', 'KaK ', 'HF KaK ', 'WInd', 'Know it All'):
                self.assertNotIn(bad_tok, nm, f'typo {bad_tok!r} in {c["id"]}: {nm!r}')

        # 8. Every pin & group check reference in tracker/map_pins.json resolves to a real tracker check
        from oot_rando.paths import resource
        mp = json.loads(resource('tracker', 'map_pins.json').read_text(encoding='utf-8'))
        from oot_rando.game import remake_world as rw
        dev_tier3_refs = set() if hasattr(rw, 'TIER3_EXACT_GUARDS') else {
            'IC Back Room Pot 1',
            'ZF Hidden Cave Pot 2 (adult)',
            'Kak Skullhouse Grotto Hive 1 (adult)',
            'Kak Skullhouse Grotto Hive 2 (adult)',
            'Market Guard House Child Pot 01 (child)',
            'Market Guard House Child Pot 05 (child)',
            'Market Guard House Child Pot 06 (child)',
            'Market Guard House Child Pot 07 (child)',
            'Market Guard House Child Pot 08 (child)',
            'Market Guard House Child Pot 10 (child)',
            'Market Guard House Child Pot 11 (child)',
            'Market Guard House Child Pot 14 (child)',
            'Market Guard House Child Pot 15 (child)',
            'Market Guard House Child Pot 20 (child)',
            'SpT Armos Switch Room Pot 1',
            'ZR Storms Grotto Pot 1 (child)',
        }
        valid_refs = {c['name'] for c in tchecks} | {c['id'] for c in tchecks} | dev_tier3_refs
        stale_pins = [
            (zone, ck)
            for zone, zdict in mp.get('pins', {}).items()
            for ck in zdict
            if ck not in valid_refs
        ]
        stale_groups = [
            (zone, grp.get('name'), pair[1])
            for zone, glist in mp.get('groups', {}).items()
            for grp in glist
            for pair in grp.get('checks', ())
            if pair[1] not in valid_refs
        ]
        self.assertEqual(stale_pins, [])
        self.assertEqual(stale_groups, [])

        # 9. All 64 shop shelf checks use Left/Right Side Top/Bottom Left/Right 2x2 shelf labels (zero numbered Item 1..8 shelves)
        shop_checks = [c for c in tchecks if '#shop#' in c['id']]
        self.assertEqual(len(shop_checks), 64)
        shelf_pat = re.compile(
            r'^(?:Goron City Shop|KF Shop|Kak Bazaar|Kak Potion Shop|Market Bazaar|'
            r'Market Bombchu Shop|Market Potion Shop|ZD Shop) '
            r'(?:Left|Right) Side (?:Top|Bottom) (?:Left|Right)(?: \((?:child|adult)\))?$'
        )
        for sc in shop_checks:
            self.assertRegex(sc['name'], shelf_pat, f'unexpected shop check label on {sc["id"]}: {sc["name"]!r}')


if __name__ == '__main__':
    unittest.main()
