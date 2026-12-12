"""Regression tests for the playtest bug batch: logic pins, GV Waterfall PoH,
Market Guard House pots/crates, forging rupee scaling, LLR GS bonk trees,
NPC souls/languages/horses, wooden signs & mipmaps, auto-skip flags,
companion seed_actors hash export, Iron Knuckle soul model, Smithing HUD layout,
breakable container DeathReasonProcedures, and RSDB/Tag skipDropPreLoad.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import _src_path  # noqa: F401


class PlaytestBatchUnitTests(unittest.TestCase):
    def test_llr_tower_gs_and_water_rupee_logic_rules(self):
        from oot_rando.game import extra_sources
        from oot_rando.logic.rules import Logic
        from oot_rando.logic.world import World

        self.assertEqual(
            extra_sources.KNOWN_SOURCE_LOCATIONS['HyruleField#gs#2730878115209290675'],
            'LLR GS Back Wall',
        )
        self.assertEqual(
            extra_sources.KNOWN_SOURCE_LOCATIONS['GerudoValley#free#16129198288828948135'],
            'GV Waterfall Freestanding PoH',
        )
        lh_rule = next(ev for pat, _reg, ev in extra_sources.LABEL_RULES if 'LH Outside ZD Rupee' in pat)
        self.assertEqual(lh_rule, 'LH Outside ZD Rupees Reach')

        logic = Logic(World(), {})
        # LLR GS Back Wall (LLR GS Tower) must NOT be available without Boomerang or Hookshot.
        llr_rule = dict(logic.regions['Lon Lon Ranch']['locations'])['LLR GS Back Wall']
        s_child = logic.new_state({'Kokiri Sword': 1})
        s_child.tod['child'] = True
        self.assertFalse(llr_rule(s_child, s_child.counts, 'child'))
        self.assertTrue(llr_rule(s_child, {**s_child.counts, 'Boomerang': 1}, 'child'))
        s_adult = logic.new_state({'Master Sword': 1})
        s_adult.tod['adult'] = True
        self.assertFalse(llr_rule(s_adult, s_adult.counts, 'adult'))
        self.assertTrue(llr_rule(s_adult, {**s_adult.counts, 'Progressive Hookshot': 1}, 'adult'))

        # KF Underwater Rupee Reach no longer requires Silver Scale as Child.
        kf_water = dict(logic.regions['Kokiri Forest']['events'])['KF Underwater Rupee Reach']
        self.assertTrue(kf_water(s_child, s_child.counts, 'child'))

        # LH Outside ZD Rupees Reach strictly requires diving (Scale) as Child.
        lh_water = dict(logic.regions['Lake Hylia']['events'])['LH Outside ZD Rupees Reach']
        self.assertFalse(lh_water(s_child, s_child.counts, 'child'))
        self.assertTrue(lh_water(s_child, {**s_child.counts, 'Progressive Scale': 1}, 'child'))

    def test_forging_rupees_scale_with_cost_tier_and_keep_low_rupees(self):
        from oot_rando.randomizer.full_randomizer import _RUPEE_VALUES, _upgrade_forging_rupees

        base_pool = ['Rupee (1)'] * 220 + ['Rupees (5)'] * 120 + ['Rupees (20)'] * 20
        totals = {}
        for tier in ('low', 'normal', 'high'):
            opts = {
                'multi_piece_forging': True,
                'forging_cost_tier': tier,
                'forging_bag_upgrades': True,
                'forging_scales': True,
                'forging_core_items': True,
                'forging_fairy_spells': True,
                'forging_elemental_arrows': True,
            }
            out = _upgrade_forging_rupees(base_pool, opts, 'seed-rupee-budget')
            self.assertEqual(len(out), len(base_pool))
            totals[tier] = sum(_RUPEE_VALUES.get(x, 0) for x in out)
            if tier == 'low':
                # Must keep low-tier rupees in pool and not flood with Gold Rupees.
                self.assertGreater(out.count('Rupees (5)') + out.count('Rupee (1)'), 80)
                self.assertLess(out.count('Rupees (200)'), 25)
                self.assertLess(totals[tier], 7500)
        self.assertLess(totals['low'], totals['normal'])
        self.assertLess(totals['normal'], totals['high'])

    def test_gv_heart_piece_and_model_variation_fmab_frame(self):
        from oot_rando.game import check_names, item_forms

        self.assertIn('ModelVariationFmabFrame', item_forms.MODEL_KEYS)
        self.assertEqual(item_forms.WORLD_CANONICAL['Obj_GerudoValley_Heart_Piece'], 'Obj_Heart_Piece')
        self.assertEqual(check_names.FREESTANDING_KINDS['Obj_GerudoValley_Heart_Piece'], 'heart_piece')

    def test_sign_actors_remaps_and_upright_mipmaps(self):
        from oot_rando.formats.inspect_resources import decompress
        from oot_rando.game.randomizer_categories import SIGN_ACTORS
        from oot_rando.patching import ap_item, source_textures

        for actor in ('Obj_GuidePost_A_01', 'Obj_GuidePost_A_02', 'Obj_Zora_GuidePost_A_01', 'Obj_Zora_GuidePost_A_02'):
            self.assertIn(actor, SIGN_ACTORS)
        for old_tex, new_tex in (
            ('Wood_GuidePost_A_Alb', 'random_guidepost_Alb'),
            ('Zora_GuidePost_A_Alb', 'rando_zora_guide_Alb'),
        ):
            self.assertEqual(source_textures.REMAPS.get(old_tex), new_tex)
            self.assertLessEqual(len(new_tex), len(old_tex))
            raw = decompress((source_textures.ASSETS / f'{new_tex}.bntx.zstd').read_bytes(), {})
            self.assertEqual(raw[:4], b'BNTX')
            self.assertIn(new_tex.encode('ascii'), raw)

        # Verify mip 1 of random_signboard_Alb is no longer upside-down compared to mip 0.
        import texture2ddecoder
        from PIL import Image

        for fname in ('random_signboard_Alb.bntx.zstd', 'random_signboard_zora_Alb.bntx.zstd'):
            raw = decompress((source_textures.ASSETS / fname).read_bytes(), {})
            info = ap_item.bntx_info(raw)

            def decode_lv(lv):
                w, h = max(1, info['width'] >> lv), max(1, info['height'] >> lv)
                wb, hb = -(-w // 4), -(-h // 4)
                wg = -(-wb * 8 // 64)
                st = info['levels'][lv]
                lin = bytearray(wb * hb * 8)
                for y in range(hb):
                    for x in range(wb):
                        a = st + ap_item.block_address(x, y, info['gob_height'], wg, 8)
                        d = (y * wb + x) * 8
                        lin[d:d + 8] = raw[a:a + 8]
                bgra = texture2ddecoder.decode_bc1(bytes(lin), wb * 4, hb * 4)
                return Image.frombytes('RGBA', (wb * 4, hb * 4), bgra, 'raw', 'BGRA').crop((0, 0, w, h))

            m0 = decode_lv(0).resize((85, 85), Image.Resampling.LANCZOS)
            m1 = decode_lv(1).resize((85, 85), Image.Resampling.LANCZOS)
            m1_flip = m1.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

            # Focus on the banner region (left half, lower 60%) where the Triforce sits.
            def l1(a, b):
                pa, pb = a.load(), b.load()
                return sum(
                    abs(pa[x, y][c] - pb[x, y][c])
                    for y in range(32, 82)
                    for x in range(3, 44)
                    for c in range(3)
                )

            self.assertLess(l1(m0, m1), l1(m0, m1_flip), f'{fname} mip1 appears vertically flipped')

    def test_npc_souls_bombchu_mido_and_llr_horses_never_hide_cows(self):
        from oot_rando.patching import npc_soul_adapter as npc

        self.assertFalse(npc.npc_excluded('Npc_Hylia_021_Shop_Child', 'Market'))
        self.assertTrue(npc.npc_excluded('Npc_Kokiri_Mido_Child', 'KokiriForest'))
        self.assertEqual(npc.flow_tribe_of('Event/EventFlow/Npc_Kokiri_Mido_Child.bfevfl.zs'), 'Kokiri')
        self.assertEqual(npc.flow_tribe_of('Event/EventFlow/Npc_Hylia_021_Shop_Child.bfevfl.zs'), 'Hylian')
        self.assertEqual(npc.LANGUAGE_EVENT_GATES.get('Showed Mido Sword & Shield'), 'Kokiri')

        fake_maps = {
            'Banc/HyruleField/HyruleField_Child_Static.bcett.byml.zs': {
                'root': {
                    'Actors': [
                        {'Gyaml': 'Npc_Hylia_Malon_Child', 'Hash': 1},
                        {'Gyaml': 'Animal_Horse', 'Hash': 2},
                        {'Gyaml': 'Animal_Horse_For_Ingo', 'Hash': 3},
                        {'Gyaml': 'Animal_Horse_Archery', 'Hash': 4},
                        {'Gyaml': 'Animal_Cow', 'Hash': 5},
                        {'Gyaml': 'Animal_Epona_Child', 'Hash': 6},
                        {'Gyaml': 'Animal_Epona_Adult', 'Hash': 7},
                    ],
                },
            },
            'Banc/Market/Market_Child_Static.bcett.byml.zs': {
                'root': {
                    'Actors': [
                        {
                            'Gyaml': 'Npc_Hylia_021_Shop_Child',
                            'Hash': 13279196239484838949,
                            'Presence': {
                                'FlagName': 'Get_StoneOfFire_IsCompleted_Exp',
                                'IsCheckLazy': False,
                                'IsNegation': False,
                            },
                        },
                    ],
                },
            },
        }
        scanned = npc.scan_npcs(fake_maps)
        scanned_gyamls = {n['actor'] for n in scanned}
        self.assertIn('Npc_Hylia_021_Shop_Child', scanned_gyamls)
        self.assertIn('Animal_Horse', scanned_gyamls)
        self.assertIn('Animal_Horse_For_Ingo', scanned_gyamls)
        self.assertIn('Animal_Horse_Archery', scanned_gyamls)
        self.assertNotIn('Animal_Cow', scanned_gyamls)
        self.assertNotIn('Animal_Epona_Child', scanned_gyamls)
        self.assertNotIn('Animal_Epona_Adult', scanned_gyamls)

        plan = npc.plan_npc_souls('named', scanned)
        by_actor = {e['actor']: e for e in plan['edits']}
        self.assertEqual(by_actor['Animal_Horse']['soul'], 'NPC:Malon')
        self.assertEqual(by_actor['Animal_Horse_Archery']['soul'], 'NPC:Malon')
        self.assertEqual(by_actor['Animal_Horse_For_Ingo']['soul'], 'NPC:Ingo')
        self.assertEqual(by_actor['Npc_Hylia_021_Shop_Child']['soul'], 'NPC:Shopkeepers')
        self.assertEqual(
            by_actor['Npc_Hylia_021_Shop_Child']['effective_vanilla']['FlagName'],
            'Sequence_IsChildhood',
        )

    def test_seed_actors_map_exports_chest_and_freestanding_hashes(self):
        from oot_rando.longshot_v4 import build_seed_actors_map

        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp)
            spoiler = {
                'placements': [
                    {
                        'id': 'GerudoValley#1234567890123456789',
                        'actor': 'Item_Trap_Ice',
                        'item': 'Ice Trap',
                        'source': 'chest',
                    },
                    {
                        'id': 'KokiriForest#free#9876543210',
                        'actor': 'Obj_Rupee_Purple',
                        'item': 'Rupees (50)',
                        'source': 'freestanding',
                    },
                ],
            }
            (sdir / 'spoiler.json').write_text(json.dumps(spoiler), encoding='utf-8')
            amap = build_seed_actors_map(sdir)
            h_hex = f'{1234567890123456789:016x}'
            self.assertEqual(amap[h_hex]['actor'], 'Item_Trap_Ice')
            self.assertEqual(amap['1234567890123456789']['label'], 'Ice Trap')
            self.assertEqual(amap[f'{9876543210:016x}']['actor'], 'Obj_Rupee_Purple')

    def test_auto_skip_start_values_cover_llr_lh_deku_and_kokiri_tutorial(self):
        from oot_rando.patching import auto_skip_cutscenes

        vals = auto_skip_cutscenes.start_values()
        for flag in (
            'HavePlayedEvent.Dm_LonLon_0010',
            'LonLonRanch_IsVisited_Child',
            'IsVisitLocation.LonLonRanch',
            'HavePlayedEvent.Dm_LakeHrl_0000',
            'HavePlayedEvent.Dm_LakeHrl_0003',
            'HavePlayedEvent.Dm_LakeHrl_0005',
            'IsVisitLocation.LakeHylia',
            'HavePlayedEvent.Dm_Deku_0000',
            'IsVisitLocation.InsideTheDekuTree',
            'HavePlayedEvent.Dm_Kokiri_0000',
            'HavePlayedEvent.Dm_HrlCastle_0005',
            'IsVisitLocation.Market',
            'HavePlayedEvent.Dm_Kakariko_0000',
            'IsVisitLocation.KakarikoVillage',
            'KokiriForest_Kokiri_011_NaviAttentionFirstZL',
            'KokiriForest_Kokiri_011_StopInFrontOfShop_00',
            'KokiriForest_Tutorial_BasicGuide',
        ):
            self.assertIs(vals.get(flag), True, flag)

    def test_shops_require_shopkeepers_soul_and_tribal_language(self):
        from oot_rando.patching import npc_soul_adapter

        dummy_shopkeeper = [{
            'resource': 'Banc/Market/Market_Child_Static.bcett.byml.zs',
            'index': 0,
            'folder': 'Market',
            'actor': 'Npc_Hylia_021_Shop_Child',
            'hash': '12345',
            'presence': None,
        }]
        soul_plan = npc_soul_adapter.plan_npc_souls('all', dummy_shopkeeper)
        lang_plan = npc_soul_adapter.plan_languages('all')
        for loc, tribe in (
            ('KF Shop Item 1', 'Kokiri'),
            ('Market Bazaar Item 4', 'Hylian'),
            ('Market Potion Shop Item 8', 'Hylian'),
            ('Market Bombchu Shop Item 2', 'Hylian'),
            ('Kak Bazaar Item 3', 'Hylian'),
            ('Kak Potion Shop Item 5', 'Hylian'),
            ('GC Shop Item 6', 'Goron'),
            ('ZD Shop Item 7', 'Zora'),
        ):
            self.assertIn('Soul (NPC:Shopkeepers)', soul_plan['location_requirements'].get(loc, ()), loc)
            self.assertIn(f'Soul (Lang:{tribe})', lang_plan['location_requirements'].get(loc, ()), loc)

    def test_intro_saria_gated_when_skip_intro_saria_enabled(self):
        from oot_rando.patching import npc_soul_adapter

        intro_saria = [{
            'resource': npc_soul_adapter.INTRO_SARIA_MAP,
            'index': 0,
            'folder': 'KokiriForest',
            'actor': 'Npc_Kokiri_Saria_Child',
            'hash': npc_soul_adapter.INTRO_SARIA_HASH,
            'presence': None,
        }]
        kept = npc_soul_adapter.plan_npc_souls('all', intro_saria, skip_intro_saria=False)
        gated = npc_soul_adapter.plan_npc_souls('all', intro_saria, skip_intro_saria=True)
        self.assertEqual(kept['edits'], [])
        self.assertEqual(len(gated['edits']), 1)
        self.assertEqual(gated['edits'][0]['hash'], npc_soul_adapter.INTRO_SARIA_HASH)

    def test_rutos_letter_bottle_not_counted_as_usable_bottle_until_delivered(self):
        from collections import Counter
        from oot_rando.tracker.auto_tracker import (
            KING_ZORA_MOVED_BOOL_HASH,
            RUTOS_LETTER_ISGET_HASH,
            _enforce_rutos_letter_bottle_gate,
        )

        # Only Ruto's Letter held (undelivered): usable Bottle must drop to 0, Rutos Letter stays 1.
        counts = Counter({'Bottle': 1, 'Rutos Letter': 1})
        known = {'Bottle', 'Rutos Letter'}
        snap = {'bool': {RUTOS_LETTER_ISGET_HASH: True, KING_ZORA_MOVED_BOOL_HASH: False}}
        _enforce_rutos_letter_bottle_gate(counts, known, snap)
        self.assertEqual(counts['Bottle'], 0)
        self.assertEqual(counts['Rutos Letter'], 1)

        # Ruto's Letter + 1 other real bottle (total 2): usable Bottle becomes 1.
        counts2 = Counter({'Bottle': 2, 'Rutos Letter': 1})
        _enforce_rutos_letter_bottle_gate(counts2, known, snap)
        self.assertEqual(counts2['Bottle'], 1)

        # Once King Zora moved (Ruto's Letter delivered), bottle is now empty/usable (1).
        counts3 = Counter({'Bottle': 1, 'Rutos Letter': 1})
        snap_delivered = {'bool': {RUTOS_LETTER_ISGET_HASH: True, KING_ZORA_MOVED_BOOL_HASH: True}}
        _enforce_rutos_letter_bottle_gate(counts3, known, snap_delivered)
        self.assertEqual(counts3['Bottle'], 1)

    def test_market_guard_house_includes_all_reset_none_pots_and_crates(self):
        import os
        nup_path = os.environ.get('OOT_NUP')
        if not nup_path:
            self.skipTest('OOT_NUP not set')

        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import dictionaries
        from oot_rando.game.extra_sources import scan_world
        from oot_rando.game.world_maps import effective_members

        nup = Nup(nup_path)
        try:
            d, m = dictionaries(nup), effective_members(nup)
            _, _, _, extra = scan_world(nup, d, m)
        finally:
            nup.stream.close()

        gh_pots = [
            e for e in extra.values()
            if e['folder'] == 'Market' and e['source'] == 'pots' and e.get('reason') is None
            and any(abs(v['position'][0] - 12.0) < 8.0 and abs(v['position'][2] - 58.0) < 8.0
                    for v in e['variants'] if v.get('position'))
        ]
        gh_crates = [
            e for e in extra.values()
            if e['folder'] == 'Market' and e['source'] == 'crates' and e.get('reason') is None
            and any(abs(v['position'][0] - 12.0) < 8.0 and abs(v['position'][2] - 58.0) < 8.0
                    for v in e['variants'] if v.get('position'))
        ]
        self.assertGreaterEqual(len(gh_pots), 44)
        self.assertEqual(len(gh_crates), 4)

    def test_iron_knuckle_soul_registered(self):
        from oot_rando.patching import soul_models

        self.assertIn('IronKnuckle', soul_models.MESH_DONORS)
        self.assertEqual(soul_models.mesh_for_soul_item('Soul (IronKnuckle)'), 'IronKnuckle')
        self.assertTrue((soul_models.ASSETS / 'IronKnuckle.mesh.zstd').is_file())

    def test_ollama_copilot_glossary_prevents_domain_hallucinations(self):
        from oot_rando.chaos_tester import ollama_copilot

        prompt = ollama_copilot.OOTR_CHAOS_SYSTEM_PROMPT
        self.assertIn('Spiritual Stones', prompt)
        self.assertIn('Stones of Agony', prompt)
        self.assertIn('Anju', prompt)
        self.assertIn('reachable', prompt)
        self.assertIn('Small Key Ring (Forest Temple)', prompt)

    def test_forest_temple_dungeon_keyring_with_regional_souls_and_3_stone_bridge(self):
        import os
        nup_path = os.environ.get('OOT_NUP')
        if not nup_path:
            self.skipTest('OOT_NUP not set')

        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import dictionaries
        from oot_rando.game.extra_sources import scan_world
        from oot_rando.game.world_maps import effective_members
        from oot_rando.logic.world import World
        from oot_rando.patching.npc_soul_adapter import scan_npcs
        from oot_rando.randomizer import full_randomizer

        opts = {
            'accessibility': 'minimal',
            'adult_trade': 'reduced',
            'adult_trade_count': 7,
            'big_poe_count': 8,
            'big_poe_first_count': 6,
            'bridge': 'stones',
            'bridge_stones': 3,
            'key_rings': 'all',
            'shuffle_smallkeys': 'dungeon',
            'shuffle_enemy_spawns': 'regional',
            'fill_hardness': 'hard',
        }
        world = World()
        nup = Nup(nup_path)
        try:
            d, m = dictionaries(nup), effective_members(nup)
            maps, groups, enemies, extra = scan_world(nup, d, m)
            npcs = scan_npcs(maps)
        finally:
            nup.stream.close()

        for idx in range(5):
            seed_key = f'ft-keyring-regression-{idx}'
            result = full_randomizer.plan(
                world, opts, groups, enemies, seed_key, open_forest=True, extra=extra, npcs=npcs,
            )
            ring_slots = [
                p for p in result['placements']
                if p.get('item') == 'Small Key Ring (Forest Temple)'
            ]
            self.assertEqual(len(ring_slots), 1, seed_key)
            self.assertEqual(ring_slots[0].get('folder'), 'ForestTemple', ring_slots[0])

    def test_shop_shelves_gated_by_shopkeepers_and_mask_salesman_souls(self):
        from oot_rando.patching import npc_soul_adapter as npc

        self.assertEqual(npc.npc_family_of('Shop_Bombchu_001'), 'Shopkeepers')
        self.assertEqual(npc.npc_family_of('Shop_Mask_Keaton'), 'MaskSalesman')
        self.assertIsNone(npc.npc_family_of('Shop_Board_SoldOut'))

        fake_maps = {
            'Banc/Market/Market_Child_Static.bcett.byml.zs': {
                'root': {
                    'Actors': [
                        {'Gyaml': 'Shop_Bombchu_001', 'Hash': 101},
                        {'Gyaml': 'Shop_Mask_Keaton', 'Hash': 102},
                        {'Gyaml': 'Shop_Board_SoldOut', 'Hash': 103},
                    ],
                },
            },
        }
        scanned = npc.scan_npcs(fake_maps)
        self.assertEqual({n['actor'] for n in scanned}, {'Shop_Bombchu_001', 'Shop_Mask_Keaton'})
        plan = npc.plan_npc_souls('all', scanned)
        by_actor = {e['actor']: e for e in plan['edits']}
        self.assertEqual(by_actor['Shop_Bombchu_001']['soul'], 'NPC:Shopkeepers')
        self.assertEqual(by_actor['Shop_Mask_Keaton']['soul'], 'NPC:MaskSalesman')

    def test_shop_virtual_members_preserves_soul_and_language_requirements(self):
        from oot_rando.logic.rules import Logic
        from oot_rando.logic.world import World
        from oot_rando.randomizer.full_randomizer import shop_virtual_members

        world = World()
        logic = Logic(world, {})
        logic.extra_location_requirements['KF Shop Item 1'] = [
            'Soul (NPC:Shopkeepers)',
            'Soul (Lang:Kokiri)',
        ]
        entry = {'id': 'KokiriForest#shop#1', 'ap': ['KF Shop Item 1'], 'vanilla': 'Buy Deku Shield'}
        members = shop_virtual_members(entry, {entry['id']: entry}, world, logic)
        self.assertIn('Region|KF Kokiri Shop', members)
        self.assertIn('Souls|Soul (Lang:Kokiri)|Soul (NPC:Shopkeepers)', members)

        s_none = logic.new_state({})
        s_none.reached['child'].add('KF Kokiri Shop')
        self.assertFalse(all(logic.accessible(s_none, m) for m in members))
        s_one = logic.new_state({'Soul (NPC:Shopkeepers)': 1})
        s_one.reached['child'].add('KF Kokiri Shop')
        self.assertFalse(all(logic.accessible(s_one, m) for m in members))
        s_both = logic.new_state({'Soul (NPC:Shopkeepers)': 1, 'Soul (Lang:Kokiri)': 1})
        s_both.reached['child'].add('KF Kokiri Shop')
        self.assertTrue(all(logic.accessible(s_both, m) for m in members))

    def test_gold_rupees_gated_to_adult_logic(self):
        import hashlib
        from oot_rando.catalog.filler_drops import roll_synthetic_filler_item
        from oot_rando.randomizer.full_randomizer import DetRandom, _upgrade_forging_rupees

        rng = DetRandom(hashlib.sha256(b'gold-adult-gate').digest())
        for age in ('child', None):
            items = [roll_synthetic_filler_item(rng, ice_traps_enabled=False, age=age, form='world') for _ in range(10_000)]
            self.assertNotIn('Rupees (200)', items, f'age={age} unexpectedly rolled Gold Rupee')

        adult_items = [roll_synthetic_filler_item(rng, ice_traps_enabled=False, age='adult', form='world') for _ in range(10_000)]
        self.assertIn('Rupees (200)', adult_items)

        opts = {
            'multi_piece_forging': True,
            'forging_cost_tier': 'high',
            'forging_bag_upgrades': True,
            'forging_scales': True,
            'forging_core_items': True,
            'forging_fairy_spells': True,
            'forging_elemental_arrows': True,
        }
        pool = ['Rupees (5)'] * 200
        slot_ages = ['child'] * 100 + ['adult'] * 100
        upgraded = _upgrade_forging_rupees(pool, opts, 'seed-gold-age', slot_ages=slot_ages)
        self.assertNotIn('Rupees (200)', upgraded[:100])
        self.assertIn('Rupees (200)', upgraded[100:])

    def test_auto_skip_includes_kokiri_011_have_played_event_flags(self):
        from oot_rando.patching import auto_skip_cutscenes

        vals = auto_skip_cutscenes.start_values()
        for flag in (
            'HavePlayedEvent.KokiriForest_Kokiri_011_StopInFrontOfShop_00',
            'HavePlayedEvent.SubEvent_Kokiri_011_FocusOnNPC',
            'KokiriForest_Npc_Kokiri_011_Child_LockOnAttentionFlag',
            'Area_InterestDisplay_01',
        ):
            self.assertIs(vals.get(flag), True, flag)

    def test_repeatable_minor_drops_never_force_get_event_in_randomizer_core(self):
        import inspect
        from pathlib import Path
        from oot_rando.patching import item_toasts, repeatable_adapter

        sig = inspect.signature(repeatable_adapter.build_repeatable_packs)
        self.assertIn('toast_minor_on_collect', sig.parameters)
        self.assertIs(sig.parameters['toast_minor_on_collect'].default, False)
        # Ensure randomizer_core never enables toast_minor_on_collect (which forces
        # PlayGetEventManyTimes=True / MEDIUM_GET_TYPE and breaks seamless pickups &
        # full-wallet/no-magic companion toasts).
        core_src = (Path(__file__).resolve().parents[1] / 'src/oot_rando/randomizer/randomizer_core.py').read_text(encoding='utf-8')
        self.assertNotIn('toast_minor_on_collect=bool(', core_src)
        # Ensure all 24 non-bag-granting minor Rupee/Heart/Magic/Ammo first-pickup flags
        # are suppressed, while the 4 Deku Stick/Nut bag-granting flags stay unsuppressed.
        self.assertEqual(len(item_toasts.FIRST_PICKUP_SUPPRESSED_FLAGS), 24)
        for fl in (
            'HavePlayedGetEvent.Obj_Heart',
            'HavePlayedGetEvent.Obj_MagicJar_Small',
            'HavePlayedGetEvent.Obj_Rupee_Green',
            'HavePlayedGetEvent.Obj_Rupee_Blue',
            'HavePlayedGetEvent.Obj_Rupee_Red',
            'HavePlayedGetEvent.Obj_Rupee_Purple',
            'HavePlayedGetEvent.Obj_Rupee_Gold',
            'HavePlayedGetEvent.TBox_DekuSeedBundle',
            'HavePlayedGetEvent.Item_BombBundle_Small',
        ):
            self.assertIs(item_toasts.FIRST_PICKUP_SUPPRESSED_FLAGS.get(fl), True, fl)
        for bag_fl in item_toasts.UNSUPPRESSED_BAG_GRANT_FLAGS:
            self.assertNotIn(bag_fl, item_toasts.FIRST_PICKUP_SUPPRESSED_FLAGS, bag_fl)

    def test_can_cut_signs_is_aged_so_adult_sword_never_unlocks_child_signs(self):
        from oot_rando.game.extra_sources import _AGED_EVENTS
        from oot_rando.logic.rules import Logic
        from oot_rando.logic.world import World

        self.assertEqual(
            _AGED_EVENTS.get('Can Cut Signs'),
            ('Child Can Cut Signs', 'Adult Can Cut Signs'),
        )
        world = World()
        logic = Logic(world, {'open_forest': 'open', 'open_door_of_time': True})

        state_ms, _, _ = logic.sweep({}, logic.new_state({'Master Sword': 1, 'Time Travel': 1}))
        self.assertFalse(state_ms.has('Child Can Cut Signs'))
        self.assertTrue(state_ms.has('Adult Can Cut Signs'))

        state_ks, _, _ = logic.sweep({}, logic.new_state({'Kokiri Sword': 1}))
        self.assertTrue(state_ks.has('Child Can Cut Signs'))
        self.assertFalse(state_ks.has('Adult Can Cut Signs'))

    def test_breakable_drops_enables_lethal_drop_reasons_without_lifting_drops(self):
        import os
        from oot_rando.formats import byml_codec
        from oot_rando.patching import breakable_drops

        synthetic_default = {
            'endian': '<',
            'version': 7,
            'root': {
                'CellList': {
                    'AI___Data': {'$type': breakable_drops.CELL_TYPE, 'IsIgnoreThisDeathReason': True},
                    'AutoPlacementMgr___Data': {'$type': breakable_drops.CELL_TYPE, 'IsIgnoreThisDeathReason': True},
                    'Burned___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 321054246, 'IsDropItem': True},
                    'Eaten___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 3265626599},
                    'Exploded___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 321054246, 'IsDropItem': True},
                    'FallIntoAbyss___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 3265626599},
                    'Frozen___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 321054246, 'IsDropItem': True},
                    'LifeCondition___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 3265626599},
                    'LifeDepleted___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 321054246, 'IsDropItem': True},
                    'PhysicsKinematicCollision___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 321054246},
                    'PickedUp___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 321054246},
                    'SideCrushed___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 3265626599},
                    'Unequiped___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 321054246},
                    'UpperCrushed___Data': {'$type': breakable_drops.CELL_TYPE, 'DeathProcedure': 3265626599},
                },
                'TableType': breakable_drops.TABLE_TYPE,
            },
        }
        synthetic_scrub = {
            'endian': '<',
            'version': 7,
            'root': {
                '$parent': breakable_drops.DEFAULT_WORK,
                'CellList': {
                    'AI___Data': {
                        '$type': breakable_drops.CELL_TYPE,
                        'IsIgnoreThisDeathReason': False,
                        'IsRegisteredEnemyDictionary': False,
                    },
                },
            },
        }
        patched_scrub_raw = breakable_drops.patch_death_procedures(
            byml_codec.dump(synthetic_scrub),
            synthetic_default['root'],
        )
        self.assertEqual(
            breakable_drops.patch_death_procedures(patched_scrub_raw, synthetic_default['root']),
            patched_scrub_raw,
        )
        merged_pot = breakable_drops.merge_cells(
            synthetic_default['root'],
            byml_codec.load(patched_scrub_raw)['root'],
        )
        for lethal in (
            'LifeDepleted___Data',
            'Exploded___Data',
            'Burned___Data',
            'Frozen___Data',
            'AI___Data',
            'PhysicsKinematicCollision___Data',
            'SideCrushed___Data',
            'UpperCrushed___Data',
            'FallIntoAbyss___Data',
            'Eaten___Data',
        ):
            self.assertIs(merged_pot[lethal].get('IsDropItem'), True, lethal)
        for non_drop in ('PickedUp___Data', 'Unequiped___Data', 'AutoPlacementMgr___Data', 'LifeCondition___Data'):
            self.assertNotEqual(merged_pot[non_drop].get('IsDropItem'), True, non_drop)

        nup_env = os.environ.get('OOT_NUP')
        if not nup_env or not Path(nup_env).is_file():
            return

        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import decompress, dictionaries, sarc
        from oot_rando.game.item_forms import resolve_components
        from oot_rando.game.world_maps import effective_members

        nup = Nup(Path(nup_env))
        try:
            dic = dictionaries(nup)
            members = effective_members(nup)

            existing = {}
            plain_raw = {}
            crate_pack_raw = decompress(nup.read(members['Pack/Actor/Obj_BrokenBox_A_01.pack.zs']), dic)
            crate_files = dict(sarc(crate_pack_raw))
            crate_files['Actor/Obj_RandoSource_testcrate0000001.engine__actor__ActorParam.bgyml'] = byml_codec.dump({
                'endian': '<',
                'version': 7,
                'root': {
                    '$parent': 'Work/Actor/Obj_BrokenBox_A_01.engine__actor__ActorParam.gyml',
                    'Components': {},
                },
            })
            generated = {
                'Pack/Actor/Obj_RandoSource_testcrate0000001.pack.zs': (
                    byml_codec.build_sarc(crate_files),
                    'Pack/Actor/Obj_BrokenBox_A_01.pack.zs',
                ),
            }

            rep = breakable_drops.apply(
                existing,
                plain_raw,
                generated,
                lambda p: nup.read(members[p]),
                lambda p: decompress(nup.read(members[p]), dic),
            )
            self.assertIn(breakable_drops.SCRUB_BUSINESS_DEATH_PROC_PATH, plain_raw)
            self.assertIn(breakable_drops.RANDO_DEFAULT_DEATH_PROC_PATH, generated)
            self.assertIn(breakable_drops.RANDO_ALWAYS_RESPAWN_DEATH_PROC_PATH, generated)
            self.assertIn('Pack/Actor/Obj_RandoSource_testcrate0000001.pack.zs', rep['repointed_packs'])

            default_root = byml_codec.load(nup.read(members[breakable_drops.DEFAULT_DEATH_PROC_PATH]))['root']
            scrub_root = byml_codec.load(plain_raw[breakable_drops.SCRUB_BUSINESS_DEATH_PROC_PATH])['root']
            pot_cells = breakable_drops.merge_cells(default_root, scrub_root)
            self.assertIs(pot_cells['PhysicsKinematicCollision___Data'].get('IsDropItem'), True)
            self.assertIs(pot_cells['AI___Data'].get('IsDropItem'), True)
            self.assertIs(pot_cells['SideCrushed___Data'].get('IsDropItem'), True)
            self.assertNotEqual(pot_cells['PickedUp___Data'].get('IsDropItem'), True)

            patched_crate_sarc = generated['Pack/Actor/Obj_RandoSource_testcrate0000001.pack.zs'][0]
            self.assertIsNone(
                breakable_drops.patch_pack(patched_crate_sarc, pack_actor='Obj_RandoSource_testcrate0000001')[1]
            )
            patched_crate_files = sarc(patched_crate_sarc)
            comps = resolve_components(patched_crate_files, 'Obj_RandoSource_testcrate0000001', byml_codec)
            dp_doc = byml_codec.load(patched_crate_files[comps['DeathRef'][1:]])['root']
            self.assertEqual(dp_doc['DeathProcedures'], breakable_drops.RANDO_DEFAULT_WORK)
        finally:
            nup.stream.close()

    def test_rsdb_tag_skip_drop_preload_and_rank_table_prevents_dropmgr_64_slot_exhaustion(self):
        import os
        from oot_rando.formats import byml_codec
        from oot_rando.patching import rsdb_tag

        synth_doc = {
            'endian': '<',
            'version': 7,
            'root': {
                'BitTable': bytearray(b'\x05\x00\x00\x00'),
                'PathList': [
                    'Work/Actor/', 'Actor_A', '.engine__actor__ActorParam.gyml',
                    'Work/Actor/', 'Actor_B', '.engine__actor__ActorParam.gyml',
                ],
                'RankTable': b'\x01\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00',
                'TagList': ['Pot', 'Rupee', 'skipDropPreLoad'],
            },
        }
        roundtripped = byml_codec.load(byml_codec.dump(synth_doc))
        self.assertEqual(roundtripped['root']['BitTable'], b'\x05\x00\x00\x00')
        self.assertEqual(
            rsdb_tag.build_rank_table(b'\x05', 2, 3),
            b'\x01\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00',
        )

        nup_env = os.environ.get('OOT_NUP')
        if not nup_env or not Path(nup_env).is_file():
            return

        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import Byml, decompress, dictionaries, sarc
        from oot_rando.game.world_maps import effective_members
        from oot_rando.patching.soul_adapter import RSDB_FILES

        nup = Nup(Path(nup_env))
        try:
            dic = dictionaries(nup)
            members = effective_members(nup)

            vanilla_tag_raw = decompress(nup.read(members[rsdb_tag.RSDB_TAG]), dic)
            doc, tag_list, entries, keep_triples = rsdb_tag.decode_tag_table(vanilla_tag_raw)
            self.assertEqual(len(byml_codec.dump(doc)), len(vanilla_tag_raw))
            self.assertEqual(
                rsdb_tag.build_rank_table(
                    doc['root']['BitTable'],
                    len(doc['root']['PathList']) // 3,
                    len(tag_list),
                ),
                doc['root']['RankTable'],
            )
            reencoded_vanilla = rsdb_tag.encode_tag_table(doc, tag_list, entries, keep_triples=keep_triples)
            self.assertEqual(byml_codec.load(reencoded_vanilla), doc)

            actor_info_doc = byml_codec.load(decompress(nup.read(members[RSDB_FILES['ActorInfo']]), dic))
            pouch_info_doc = byml_codec.load(decompress(nup.read(members[RSDB_FILES['PouchActorInfo']]), dic))
            base_ai_row = next(r for r in actor_info_doc['root'] if r['__RowId'] == 'Obj_Pot_A_01')
            base_pouch_row = next(r for r in pouch_info_doc['root'] if r['__RowId'] == 'Obj_Rupee_Green')

            pot_pack = dict(sarc(decompress(nup.read(members['Pack/Actor/Obj_Pot_A_01.pack.zs']), dic)))
            crate_pack = dict(sarc(decompress(nup.read(members['Pack/Actor/Obj_BrokenBox_A_01.pack.zs']), dic)))
            rupee_pack = decompress(nup.read(members['Pack/Actor/Obj_Rupee_Green.pack.zs']), dic)
            heart_pack = decompress(nup.read(members['Pack/Actor/Obj_Heart.pack.zs']), dic)
            medal_pack = decompress(nup.read(members['Pack/Actor/Item_Medal_Forest.pack.zs']), dic)

            pot_clone = dict(pot_pack)
            pot_clone['Actor/Obj_RandoSource_backalleypot0001.engine__actor__ActorParam.bgyml'] = byml_codec.dump({
                'endian': '<',
                'version': 7,
                'root': {'$parent': 'Work/Actor/Obj_Pot_A_01.engine__actor__ActorParam.gyml', 'Components': {}},
            })
            crate_clone = dict(crate_pack)
            crate_clone['Actor/Obj_RandoSource_guardcrate000001.engine__actor__ActorParam.bgyml'] = byml_codec.dump({
                'endian': '<',
                'version': 7,
                'root': {'$parent': 'Work/Actor/Obj_BrokenBox_A_01.engine__actor__ActorParam.gyml', 'Components': {}},
            })

            new_files = {
                'Pack/Actor/Obj_RandoSource_backalleypot0001.pack.zs': (
                    byml_codec.build_sarc(pot_clone),
                    'Pack/Actor/Obj_Pot_A_01.pack.zs',
                ),
                'Pack/Actor/Obj_RandoSource_guardcrate000001.pack.zs': (
                    byml_codec.build_sarc(crate_clone),
                    'Pack/Actor/Obj_BrokenBox_A_01.pack.zs',
                ),
                'Pack/Actor/Item_Soul_Stalfos.pack.zs': (medal_pack, 'Pack/Actor/Item_Medal_Forest.pack.zs'),
                'Pack/Actor/Obj_Rando_Item_Soul_Stalfos.pack.zs': (medal_pack, 'Pack/Actor/Obj_Token_Gold.pack.zs'),
                'Pack/Actor/Obj_Heart_GS.pack.zs': (heart_pack, 'Pack/Actor/Obj_Token_Gold.pack.zs'),
            }
            custom_actors = [
                'Obj_RandoSource_backalleypot0001',
                'Obj_RandoSource_guardcrate000001',
                'Item_Soul_Stalfos',
                'Obj_Rando_Item_Soul_Stalfos',
                'Obj_Heart_GS',
            ]
            market_actors = []
            for idx in range(54):
                once_name = f'Obj_RandoOnce_market{idx:010d}'
                tpl = (
                    'Pack/Actor/Obj_Rando_Item_Soul_Stalfos.pack.zs'
                    if idx == 0
                    else ('Pack/Actor/Obj_Heart.pack.zs' if idx == 1 else 'Pack/Actor/Obj_Rupee_Green.pack.zs')
                )
                new_files[f'Pack/Actor/{once_name}.pack.zs'] = (rupee_pack, tpl)
                custom_actors.append(once_name)
                market_actors.append({
                    'Gyaml': 'Obj_RandoSource_backalleypot0001' if idx < 3 else 'Obj_Pot_A_01',
                    'Hash': 10000 + idx,
                    'Dynamic': {'Drop__DropActor': once_name},
                })
            for idx, chest_item in enumerate((
                'Item_Medal_Forest', 'Item_Stone_Fire', 'Item_Ocarina_Fairy', 'Item_Mask_Keaton',
                'Item_Wallet_Medium', 'Item_Bottle', 'Obj_Heart_Container', 'Dm_Item_Sheik_Harp',
                'Item_Scale_Silver', 'Item_Quiver_Medium', 'Item_BulletBag_Large', 'Item_ClaimCheck',
                'Item_MagicBean', 'Item_PoacherSaw', 'Item_Soul_Stalfos',
            )):
                market_actors.append({
                    'Gyaml': 'Obj_HrlCity_Shop_TBox_A_01',
                    'Hash': 20000 + idx,
                    'Dynamic': {'Drop__DropActor': chest_item},
                })

            for ca in custom_actors:
                row = dict(base_ai_row, __RowId=ca)
                actor_info_doc['root'].append(row)
                if not ca.startswith('Obj_RandoSource_'):
                    pouch_info_doc['root'].append(dict(base_pouch_row, __RowId=ca))

            extra_raw = {
                RSDB_FILES['ActorInfo']: byml_codec.dump(actor_info_doc),
                RSDB_FILES['PouchActorInfo']: byml_codec.dump(pouch_info_doc),
            }
            raw_maps = {
                'Banc/Market/Market_Child_Static.bcett.byml.zs': byml_codec.dump({
                    'endian': '<',
                    'version': 7,
                    'root': {'Actors': market_actors},
                }),
            }

            stats = rsdb_tag.apply(
                extra_raw,
                raw_maps,
                new_files,
                lambda p: decompress(nup.read(members[p]), dic),
            )
            self.assertGreaterEqual(stats['drop_actors_tagged'], 57)
            self.assertGreaterEqual(stats['vanilla_drop_actors_tagged'], 10)
            self.assertEqual(stats['source_actors_cloned'], 2)

            out_doc, out_tl, out_entries, _ = rsdb_tag.decode_tag_table(extra_raw[rsdb_tag.RSDB_TAG])
            out_pl = out_doc['root']['PathList']
            concat = [out_pl[3 * i] + out_pl[3 * i + 1] + out_pl[3 * i + 2] for i in range(len(out_pl) // 3)]
            self.assertEqual(concat, sorted(concat))
            self.assertEqual(
                out_doc['root']['RankTable'],
                rsdb_tag.build_rank_table(out_doc['root']['BitTable'], len(out_pl) // 3, len(out_tl)),
            )

            reserved_slots = 0
            for act in Byml(raw_maps['Banc/Market/Market_Child_Static.bcett.byml.zs']).root['Actors']:
                da = act['Dynamic']['Drop__DropActor']
                if da in rsdb_tag.SHARE_PRELOAD_ACTORS:
                    continue
                if rsdb_tag.SKIP_DROP_PRELOAD_TAG in out_entries.get(rsdb_tag.actor_triple(da), ()):
                    continue
                reserved_slots += 1
            self.assertEqual(reserved_slots, 0)

            self.assertEqual(
                out_entries[rsdb_tag.actor_triple('Obj_RandoSource_backalleypot0001')],
                entries[rsdb_tag.actor_triple('Obj_Pot_A_01')],
            )
            self.assertNotIn(
                'skipDropPreLoad',
                out_entries[rsdb_tag.actor_triple('Obj_RandoSource_backalleypot0001')],
            )
            self.assertEqual(
                out_entries[rsdb_tag.actor_triple('Obj_RandoSource_guardcrate000001')],
                entries[rsdb_tag.actor_triple('Obj_BrokenBox_A_01')],
            )
            self.assertEqual(
                out_entries[rsdb_tag.actor_triple('Obj_Rando_Item_Soul_Stalfos')],
                {'skipDropPreLoad'},
            )
            self.assertNotIn('GhostNpc', out_entries[rsdb_tag.actor_triple('Obj_RandoOnce_market0000000000')])
            self.assertEqual(
                out_entries[rsdb_tag.actor_triple('Obj_RandoOnce_market0000000001')],
                {'LifeHearingItem', 'Rupee', 'skipDropPreLoad'},
            )
            self.assertEqual(
                out_entries[rsdb_tag.actor_triple('Obj_RandoOnce_market0000000002')],
                {'Rupee', 'skipDropPreLoad'},
            )
            self.assertEqual(
                out_entries[rsdb_tag.actor_triple('Obj_Heart_GS')],
                {'LifeHearingItem', 'Rupee', 'Token_Gold', 'skipDropPreLoad'},
            )
        finally:
            nup.stream.close()


if __name__ == '__main__':
    unittest.main()
