"""Threads of Time: the challenge menu becomes a dungeon item tracker.

The game's challenge menu (the tapestry of "Threads of Time") lists *panels*
(``ChallengeMenuParamArray`` of :data:`MENU_FILE`, in the boot pack): each one names a
challenge (``ChallengeShort``) and a camera spot on the tapestry. A panel is a single
challenge (``IsSingleChallenge``), a parent, or a child of the parent before it
(``IsChildChallenge``). A challenge is a row of the challenge table
(``quest_guard.CHALLENGES``: category, ordered steps) with its texts in
``ChallengeMsg/Info_<challenge>.msbt`` (``Name``, ``<step>``, ``<step>_NextAction``,
``Complete``) and its current step in the GameData Enum ``Step_<challenge>``.

A child panel can show a checklist instead of a paragraph: ``NextActionContent`` lists
Bool or BoolExp names, ``UseNextActionContentStep`` the steps that show it; line ``i``
is the text ``<step>_NextActionContent_<ii>``, shown while its name is true. A text can
print a GameData Int by name with the control tag group 2, type 1
(:func:`number_tag`; the Great Fairies print their price with it).

This module replaces the game's panels with a "Dungeons" parent and one child per
dungeon (survey 13/12, ``build/survey/tot.txt``). Each child lists what is in play:

* small keys, held and found / total (``DungeonInfo.<folder>.SmallKeyNum`` and
  ``SmallKeyTotalNum``), unless small keys are removed;
* map and compass, 0/1 or 1/1 (``IsGetMap``, ``IsGetCompass``), unless they are given
  at the start or removed;
* boss key, 0/1 or 1/1 (``IsGetBossKey``), unless removed;
* Gerudo Fortress (Thieves' Hideout): keys found out of 4 (1 with One carpenter), unless open.

The new challenges have two steps, ``Ready`` and :data:`STEP`. Their step Enum is not
saved (``SaveFileIndex`` -1) and defaults to :data:`STEP`, so they are at it from the start
with no event flow touched, and the menu's opening flag (:data:`MENU_OPEN`) defaults to true.
A first build requested the step from ``DefaultBootEvent`` (before its loading-fade wait) and
the new-game opening: New Game stayed on a black screen (13/12); a seed with neither edit
started (bisect seed C). The game's quests keep running unseen: their steps no longer change
the adventure log (``IsNotChangeAdventureLog``), so no "next objective" points to a hidden quest.

Facts on the layout (panel clones, step Enum values, a five-line limit) come from the
OOTRR randomizer's own tracker (facts only, no code). With :data:`ITEM_LINES` 'number' a
temple has four lines; 'pair' needs seven (:data:`PANEL_LINES`).
Not validated in game.
"""
import struct

from oot_rando.catalog.hashing import murmur3
from oot_rando.catalog.keys import BOSS_KEY_DUNGEONS, ENGLISH_DUNGEONS, MAP_DUNGEONS, RING_DUNGEONS
from oot_rando.formats import byml_codec

MENU_PACK = 'Pack/Bootup.Nin_Ounce_NVN2.pack.zs'
MENU_FILE = 'Game/UI/ChallengeMenu/ChallengeMenuTable/ChallengeMenuTable.game__ui__ChallengeMenuTable.bgyml'
ROW_TEMPLATE = 'Work/Challenge/SubEvent_GetMelodySun.game__challenge__Challenge.gyml'
STEP_TEMPLATE = 'Step_SubEvent_GetMelodySun'
TEXT_TEMPLATE = 'ChallengeMsg/Info_Meet_DekuTree.msbt'
PARENT_PANEL = 'DoorOfTime'
CHILD_PANEL = 'Get_StoneOfFire'
CHECKLIST_KEYS = ('NextActionContent', 'UseNextActionContentStep', 'IsDisplayGameDataFalse')
DROPPED_ROW_KEYS = ('DependFlagName', 'GameSafetySetting', 'RequestActor', 'RequestLocation',
                    'IsCompleteTarget', 'IsListAdventureLog')
