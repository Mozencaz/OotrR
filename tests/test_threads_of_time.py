"""Threads of Time dungeon tracker (patching/threads_of_time.py). NUP tests need OOT_NUP."""
import _src_path  # noqa: F401  (src on sys.path)
import os
import unittest

from oot_rando.catalog.hashing import murmur3
from oot_rando.formats import byml_codec
from oot_rando.patching import threads_of_time as tot

NUP = os.environ.get('OOT_NUP')
DEFAULTS = {'shuffle_smallkeys': 'vanilla', 'shuffle_mapcompass': 'dungeon', 'shuffle_bosskeys': 'vanilla',
            'shuffle_ganon_bosskey': 'vanilla'}


def evaluate(program, state):
    """Runs a GameData Bool program (push Bool, AND, OR, NOT) on {hash: value}."""
    stack = []
    for op in program:
        if op[0] == tot.BOOL:
            stack.append(state[op[1]])
        elif op[0] == tot.NOT:
            stack.append(not stack.pop())
        else:
            right, left = stack.pop(), stack.pop()
            stack.append(left and right if op[0] == tot.AND else left or right)
    assert len(stack) == 1
    return stack[0]


def child(layout, folder):
    return next(c for c in layout['children'] if c['folder'] == folder)


def texts(layout, folder):
    return [raw for _, raw in child(layout, folder)['lines']]


