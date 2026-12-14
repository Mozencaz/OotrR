import _src_path  # noqa: F401  (src on sys.path)
import unittest

from oot_rando.formats import byml_codec as byml
from oot_rando.game.item_forms import pack_path, resolve_components


def dump(root):
    return byml.dump({'root': root, 'endian': '<', 'version': 7})


ROCK = 'Obj_LiftRock_A_03'
GRASS = 'Obj_Plant_Grass_A_01'
REWARD = 'Obj_RandoOnce_regression'
DEFAULT = 'Work/Component/DropParam/Default.game__component__DropParam.gyml'
PARAM = 'Work/Component/DropParam/Supply.game__component__DropParam.gyml'
BUG = 'Work/Drop/DropSubTable/Bug.game__drop__DropSubTable.gyml'
TABLE = 'Work/Drop/DropTable/Supply.game__drop__DropTable.gyml'
LIFT = 'Work/Drop/DropTable/Lift.game__drop__DropTable.gyml'


def fixture(source, insect=False):
    return {
        f'Actor/{source}.engine__actor__ActorParam.bgyml': dump(
            {'Components': {'DropRef': PARAM, 'AIInfoRef': 'native AI'}}),
        'Component/Blackboard/BlackboardParamTable/Drop.engine__component__BlackboardParamTable.bgyml': dump({}),
        pack_path(DEFAULT): dump({'BlackboardTableRef': 'native blackboard'}),
        pack_path(PARAM): dump({'$parent': DEFAULT, 'DropTableResourceList': [LIFT, TABLE]}),
        pack_path(TABLE): dump({'SubTableList': [BUG]}),
        pack_path(LIFT): dump({'DropReason': byml.U32(2024823843), 'NotReplaceOnUnlockCondition': True,
                               'SubTableList': [BUG]}),
        pack_path(BUG): dump({'Items': [{'DropActorName': '', 'DropProbability': 100, 'DropCreateCount': byml.U32(1),
                                        'IsReplace': True, 'Type': byml.U32(330147228 if insect else 1872319531)}]}),
    }