MAIN_CATEGORY = 460120899
QUIET = 'IsNotChangeAdventureLog'
STEP = 'Tracking'
STEP_VALUES = ('NotReady', 'Ready', STEP, 'Complete')
# Steps that show the checklist. In game (13/12) every panel showed "MsgNotFound": its step was
# none of Ready / Tracking, likely NotReady (the Enum default not applied). Every step but
# Complete gets the texts.
SHOWN_STEPS = STEP_VALUES[:3]
STEP_MARKS = {}   # the photo of 13/12 read [N]: the panels stay on NotReady
MENU_OPEN = 'UI_IsFinishChallengeMenuOpenEvent'
PREFIX = 'RandoToT_'
PARENT = PREFIX + 'Dungeons'
ALWAYS = PREFIX + 'Always_Exp'
PANEL_LINES = 7
# 'number': one line per item, its found flag printed by the number tag ("Map: 1/1"; Ryan
# 13/12: one line that updates). Whether the tag prints a Bool is not known yet: 'pair' is the
# fallback, two lines ("Found" / "Not found") of which the menu shows the true one.
ITEM_LINES = 'pair'   # in game 13/12 the number tag printed nothing for a Bool ("Map: /1")
PARENT_PAD = 12
# Tapestry order: child dungeons, temples, then the others.
DUNGEONS = ('InsideTheDekuTree', 'DodongoCavern', 'InsideJabuJabuBelly', 'ForestTemple', 'FireTemple',
            'WaterTemple', 'ShadowTemple', 'SpiritTemple', 'BottomOfTheWell', 'IceCavern',
            'GerudoTrainingGround', 'GerudoFortress', 'InsideGanonCastle')
# Panel titles: the remake's names where they differ (map_model: Gerudo Proving Grounds).
NAMES = dict(ENGLISH_DUNGEONS, GerudoTrainingGround='Gerudo Proving Grounds', GerudoFortress='Gerudo Fortress')
# Thieves' Hideout: no key counter, one found flag per guard's key (survey 13/12).
HIDEOUT_KEYS = tuple(f'IsGet_SmallKey_GerudoFortress.SmallKey0{n}' for n in range(1, 5))
# GameData program codes (goal_conditions): push Bool, AND, OR, NOT.
BOOL, AND, OR, NOT = 0, 3, 4, 5
TEXTS = {
    'parent_name': 'Dungeons',
    'parent_text': 'The keys, maps, compasses and boss keys you have found in each dungeon.',
    'text': 'Dungeon items found in this dungeon.',
    'heading': 'Dungeon items',
    'none': 'No dungeon items to find here in this seed.',
}


def row_id(challenge):
    return f'Work/Challenge/{challenge}.game__challenge__Challenge.gyml'


def text_file(challenge):
    return f'ChallengeMsg/Info_{challenge}.msbt'


def step_enum(challenge):
    return 'Step_' + challenge


def line_label(index, step=STEP):
    return f'{step}_NextActionContent_{index:02}'


def dungeon_flag(folder, member):
    return f'DungeonInfo.{folder}.{member}'


def missing_expression(folder, member):
    return f'{PREFIX}{folder}_No{member}_Exp'


def number_tag(name):
    """MSBT control tag printing the GameData Int ``name`` (group 2, type 1)."""
    raw = name.encode('utf-8')
    params = struct.pack('<H', len(raw)) + raw + b'\xff\xff\x00'
    return b'\x0e' + struct.pack('<HHH', 2, 1, len(params)) + params


def tag_names(raw):
    """GameData names printed by the number tags of a text."""
    names, start = [], 0
    head = b'\x0e' + struct.pack('<HH', 2, 1)
    while (start := raw.find(head, start)) >= 0:
        length = struct.unpack_from('<H', raw, start + 7)[0]
        names.append(raw[start + 9:start + 9 + length].decode())
        start += 9 + length
    return names


def exactly(flags, count):
    """GameData program: exactly ``count`` of the Bool ``flags`` are true."""
    from itertools import combinations
    program = []
    for index, chosen in enumerate(combinations(range(len(flags)), count)):
        for position, flag in enumerate(flags):
            program.append([BOOL, murmur3(flag)])
            if position not in chosen:
                program.append([NOT])
            if position:
                program.append([AND])
        if index:
            program.append([OR])
    return program


def at_least_one(flags, negate=False):
    """GameData program: one of the Bool ``flags`` is true (none with ``negate``)."""
    program = []
    for position, flag in enumerate(flags):
        program.append([BOOL, murmur3(flag)])
        if position:
            program.append([OR])
    return program + [[NOT]] if negate else program