class Layout(unittest.TestCase):
    def test_number_tag_matches_the_great_fairy_price(self):
        # Vanilla bytes of Dm_FairyFountain_Din.msbt (survey 13/12).
        expected = bytes.fromhex('0e0200010016001100') + b'GreatFairy_Price1' + b'\xff\xff\x00'
        self.assertEqual(tot.number_tag('GreatFairy_Price1'), expected)

    def test_every_dungeon_has_a_panel_in_tapestry_order(self):
        layout = tot.plan(DEFAULTS)
        self.assertEqual([c['folder'] for c in layout['children']], list(tot.DUNGEONS))
        self.assertEqual(tot.challenge_ids(layout)[0], tot.PARENT)
        self.assertEqual(len(tot.challenge_ids(layout)), 14)
        self.assertEqual(child(layout, 'GerudoTrainingGround')['name'], 'Gerudo Proving Grounds')

    def test_gerudo_fortress_counts_found_keys_out_of_the_carpenters(self):
        from itertools import product
        flags = [murmur3(f) for f in tot.HIDEOUT_KEYS]
        for fortress, total in (('normal', 4), ('fast', 1)):
            layout = tot.plan(dict(DEFAULTS, gerudo_fortress=fortress))
            lines = child(layout, 'GerudoFortress')['lines']
            self.assertEqual([raw for _, raw in lines],
                             [f'Small Keys: {n}/{total} found'.encode() for n in range(total + 1)])
            for found in product((False, True), repeat=4):
                state = dict(zip(flags, found))
                shown = [raw for name, raw in lines if evaluate(layout['expressions'][name], state)]
                expected = sum(found) if total == 4 else int(any(found))
                self.assertEqual(shown, [f'Small Keys: {expected}/{total} found'.encode()], (fortress, found))
        self.assertEqual(texts(tot.plan(dict(DEFAULTS, gerudo_fortress='open')), 'GerudoFortress'),
                         [tot.TEXTS['none'].encode()])

    def test_a_temple_lists_keys_map_compass_and_boss_key(self):
        lines = texts(tot.plan(DEFAULTS), 'ForestTemple')
        self.assertEqual(len(lines), 7)
        self.assertTrue(lines[0].startswith(b'Small Keys: ') and lines[0].endswith(b'/5 found)'))
        self.assertIn(b'DungeonInfo.ForestTemple.SmallKeyNum', lines[0])
        self.assertIn(b'DungeonInfo.ForestTemple.SmallKeyTotalNum', lines[0])
        # The number tag prints nothing for a Bool (in game 13/12): two lines, the true one shown.
        self.assertEqual(lines[1:], [b'Map: 0/1', b'Map: 1/1', b'Compass: 0/1', b'Compass: 1/1',
                                     b'Boss Key: 0/1', b'Boss Key: 1/1'])
        layout = tot.plan(DEFAULTS)
        names = [name for name, _ in child(layout, 'ForestTemple')['lines']]
        self.assertEqual(names[2], 'DungeonInfo.ForestTemple.IsGetMap')
        self.assertEqual(layout['expressions'][names[1]],
                         [[tot.BOOL, murmur3('DungeonInfo.ForestTemple.IsGetMap')], [tot.NOT]])

    def test_every_step_but_complete_has_texts(self):
        texts = tot._texts(tot.plan(DEFAULTS))
        forest = texts[tot.PREFIX + 'ForestTemple']
        for step in ('NotReady', 'Ready', tot.STEP):
            self.assertIn(step, forest)
            self.assertIn(step + '_NextAction', forest)
            self.assertEqual(forest[tot.line_label(0, step)], forest[tot.line_label(0)])
        self.assertIn('NotReady', texts[tot.PARENT])

    def test_tag_names(self):
        raw = texts(tot.plan(DEFAULTS), 'ShadowTemple')[0]
        self.assertEqual(tot.tag_names(raw), ['DungeonInfo.ShadowTemple.SmallKeyNum',
                                              'DungeonInfo.ShadowTemple.SmallKeyTotalNum'])

    def test_number_style_kept_for_counts_only(self):
        from unittest import mock
        with mock.patch.object(tot, 'ITEM_LINES', 'number'):
            layout = tot.plan(DEFAULTS)
        self.assertEqual(len(child(layout, 'ForestTemple')['lines']), 4)

    def test_child_dungeons_have_no_keys_and_ganon_no_map(self):
        layout = tot.plan(DEFAULTS)
        self.assertEqual(texts(layout, 'InsideTheDekuTree'), [b'Map: 0/1', b'Map: 1/1', b'Compass: 0/1', b'Compass: 1/1'])
        self.assertEqual(texts(layout, 'GerudoTrainingGround')[0][-9:], b'/9 found)')
        self.assertEqual(len(texts(layout, 'GerudoTrainingGround')), 1)
        self.assertEqual(texts(layout, 'InsideGanonCastle')[1:], [b'Boss Key: 0/1', b'Boss Key: 1/1'])

    def test_items_out_of_play_are_hidden(self):
        layout = tot.plan(dict(DEFAULTS, shuffle_smallkeys='remove', shuffle_mapcompass='startwith',
                               shuffle_bosskeys='remove', shuffle_ganon_bosskey='remove'))
        self.assertEqual(texts(layout, 'ForestTemple'), [tot.TEXTS['none'].encode()])
        self.assertEqual(texts(layout, 'InsideTheDekuTree'), [tot.TEXTS['none'].encode()])
        self.assertEqual(texts(layout, 'InsideGanonCastle'), [tot.TEXTS['none'].encode()])
        self.assertEqual([n for n in layout['expressions'] if 'GerudoFortress' not in n], [tot.ALWAYS])

    def test_no_event_flow_is_edited(self):
        # Steps requested from DefaultBootEvent and the opening blacked out New Game (13/12).
        import inspect
        from oot_rando.randomizer import randomizer_core
        source = inspect.getsource(randomizer_core)
        block = source[source.index('# Threads of Time:'):source.index("story['threads_of_time']")]
        self.assertNotIn('bfevfl', block)
        self.assertNotIn('opening', block)
        self.assertNotIn('EventFlow', inspect.getsource(tot))

    def test_ganon_key_on_a_goal_is_still_tracked(self):
        layout = tot.plan(dict(DEFAULTS, shuffle_ganon_bosskey='medallions'))
        self.assertTrue(texts(layout, 'InsideGanonCastle')[-1].startswith(b'Boss Key: '))


def _document(root):
    return {'endian': '<', 'version': 7, 'root': root}


def _step(name, quiet=False):
    return {'Name': name, 'IsNotChangeAdventureLog': quiet, 'Participants': []}