class NativeBugDropTests(unittest.TestCase):
    def test_native_rock_keeps_each_original_trigger_and_uses_two_independent_drops(self):
        from oot_rando.patching import bug_drops
        source = fixture(ROCK, insect=True)
        tables = bug_drops.native_bug_tables(source, ROCK, None, None)
        files = bug_drops.add_reward(source, ROCK, REWARD, tables)
        ref = resolve_components(files, ROCK, byml)['DropRef']
        param = byml.load(files[pack_path(ref)])['root']
        self.assertEqual(len(param['DropTableResourceList']), 2)
        for ref, reason in zip(param['DropTableResourceList'], [2024823843, None]):
            table = byml.load(files[pack_path(ref)])['root']
            self.assertEqual(table.get('DropReason'), reason)
            self.assertEqual(table.get('NotReplaceOnUnlockCondition'), True if reason else None)
            bug, item = [byml.load(files[pack_path(s)])['root']['Items'][0] for s in table['SubTableList']]
            self.assertEqual((bug['Type'], bug['DropCreateCount'], bug['DropProbability']), (330147228, 1, 100))
            self.assertEqual((item['DropActorName'], item['DropCreateCount'], item['DropProbability']),
                             ('Work/Actor/Obj_RandoOnce_regression.engine__actor__ActorParam.gyml', 1, 100))
        self.assertEqual(resolve_components(files, ROCK, byml)['AIInfoRef'], 'native AI')
        self.assertNotEqual(resolve_components(source, ROCK, byml)['DropRef'],
                            resolve_components(files, ROCK, byml)['DropRef'])

    def test_only_a_native_insect_is_preserved(self):
        from oot_rando.patching import bug_drops
        rock = fixture(ROCK, insect=True)
        self.assertIsNone(bug_drops.native_bug_tables(rock, ROCK, 'Obj_Rupee_Green', None))
        self.assertIsNone(bug_drops.native_bug_tables(rock, ROCK, None, 'None'))
        grass = fixture(GRASS)
        self.assertIsNone(bug_drops.native_bug_tables(grass, GRASS, None, None))
        direct = bug_drops.native_bug_tables(grass, GRASS, 'Animal_Insect', None)
        files = bug_drops.add_reward(grass, GRASS, REWARD, direct)
        param = byml.load(files[pack_path(resolve_components(files, GRASS, byml)['DropRef'])])['root']
        table, = param['DropTableResourceList']
        bug, item = byml.load(files[pack_path(table)])['root']['SubTableList']
        self.assertEqual(byml.load(files[pack_path(bug)])['root']['Items'][0]['Type'], 330147228)
        self.assertIn(REWARD, byml.load(files[pack_path(item)])['root']['Items'][0]['DropActorName'])

    def test_once_reward_does_not_restore_a_second_insect(self):
        from oot_rando.patching.repeatable_adapter import vanilla_drop_files
        source = fixture(ROCK, insect=True)
        record = {'variants': [{'source': ROCK, 'drop_actor': None, 'drop_table': None}]}
        self.assertEqual(vanilla_drop_files(record, {ROCK: source}.get), ({}, None))

    def test_map_pipeline_preserves_only_shuffled_insect_sources(self):
        from oot_rando.formats.inspect_resources import sarc
        from oot_rando.patching import bug_drops
        from oot_rando.patching.soul_adapter import RSDB_FILES

        def actor(name, ident, drop=None):
            dynamic = {'OtherParam': 42}
            if drop:
                dynamic['Drop__DropActor'] = drop
            return {'Gyaml': name, 'Hash': byml.U64(ident), 'Dynamic': dynamic}

        path = 'map'
        original = [actor(ROCK, 1), actor(GRASS, 2, 'Animal_Insect'),
                    actor(GRASS, 3, 'Animal_Insect'), actor(GRASS, 4, 'Obj_Rupee_Green')]
        raw = {path: dump({'Actors': original}),
               f'Pack/Actor/{ROCK}.pack.zs': byml.build_sarc(fixture(ROCK, insect=True)),
               f'Pack/Actor/{GRASS}.pack.zs': byml.build_sarc(fixture(GRASS))}
        for name in ('ActorInfo', 'GameActorInfo'):
            raw[RSDB_FILES[name]] = dump([{'__RowId': a} for a in (ROCK, GRASS)])
        edited = [actor(ROCK, 1, REWARD), actor(GRASS, 2, 'Obj_Rupee_Blue'),
                  original[2], actor(GRASS, 4, 'Obj_Heart')]
        output, modified, new = {path: dump({'Actors': edited})}, {}, {}
        repeatables = [{'variants': [{'resource': path, 'index': 0, 'source': ROCK},
                                     {'resource': path, 'index': 3, 'source': GRASS}]}]
        legacy = [{'resources': [path], 'hash': '2', 'category': 'bushes', 'before': 'Animal_Insect'}]
        result = bug_drops.apply(output, modified, new, raw.__getitem__, repeatables, legacy)

        self.assertEqual([(r['index'], r['reward']) for r in result], [(0, REWARD), (1, 'Obj_Rupee_Blue')])
        actors = byml.load(output[path])['root']['Actors']
        self.assertEqual(actors[2:], edited[2:])
        for index, row in enumerate(result):
            alias = row['actor']
            self.assertEqual(actors[index], actor(alias, index + 1))
            self.assertIn(f'Actor/{alias}.engine__actor__ActorParam.bgyml',
                          sarc(new[f'Pack/Actor/{alias}.pack.zs'][0]))
            for name in ('ActorInfo', 'GameActorInfo'):
                self.assertIn(alias, {r['__RowId'] for r in byml.load(modified[RSDB_FILES[name]])['root']})
            sarc_len = len(new[f'Pack/Actor/{alias}.pack.zs'][0])
            actor_rows = {r['__RowId']: r for r in byml.load(modified[RSDB_FILES['ActorInfo']])['root']}
            self.assertGreaterEqual(actor_rows[alias]['InstanceHeapSize'], sarc_len * 2 + 0x40000)