def plan(options):
    """The panels of a seed: ``{'parents': [...], 'children': [...], 'expressions': {...}}``.

    A child is ``{'id', 'folder', 'name', 'lines': [(Bool or BoolExp name, raw text)]}``."""
    options = options or {}
    keys = options.get('shuffle_smallkeys', 'vanilla') != 'remove'
    maps = options.get('shuffle_mapcompass', 'dungeon') not in ('startwith', 'remove')
    bosses = options.get('shuffle_bosskeys', 'vanilla') != 'remove'
    ganon = options.get('shuffle_ganon_bosskey', 'vanilla') not in ('remove', 'startwith')   # startwith: PR #139
    expressions = {ALWAYS: [[BOOL, murmur3(MENU_OPEN)], [BOOL, murmur3(MENU_OPEN)], [NOT], [OR]]}
    children = []
    for folder in DUNGEONS:
        lines = []
        if keys and folder in RING_DUNGEONS:
            held = number_tag(dungeon_flag(folder, 'SmallKeyNum'))
            found = number_tag(dungeon_flag(folder, 'SmallKeyTotalNum'))
            lines.append((ALWAYS, b'Small Keys: ' + held + b' held (' + found
                          + f'/{RING_DUNGEONS[folder]} found)'.encode()))
        items = []
        if maps and folder in MAP_DUNGEONS:
            items += [('Map', 'IsGetMap'), ('Compass', 'IsGetCompass')]
        if folder in BOSS_KEY_DUNGEONS and bosses or folder == 'InsideGanonCastle' and ganon:
            items.append(('Boss Key', 'IsGetBossKey'))
        for label, member in items:
            if ITEM_LINES == 'number':
                # One line that changes by itself: the found flag printed as a number (0/1, 1/1).
                lines.append((ALWAYS, f'{label}: '.encode() + number_tag(dungeon_flag(folder, member)) + b'/1'))
                continue
            missing = missing_expression(folder, member[len('IsGet'):])
            expressions[missing] = [[BOOL, murmur3(dungeon_flag(folder, member))], [NOT]]
            # Ryan 13/12: shown as one line, "0/1" until found, then "1/1".
            lines.append((missing, f'{label}: 0/1'.encode()))
            lines.append((dungeon_flag(folder, member), f'{label}: 1/1'.encode()))
        fortress = options.get('gerudo_fortress', 'normal')
        if folder == 'GerudoFortress' and fortress != 'open':
            # Ryan 13/12: in every seed, "found / carpenters" (4, or 1 with One carpenter). No
            # counter exists, so one line per count, shown while exactly that many keys are found;
            # each key counts on its own (ready for a hideout key shuffle).
            total = 1 if fortress == 'fast' else len(HIDEOUT_KEYS)
            for found in range(total + 1):
                name = f'{PREFIX}GerudoFortress_Keys{found}_Exp'
                expressions[name] = (exactly(HIDEOUT_KEYS, found) if total > 1
                                     else at_least_one(HIDEOUT_KEYS, negate=not found))
                lines.append((name, f'Small Keys: {found}/{total} found'.encode()))
        if not lines:
            lines.append((ALWAYS, TEXTS['none'].encode()))
        if len(lines) > PANEL_LINES:
            raise ValueError(f'Too many Threads of Time lines for {folder}.')
        children.append({'id': PREFIX + folder, 'folder': folder, 'name': NAMES[folder],
                         'lines': lines})
    return {'parents': [PARENT], 'children': children, 'expressions': expressions}


def challenge_ids(layout):
    return layout['parents'] + [child['id'] for child in layout['children']]


# --- Challenge table ------------------------------------------------------------------

def add_challenges(rsdb_raw, layout):
    """The challenge table with the tracker's rows, and the game's steps out of the
    adventure log. Returns (bytes, report)."""
    document = byml_codec.load(rsdb_raw)
    rows = document['root']
    ids = {row['__RowId'] for row in rows}
    if any(row_id(c) in ids for c in challenge_ids(layout)):
        raise ValueError('Threads of Time tracker already in the challenge table.')
    template = next((row for row in rows if row['__RowId'] == ROW_TEMPLATE), None)
    if template is None or not template.get('Steps'):
        raise ValueError('Threads of Time: no template challenge.')
    quieted = 0
    for row in rows:
        for step in row['Steps']:
            if type(step.get(QUIET)) is not bool:
                raise ValueError('Threads of Time: a challenge step has no adventure log mark.')
            if not step[QUIET]:
                step[QUIET] = True
                quieted += 1
    children = {child['id'] for child in layout['children']}
    for challenge in challenge_ids(layout):
        row = _clone(template)
        for key in DROPPED_ROW_KEYS:
            row.pop(key, None)
        row['__RowId'] = row_id(challenge)
        row['Category'] = type(template['Category'])(MAIN_CATEGORY)
        if challenge in children:
            row['IsListAdventureLog'] = False
        steps = []
        for name in ('Ready', STEP):
            step = _clone(template['Steps'][0])
            step['Name'] = name
            steps.append(step)
        row['Steps'] = steps
        rows.append(row)
    return byml_codec.dump(document), {'challenges': challenge_ids(layout), 'quieted_steps': quieted}