class Tables(unittest.TestCase):
    def table(self):
        return byml_codec.dump(_document([
            {'__RowId': tot.ROW_TEMPLATE, 'Category': byml_codec.U32(1200733368), 'IsCompleteTarget': True,
             'DependFlagName': 'X', 'Steps': [_step('GetMelodySun'), _step('Complete', True)]},
            {'__RowId': 'Work/Challenge/DoorOfTime.game__challenge__Challenge.gyml',
             'Category': byml_codec.U32(tot.MAIN_CATEGORY), 'Steps': [_step('Step01')]},
        ]))

    def test_rows_added_and_game_steps_quieted(self):
        raw, report = tot.add_challenges(self.table(), tot.plan(DEFAULTS))
        rows = byml_codec.load(raw)['root']
        self.assertEqual(len(rows), 2 + 14)
        self.assertEqual(report['quieted_steps'], 2)
        self.assertTrue(all(s['IsNotChangeAdventureLog'] for r in rows[:2] for s in r['Steps']))
        parent, forest = rows[2], rows[3 + tot.DUNGEONS.index('ForestTemple')]
        self.assertEqual(parent['__RowId'], tot.row_id(tot.PARENT))
        self.assertEqual([s['Name'] for s in parent['Steps']], ['Ready', tot.STEP])
        self.assertEqual(int(parent['Category']), tot.MAIN_CATEGORY)
        self.assertNotIn('DependFlagName', parent)
        self.assertNotIn('IsListAdventureLog', parent)
        self.assertIs(forest['IsListAdventureLog'], False)
        with self.assertRaises(ValueError):
            tot.add_challenges(raw, tot.plan(DEFAULTS))

    def test_menu_holds_only_the_tracker(self):
        panel = {'ActorPos': {'X': 0.0, 'Y': 0.0}, 'CameraFovy': 20.0}
        menu = byml_codec.dump(_document({'ChallengeMenuParamArray': [
            dict(panel, ChallengeShort='Meet_DekuTree', IsSingleChallenge=True),
            dict(panel, ChallengeShort=tot.PARENT_PANEL),
            dict(panel, ChallengeShort=tot.CHILD_PANEL, IsChildChallenge=True),
        ], 'InCameraSpeed': 0.01}))
        layout = tot.plan(DEFAULTS)
        raw, report = tot.edit_menu(menu, layout)
        self.assertTrue(tot.applied(raw, layout))
        panels = byml_codec.load(raw)['root']['ChallengeMenuParamArray']
        self.assertNotIn('IsChildChallenge', panels[0])
        forest = panels[1 + tot.DUNGEONS.index('ForestTemple')]
        self.assertIs(forest['IsChildChallenge'], True)
        self.assertEqual(forest['UseNextActionContentStep'], ['NotReady', 'Ready', tot.STEP])
        self.assertEqual(len(forest['NextActionContent']), 7)
        self.assertEqual(report['removed'], ['Meet_DekuTree', tot.PARENT_PANEL, tot.CHILD_PANEL])

    def test_gamedata_step_enums_and_expressions(self):
        layout = tot.plan(DEFAULTS)
        flags = {name for c in layout['children'] for name, _ in c['lines'] if not name.startswith(tot.PREFIX)}
        bools = [{'Hash': byml_codec.U32(murmur3(name))} for name in sorted(flags)]
        ints = [{'Hash': byml_codec.U32(murmur3(f'DungeonInfo.{f}.{m}'))}
                for f in tot.RING_DUNGEONS for m in ('SmallKeyNum', 'SmallKeyTotalNum')]
        template = {'Hash': byml_codec.U32(murmur3(tot.STEP_TEMPLATE)), 'DefaultValue': byml_codec.U32(1),
                    'RawValues': ['A'], 'Values': [byml_codec.U64(1)], 'SaveFileIndex': 0, 'ResetTypeValue': 0}
        bools.append({'Hash': byml_codec.U32(murmur3(tot.MENU_OPEN)), 'DefaultValue': False})
        bools += [{'Hash': byml_codec.U32(murmur3(flag))} for flag in tot.HIDEOUT_KEYS]
        raw = byml_codec.dump(_document({'Data': {'Bool': bools, 'Int': ints, 'Enum': [template], 'BoolExp': [
            {'Hash': byml_codec.U32(1), 'ResetTypeValue': 0, 'SaveFileIndex': -1, 'Values': [[byml_codec.U64(0)]]}]}}))
        out, report = tot.add_gamedata(raw, layout)
        data = byml_codec.load(out)['root']['Data']
        enums = {int(e['Hash']): e for e in data['Enum']}
        entry = enums[murmur3(tot.step_enum(tot.PARENT))]
        self.assertEqual(entry['RawValues'], list(tot.STEP_VALUES))
        self.assertEqual([int(v) for v in entry['Values']], [murmur3(v) for v in tot.STEP_VALUES])
        # At the tracking step from the start, no event flow involved (13/12 black screen).
        self.assertEqual((entry['SaveFileIndex'], int(entry['DefaultValue'])), (-1, murmur3(tot.STEP)))
        menu = next(e for e in data['Bool'] if int(e['Hash']) == murmur3(tot.MENU_OPEN))
        self.assertIs(menu['DefaultValue'], True)
        self.assertEqual(len(data['BoolExp']), 1 + len(layout['expressions']))
        with self.assertRaises(ValueError):
            tot.add_gamedata(out, layout)

    def test_sarc_member_replaced_without_moving_the_others(self):
        from oot_rando.formats.inspect_resources import sarc
        archive = byml_codec.build_sarc({'a.bin': b'A' * 40, tot.MENU_FILE: b'old', 'z.bin': b'Z' * 9}, alignment=0x100)
        out = tot.replace_sarc_member(archive, tot.MENU_FILE, b'new menu')
        changed = [i for i, (a, b) in enumerate(zip(archive, out)) if a != b]
        self.assertTrue(all(8 <= i < 12 or 0x20 <= i < 0x20 + 3 * 16 for i in changed))   # size, one SFAT entry
        self.assertEqual(sarc(out), {'a.bin': b'A' * 40, tot.MENU_FILE: b'new menu', 'z.bin': b'Z' * 9})
        self.assertEqual(out.index(b'new menu') % 0x100, 0)


