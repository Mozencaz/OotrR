"""Preserve a breakable's native insect alongside its shuffled reward."""

import copy
import hashlib
from collections import defaultdict

from oot_rando.formats import byml_codec as byml
from oot_rando.formats.inspect_resources import sarc
from oot_rando.game.item_forms import pack_path, resolve_components
from oot_rando.game.randomizer_categories import candidate_category
from oot_rando.patching.soul_adapter import RSDB_FILES

CATEGORIES = frozenset(('rocks', 'bushes'))
BUG = 'Animal_Insect'
DROP_ACTOR = 'Drop__DropActor'
DROP_TABLE = 'Drop__DropTable'
BUG_TYPE = 330147228
ACTOR_TYPE = 126134492


def dump(root):
    return byml.dump({'root': root, 'endian': '<', 'version': 7})


def actor_path(actor):
    return f'Pack/Actor/{actor}.pack.zs'


def actor_param(actor):
    return f'Actor/{actor}.engine__actor__ActorParam.bgyml'


def _root(pack, ref):
    return byml.load(pack[pack_path(ref)])['root']


def _params(pack, source):
    ref = resolve_components(pack, source, byml).get('DropRef')
    while isinstance(ref, str) and pack_path(ref) in pack:
        root = _root(pack, ref)
        yield ref, root
        ref = root.get('$parent')


def native_bug_tables(pack, source, drop_actor, drop_table):
    """Native insect tables for this instance, or () for a direct insect map override.

    A different explicit actor overrides the lottery. A named table (including
    'None') must match; never use another table's insect as a fallback.
    """
    if candidate_category({'Gyaml': source}) not in CATEGORIES or drop_actor not in (None, '', BUG):
        return None
    tables = []
    for _, param in _params(pack, source):
        for ref in param.get('DropTableResourceList', []):
            table = _root(pack, ref)
            if table.get('DropTableName', '') != (drop_table or ''):
                continue
            if any(row.get('Type') == BUG_TYPE
                   or row.get('DropActorName') == f'Work/Actor/{BUG}.engine__actor__ActorParam.gyml'
                   for sub in table.get('SubTableList', []) for row in _root(pack, sub).get('Items', [])):
                if ref not in tables:
                    tables.append(ref)
    return tuple(tables) if tables else (() if drop_actor == BUG and not drop_table else None)


def _subtable(pack, name, *, kind, actor=''):
    ref = f'Work/Drop/DropSubTable/{name}.game__drop__DropSubTable.gyml'
    pack[pack_path(ref)] = dump({'Items': [{
        'BadLuckValueRate': 1.0, 'DropActorName': f'Work/Actor/{actor}.engine__actor__ActorParam.gyml' if actor else '',
        'DropCreateCount': byml.U32(1), 'DropProbability': 100, 'IsReplace': True,
        'MostDepletedResource': [], 'Type': byml.U32(kind),
    }]})
    return ref


def add_reward(pack, actor, reward, tables):
    """Append a separate guaranteed subtable, like the native two-shield Like Like drop.

    Keep native drop reasons, gating and posture for the insect. Native Bug
    type uses DropGlobalParam, including its no-bottle fallback, rather than
    force-creating an insect. Remove the map override at the call site so it
    does not replace the two-subtable result.
    """
    pack = dict(pack)
    # Use actor-specific paths so independent packs never share conflicting resources.
    item = _subtable(pack, actor + '_Reward', kind=ACTOR_TYPE, actor=reward)
    if not tables:
        native = _subtable(pack, actor + '_Bug', kind=BUG_TYPE)
    refs = []
    for i, original in enumerate(tables or (None,)):
        table = _root(pack, original) if original else {'SubTableList': [native]}
        table['SubTableList'].append(item)
        ref = f'Work/Drop/DropTable/{actor}_{i}.game__drop__DropTable.gyml'
        pack[pack_path(ref)] = dump(table)
        refs.append(ref)
    drop_param = f'Component/DropParam/{actor}.game__component__DropParam.bgyml'
    # Inherit native physical drop settings, but remove their original tables
    # (including the other named variants) from the selected component.
    param = {}
    for _, root in reversed(list(_params(pack, actor))):
        param.update({k: v for k, v in root.items() if k != '$parent'})
    param.update(DropTableResourceList=refs)
    if 'BlackboardTableRef' not in param:
        raise ValueError(f'Native drop component without a blackboard: {actor}')
    pack[drop_param] = dump(param)
    settings = _root(pack, '?' + actor_param(actor))
    settings.setdefault('Components', {})['DropRef'] = '?' + drop_param
    pack[actor_param(actor)] = dump(settings)
    return pack


