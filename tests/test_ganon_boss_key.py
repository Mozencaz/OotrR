"""The Ganon boss key is independent of the temple boss key mode."""
import _src_path  # noqa: F401
import json
import os
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from oot_rando.archipelago.bridge import PlayerWorld, ap_option_specs
from oot_rando.catalog.keys import GANON_BOSS_KEY, GANON_BOSS_KEY_FLAG
from oot_rando.game.tracking_metadata import key_tracking
from oot_rando.logic.rando_options import validate
from oot_rando.patching.key_adapter import start_dungeon_values, start_logic_items
from oot_rando.randomizer.randomizer_core import Settings


START = 'remove'
CHEST = 'InsideGanonCastle#17092385671602176550'
NUP = os.environ.get('OOT_NUP')


class GanonKeyOption(unittest.TestCase):
    def test_temple_and_castle_choices_are_independent(self):
        temples = validate({'shuffle_bosskeys': 'remove'}, supported_only=True)
        castle = validate({'shuffle_ganon_bosskey': START}, supported_only=True)
        self.assertNotIn(GANON_BOSS_KEY_FLAG, start_dungeon_values(temples))
        self.assertNotIn(GANON_BOSS_KEY, start_logic_items(temples))
        self.assertEqual(start_dungeon_values(castle), {GANON_BOSS_KEY_FLAG: True})
        self.assertEqual(start_logic_items(castle), {GANON_BOSS_KEY: 1})
        original = Settings('key', randomize_chests=False, full={})
        self.assertEqual(original.to_dict()['full']['shuffle_ganon_bosskey'], 'vanilla')
        spec = next(row for row in ap_option_specs() if row['name'] == 'shuffle_ganon_bosskey')
        self.assertEqual(spec['values'], ['vanilla', START])

    def test_apworld_keeps_the_chest_and_does_not_duplicate_the_key(self):
        archive = Path(__file__).resolve().parents[1] / 'apworld' / 'oot_remake.apworld'
        with ZipFile(archive) as source:
            catalog = json.loads(source.read('oot_remake/catalog.json'))
        for mode in ('vanilla', START):
            with self.subTest(mode=mode):
                opts = {'shuffle_chests': False, 'shuffle_ganon_bosskey': mode}
                player = PlayerWorld(catalog, opts, 'ganon-key-test')
                self.assertEqual(player.c.starting[GANON_BOSS_KEY], int(mode == START))
                self.assertEqual(CHEST in player.c.shuffled, mode == START)
                self.assertNotIn(GANON_BOSS_KEY, player.c.pool)
                if mode == START:
                    self.assertTrue(player.in_logic[CHEST])

    def test_tracker_knows_the_key_is_held(self):
        from oot_rando.catalog.hashing import murmur3
        metadata = {'Bool': {murmur3(GANON_BOSS_KEY_FLAG)}}
        for mode in ('vanilla', START):
            rows = key_tracking({'shuffle_ganon_bosskey': mode}, metadata)
            self.assertEqual(rows[0]['boss']['all'], mode == START)

    @unittest.skipUnless(NUP, 'OOT_NUP not set')
    def test_generate_and_replay_native_start_flag_and_repurposed_chest(self):
        from oot_rando.formats.evfl_tools import params_by_event, parse_flow
        from oot_rando.formats.inspect_nup import Nup
        from oot_rando.formats.inspect_resources import decompress, dictionaries
        from oot_rando.randomizer.randomizer_core import generate
        from oot_rando.randomizer.verify import verify

        with tempfile.TemporaryDirectory() as directory:
            seed = Path(directory) / 'seed'
            opts = {'shuffle_ganon_bosskey': START}
            generate(NUP, seed, Settings('ganon-key-test', randomize_chests=False, full=opts))
            manifest = json.loads((seed / 'manifest.json').read_text(encoding='utf-8'))
            self.assertIs(manifest['start_values'][GANON_BOSS_KEY_FLAG], True)
            spoiler = json.loads((seed / 'spoiler.json').read_text(encoding='utf-8'))
            chest = next(row for row in spoiler['placements'] if row['id'] == CHEST)
            self.assertNotEqual(chest['ap_item'], GANON_BOSS_KEY)
            self.assertNotEqual(chest['actor'], 'Item_Dungeon_BossKey')
            nup = Nup(NUP)
            try:
                opening = (seed / 'romfs/Event/EventFlow/OpeningEvent.bfevfl.zs').read_bytes()
                written = params_by_event(parse_flow(decompress(opening, dictionaries(nup))))
            finally:
                nup.stream.close()
            self.assertTrue(any(params.get('GameDataName') == GANON_BOSS_KEY_FLAG and params.get('Value') is True
                                for params in written.values() if params is not None))
            self.assertTrue(verify(NUP, seed)['beatable'])