def _clone(node):
    if isinstance(node, dict):
        return {key: _clone(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_clone(value) for value in node]
    return node


# --- GameData: step Enums and checklist expressions -----------------------------------

def add_gamedata(gamedata_raw, layout):
    """GameData with a step Enum per new challenge and the checklist BoolExps.
    Returns (bytes, report)."""
    document = byml_codec.load(gamedata_raw)
    data = document['root']['Data']
    known = {int(e['Hash']) for entries in data.values() for e in entries if 'Hash' in e}
    bools = {int(e['Hash']) for e in data['Bool']}
    ints = {int(e['Hash']) for e in data['Int']}
    template = next((e for e in data['Enum'] if int(e['Hash']) == murmur3(STEP_TEMPLATE)), None)
    if template is None:
        raise ValueError('Threads of Time: no template step Enum.')
    for child in layout['children']:
        for name, text in child['lines']:
            if not name.startswith(PREFIX) and murmur3(name) not in bools:
                raise ValueError('Threads of Time: unknown GameData Bool ' + name)
            for printed in tag_names(text):
                if murmur3(printed) not in (bools if 'IsGet' in printed else ints):
                    raise ValueError('Threads of Time: unknown GameData value ' + printed)
        folder = child['folder']
        if folder in RING_DUNGEONS:
            for member in ('SmallKeyNum', 'SmallKeyTotalNum'):
                if murmur3(dungeon_flag(folder, member)) not in ints:
                    raise ValueError('Threads of Time: unknown GameData Int ' + dungeon_flag(folder, member))
    for name, program in layout['expressions'].items():
        if any(op[0] == BOOL and op[1] not in bools for op in program):
            raise ValueError('Threads of Time: unknown GameData Bool in ' + name)
    names = [step_enum(c) for c in challenge_ids(layout)] + list(layout['expressions'])
    if any(murmur3(name) in known for name in names):
        raise ValueError('Threads of Time: GameData name already in use.')
    value_type = type(template['Values'][0]) if template.get('Values') else byml_codec.U64
    for challenge in challenge_ids(layout):
        entry = _clone(template)
        entry['Hash'] = type(template['Hash'])(murmur3(step_enum(challenge)))
        entry['DefaultValue'] = type(template['DefaultValue'])(murmur3(STEP))
        if 'RawValues' in template:
            entry['RawValues'] = list(STEP_VALUES)
        entry['Values'] = [value_type(murmur3(v)) for v in STEP_VALUES]
        entry['SaveFileIndex'] = -1
        data['Enum'].append(entry)
    menu = next((e for e in data['Bool'] if int(e['Hash']) == murmur3(MENU_OPEN)), None)
    if menu is None or type(menu.get('DefaultValue')) is not bool:
        raise ValueError('Threads of Time: no menu opening flag.')
    menu['DefaultValue'] = True
    for name, program in layout['expressions'].items():
        data['BoolExp'].append({'Hash': byml_codec.U32(murmur3(name)), 'ResetTypeValue': 0, 'SaveFileIndex': -1,
                                'Values': [[byml_codec.U64(v) for v in op] for op in program]})
    return byml_codec.dump(document), {'enums': [step_enum(c) for c in challenge_ids(layout)],
                                       'expressions': list(layout['expressions'])}


# --- Menu table (boot pack) -----------------------------------------------------------

def edit_menu(menu_raw, layout):
    """The menu table with the tracker's panels only. Returns (bytes, report)."""
    document = byml_codec.load(menu_raw)
    panels = document['root']['ChallengeMenuParamArray']
    by_name = {panel.get('ChallengeShort'): panel for panel in panels}
    if PARENT in by_name:
        raise ValueError('Threads of Time tracker already in the menu.')
    if PARENT_PANEL not in by_name or CHILD_PANEL not in by_name:
        raise ValueError('Threads of Time: template panels missing.')
    removed = [panel.get('ChallengeShort') for panel in panels]
    result = []
    for parent in layout['parents']:
        panel = _clone(by_name[PARENT_PANEL])
        for key in CHECKLIST_KEYS + ('IsSingleChallenge', 'IsChildChallenge', 'Category'):
            panel.pop(key, None)
        panel['ChallengeShort'] = parent
        result.append(panel)
    for child in layout['children']:
        panel = _clone(by_name[CHILD_PANEL])
        for key in CHECKLIST_KEYS:
            panel.pop(key, None)
        panel['ChallengeShort'] = child['id']
        panel['IsChildChallenge'] = True
        panel['NextActionContent'] = [name for name, _ in child['lines']]
        panel['UseNextActionContentStep'] = list(SHOWN_STEPS)
        result.append(panel)
    panels[:] = result
    return byml_codec.dump(document), {'panels': [p['ChallengeShort'] for p in result], 'removed': removed}


def replace_sarc_member(archive, name, content):
    """SARC ``archive`` with member ``name`` replaced by ``content``, every other byte kept.

    The new content goes at the end of the data (at the original member's alignment),
    so no other member moves (the boot pack holds files with their own alignment)."""
    if archive[:4] != b'SARC':
        raise ValueError('Expected SARC')
    header = struct.unpack_from('<H', archive, 4)[0]
    count = struct.unpack_from('<H', archive, header + 6)[0]
    names = header + 12 + count * 16 + 8
    base = struct.unpack_from('<I', archive, 12)[0]
    for index in range(count):
        position = header + 12 + index * 16
        _, attr, start, end = struct.unpack_from('<IIII', archive, position)
        offset = names + (attr & 0xffffff) * 4
        if archive[offset:archive.index(b'\0', offset)].decode() != name:
            continue
        alignment = 1
        while alignment < 0x2000 and (base + start) % (alignment * 2) == 0:
            alignment *= 2
        out = bytearray(archive)
        out.extend(bytes(-len(out) % max(alignment, 8)))
        new_start = len(out) - base
        out.extend(content)
        struct.pack_into('<II', out, position + 8, new_start, new_start + len(content))
        struct.pack_into('<I', out, 8, len(out))
        return bytes(out)
    raise ValueError('SARC member missing: ' + name)


def edit_menu_pack(pack_raw, layout):
    from oot_rando.formats.inspect_resources import sarc
    files = sarc(pack_raw)
    if MENU_FILE not in files:
        raise ValueError('Threads of Time: menu table missing from the boot pack.')
    menu, report = edit_menu(files[MENU_FILE], layout)
    return replace_sarc_member(pack_raw, MENU_FILE, menu), report


def menu_growth(before_size, byte_growth):
    """Growth asked of the menu table's RESTBL entry: at least doubled (the parsed table
    needs room beyond its bytes), and the bytes it gained plus 1 KiB."""
    return max(byte_growth + 0x400, before_size)


# --- Texts ----------------------------------------------------------------------------

def _texts(layout):
    """{challenge: {label: raw}}."""
    pad = b'\n' * PARENT_PAD
    result = {}
    summary = TEXTS['parent_text'].encode()
    for parent in layout['parents']:
        labels = {'Name': TEXTS['parent_name'].encode(), 'Complete': summary + pad}
        for step in SHOWN_STEPS:
            labels[step] = summary + STEP_MARKS.get(step, b'') + pad
        result[parent] = labels
    for child in layout['children']:
        text, heading = TEXTS['text'].encode(), TEXTS['heading'].encode()
        labels = {'Name': child['name'].encode(), 'Complete': text}
        for step in SHOWN_STEPS:
            labels[step] = text + STEP_MARKS.get(step, b'')
            labels[step + '_NextAction'] = heading
            for index, (_, raw) in enumerate(child['lines']):
                labels[line_label(index, step)] = raw
        result[child['id']] = labels
    return result


def add_texts(archive_raw, layout):
    """A ``Mals`` archive with a text file per new challenge. Returns bytes."""
    from oot_rando.formats import msbt
    from oot_rando.formats.inspect_resources import sarc
    files = dict(sarc(archive_raw))
    if TEXT_TEMPLATE not in files:
        raise ValueError('Threads of Time: template text missing from a message archive.')
    for challenge, labels in _texts(layout).items():
        if text_file(challenge) in files:
            raise ValueError('Threads of Time: text already present: ' + challenge)
        message = msbt.load(files[TEXT_TEMPLATE])
        for label, raw in labels.items():
            message.put_raw(label, raw)
        files[text_file(challenge)] = msbt.dump(message)
    return byml_codec.build_sarc(files)


def applied(menu_raw, layout):
    """True when the menu table holds exactly the tracker's panels."""
    panels = byml_codec.load(menu_raw)['root']['ChallengeMenuParamArray']
    return [p.get('ChallengeShort') for p in panels] == challenge_ids(layout)