@unittest.skipUnless(NUP, 'OOT_NUP absent')
class InTheGame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from game_fixture import _open
        from oot_rando.formats.inspect_resources import decompress
        from oot_rando.patching.quest_guard import CHALLENGES
        from oot_rando.patching.soul_adapter import GAMEDATA
        nup, dic, members = _open()
        try:
            read = lambda path: decompress(nup.read(members[path]), dic)  # noqa: E731
            cls.raw = {path: read(path) for path in (CHALLENGES, GAMEDATA, tot.MENU_PACK,
                                                     'Mals/USen.Product.110.sarc.zs')}
        finally:
            nup.stream.close()
        cls.layout = tot.plan(DEFAULTS)

    def test_challenges_and_gamedata(self):
        from oot_rando.patching.quest_guard import CHALLENGES, challenge_steps
        from oot_rando.patching.soul_adapter import GAMEDATA
        raw, _ = tot.add_challenges(self.raw[CHALLENGES], self.layout)
        self.assertEqual(challenge_steps(raw)[tot.PARENT], ['Ready', tot.STEP])
        tot.add_gamedata(self.raw[GAMEDATA], self.layout)

    def test_menu_pack(self):
        from oot_rando.formats.inspect_resources import sarc
        raw, report = tot.edit_menu_pack(self.raw[tot.MENU_PACK], self.layout)
        before, after = sarc(self.raw[tot.MENU_PACK]), sarc(raw)
        self.assertEqual(set(before), set(after))
        self.assertTrue(all(before[n] == after[n] for n in before if n != tot.MENU_FILE))
        self.assertTrue(tot.applied(after[tot.MENU_FILE], self.layout))
        self.assertEqual(len(report['removed']), 20)

    def test_texts(self):
        from oot_rando.formats import msbt
        from oot_rando.formats.inspect_resources import sarc
        files = sarc(tot.add_texts(self.raw['Mals/USen.Product.110.sarc.zs'], self.layout))
        forest = msbt.load(files[tot.text_file(tot.PREFIX + 'ForestTemple')])
        self.assertEqual(forest.get('Name'), b'Forest Temple\0')
        for step in ('NotReady', 'Ready', tot.STEP):
            self.assertEqual(forest.get(tot.line_label(6, step)), b'Boss Key: 1/1\0')
            self.assertIsNotNone(forest.get(step))


if __name__ == '__main__':
    unittest.main()