def apply(raw_maps, modified, new, read_raw, repeatables, world_placements):
    """Switch only insect-bearing instances that the seed actually shuffled."""
    variants = defaultdict(set)
    for record in repeatables:
        for variant in record['variants']:
            if candidate_category({'Gyaml': variant['source'] or ''}) in CATEGORIES:
                variants[variant['resource']].add(variant['index'])
    legacy_hashes = defaultdict(set)
    for record in world_placements:
        if record['category'] in CATEGORIES and record['before'] == BUG:
            for path in record['resources']:
                legacy_hashes[path].add(int(record['hash']))
    if not variants and not legacy_hashes:
        return []
    packs = {}
    documents = {}
    rows = {}
    report = []
    for path in sorted(variants.keys() | legacy_hashes.keys()):
        original = byml.load(read_raw(path))['root']['Actors']
        doc = byml.load(raw_maps[path])
        indices = variants[path] | {i for i, a in enumerate(original) if a.get('Hash') in legacy_hashes[path]}
        changed = False
        for index in sorted(indices):
            before, after = original[index], doc['root']['Actors'][index]
            dynamic = after.get('Dynamic') or {}
            reward = dynamic.get(DROP_ACTOR)
            if not reward or reward == BUG:
                continue
            source = before['Gyaml']
            src_path = actor_path(source)
            if source not in packs:
                packs[source] = sarc(modified[src_path] if src_path in modified else read_raw(src_path))
            source_dynamic = before.get('Dynamic') or {}
            tables = native_bug_tables(packs[source], source, source_dynamic.get(DROP_ACTOR),
                                       source_dynamic.get(DROP_TABLE))
            if tables is None:
                continue
            current_actor = after['Gyaml']
            suffix = hashlib.sha256(f'{current_actor}/{reward}/{tables}'.encode()).hexdigest()[:16]
            actor = 'Obj_RandoSource_Bug_' + suffix
            dest = actor_path(actor)
            if dest not in new:
                if current_actor == source:
                    clone = dict(packs[source])
                    settings = {'$parent': f'Work/Actor/{source}.engine__actor__ActorParam.gyml'}
                else:
                    clone = sarc(new[actor_path(current_actor)][0])
                    settings = _root(clone, '?' + actor_param(current_actor))
                clone[actor_param(actor)] = dump(settings)
                sarc_bytes = byml.build_sarc(add_reward(clone, actor, reward, tables))
                new[dest] = sarc_bytes, src_path
                for name in ('ActorInfo', 'GameActorInfo'):
                    resource = RSDB_FILES[name]
                    if resource not in documents:
                        documents[resource] = byml.load(modified[resource] if resource in modified
                                                        else read_raw(resource))
                        rows[name] = {r['__RowId']: r for r in documents[resource]['root']}
                    row = copy.deepcopy(rows[name][current_actor])
                    row['__RowId'] = actor
                    if name == 'ActorInfo':
                        row['InstanceHeapSize'] = max(
                            row.get('InstanceHeapSize', 0) + 0x10000,
                            len(sarc_bytes) * 2 + 0x40000,
                        )
                    documents[resource]['root'].append(row)
            after['Gyaml'] = actor
            del dynamic[DROP_ACTOR]
            report.append({'resource': path, 'index': index, 'source': source, 'actor': actor, 'reward': reward})
            changed = True
        if changed:
            raw_maps[path] = byml.dump(doc)
    for path, document in documents.items():
        document['root'].sort(key=lambda row: row['__RowId'])
        modified[path] = byml.dump(document)
    return report
