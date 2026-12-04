"""Static and synthetic resource tests for independently priced Shopsanity shelves."""
import _src_path  # noqa: F401
import unittest
from unittest.mock import patch

from oot_rando.archipelago import bridge
from oot_rando.formats import byml_codec
from oot_rando.formats.inspect_resources import sarc
from oot_rando.game import item_forms as forms
from oot_rando.logic import rando_options
from oot_rando.patching import repeatable_adapter as adapter
from oot_rando.randomizer.verify import verify_shop_price
from test_item_forms import doc, fake_packs


class RandomShopPricesTests(unittest.TestCase):
    def test_seed_and_shelf_draw_is_stable_and_affordable(self):
        shelves = [f'shop#{i}' for i in range(150)]
        prices = {gid: forms.shop_price_for_shelf('test seed', gid) for gid in shelves}
        self.assertEqual(prices, {gid: forms.shop_price_for_shelf('test seed', gid) for gid in reversed(shelves)})
        self.assertNotEqual(prices, {gid: forms.shop_price_for_shelf('another seed', gid) for gid in shelves})
        self.assertTrue(all(1 <= p <= 99 for p in prices.values()))
        self.assertGreater(len(set(prices.values())), 20)

    def test_schema_keeps_existing_defaults_and_supports_ap_yaml(self):
        default = rando_options.validate({}, supported_only=True)
        self.assertFalse(default['random_shop_prices'])
        self.assertNotIn('random_shop_prices', rando_options.recorded(default))
        options = dict(default, random_shop_prices=True, shopsanity='2')
        self.assertEqual(rando_options.from_ap_yaml(bridge.to_ap_yaml(options)), (options, []))
        self.assertTrue(bridge.full_options({'random_shop_prices': True})[0]['random_shop_prices'])

    def test_ap_patch_preserves_the_setting_and_seed_key_only_when_enabled(self):
        import json
        from pathlib import Path
        from zipfile import ZipFile

        from oot_rando.randomizer.randomizer_core import settings_from_patch

        path = Path(__file__).resolve().parents[1] / 'apworld' / 'oot_remake.apworld'
        with ZipFile(path) as apworld:
            catalog = json.loads(apworld.read('oot_remake/catalog.json'))
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                slot = bridge.PlayerWorld(catalog, {'shopsanity': '2', 'random_shop_prices': enabled}, 'ap|slot|key')
                placements = {gid: {'item': 'Rupees (5)', 'own': True} for gid in slot.c.shuffled}
                patch = slot.patch(placements, [], 'test', 'test slot', 1, catalog['game_build'])
                self.assertEqual('random_shop_prices' in patch['options'], enabled)
                settings = settings_from_patch(patch)
                self.assertEqual(settings.full['random_shop_prices'], enabled)
                self.assertEqual(settings.archipelago['seed_key'], 'ap|slot|key')

    def test_real_builder_keeps_alias_purchases_separate_even_with_same_reward(self):
        # Minimal actor resources; only the unrelated native shop AI is substituted.
        packs = fake_packs()
        world_path = f'Actor/{forms.WORLD_TEMPLATE}.engine__actor__ActorParam.bgyml'
        shop_path = f'Actor/{forms.SHOP_TEMPLATE}.engine__actor__ActorParam.bgyml'
        packs[forms.SHOP_TEMPLATE] = {p: v for p, v in packs[forms.WORLD_TEMPLATE].items() if p != world_path}
        packs[forms.SHOP_TEMPLATE][shop_path] = packs[forms.WORLD_TEMPLATE][world_path]
        packs[forms.SHOP_TEMPLATE][adapter.SHOP_AI_MEMBER] = b'shop-ai'
        world_actor = byml_codec.load(packs[forms.WORLD_TEMPLATE][world_path])['root']
        world_actor['Components']['ActorGameDataSetting'] = 'Work/NoRespawn'
        packs[forms.WORLD_TEMPLATE][world_path] = doc(world_actor)

        standard = 'Shop_Rando_Item_BombBag_Small'
        shelves = ['Kokiri#shop#bombs#0', 'Market#shop#bombs#1']
        self.assertNotEqual(*(forms.shop_price_for_shelf('same seed', gid) for gid in shelves))
        plan = {'placements': [{'id': gid, 'after': standard, 'before': forms.SHOP_TEMPLATE,
                                'source': 'shop',
                                'patches': [{'resource': map_name, 'path': ['Actors', 1, 'Gyaml']}
                                            for map_name in ('child', 'adult')]} for gid in shelves]}
        # Scrubs are event actors, not shelves, and remain untouched.
        plan['placements'].append({'id': 'scrub', 'after': standard, 'before': 'scrub', 'source': 'scrub'})
        records = adapter.prepare_repeatables(plan, {}, shop_price_seed='same seed')
        self.assertEqual([r['id'] for r in records], shelves)
        self.assertEqual(len({r['actor'] for r in records}), len(shelves))
        self.assertTrue(all(len(r['shelves']) == 2 for r in records))

        tables = {name: [{'__RowId': forms.SHOP_TEMPLATE, 'BuyingPrice': 20},
                         {'__RowId': 'Item_BombBag_Small'}] for name in forms.RSDB_TABLES}
        # A separate standard row still retains its vanilla 10-rupee generated price.
        forms.add_rsdb_rows(tables, [standard])
        with patch.object(adapter, 'instrument_shop_ai', return_value=b'instrumented'):
            built = adapter.build_repeatable_packs(
                records, packs.get, lambda _: byml_codec.build_sarc({adapter.SHOP_EVENT_MEMBER: b'AI'}), tables)
        prices = {row['__RowId']: row.get('BuyingPrice') for row in tables['PouchActorInfo']}
        self.assertEqual(prices[forms.SHOP_TEMPLATE], 20)
        self.assertEqual(prices[standard], 10)
        for record in records:
            with self.subTest(gid=record['id']):
                actor = record['actor']
                price = forms.shop_price_for_shelf('same seed', record['id'])
                self.assertEqual(record['price'], price)
                pack = sarc(built[f'Pack/Actor/{actor}.pack.zs'][0])
                verify_shop_price(pack, actor, price, prices[actor])
                with self.assertRaisesRegex(ValueError, 'Invalid price'):
                    verify_shop_price(pack, actor, price, prices[actor] + 1)
