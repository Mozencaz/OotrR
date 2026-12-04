import _src_path  # noqa: F401  (src on sys.path)
import unittest

from oot_rando.logic import rando_options
from oot_rando.patching import story_fixes as s
from oot_rando.patching.soul_adapter import murmur3


class BridgeOptionTest(unittest.TestCase):
    def test_values_supported(self):
        option = rando_options.BY_NAME['bridge']
        for value in ('vanilla', 'medallions', 'dungeons'):
            self.assertTrue(option.supported(value), value)
        self.assertFalse(option.supported('open'))
        self.assertEqual(option.default, 'vanilla')

    def test_vanilla_program_is_unchanged(self):
        medals = [[0, murmur3(n)] for n in s.BRIDGE_MEDALS] + [[3]]
        self.assertEqual(s._scene_programs()[s.BRIDGE_READY],
                         [[10, murmur3(s.BRIDGE_VANILLA)], *medals, [0, murmur3(s.BRIDGE_PLAYED)], [5], [3], [4]])

    def evaluate(self, program, held):
        stack = []
        for op, *arg in program:
            if op == 0:
                stack.append(arg[0] in held)
            elif op == 3:
                b, a = stack.pop(), stack.pop()
                stack.append(a and b)
            elif op == 4:
                b, a = stack.pop(), stack.pop()
                stack.append(a or b)
            elif op == 5:
                stack.append(not stack.pop())
            else:
                raise AssertionError(op)
        self.assertEqual(len(stack), 1)
        return stack.pop()

    def test_strict_programs(self):
        medals = {murmur3(n) for n in s.BRIDGE_ALL_MEDALS}
        stones = {murmur3(s.STONE_FLAG_PREFIX + n) for n in s.STONE_SETS['all']}
        medallions = s._bridge_program('medallions')
        self.assertTrue(self.evaluate(medallions, medals))
        self.assertFalse(self.evaluate(medallions, medals - {murmur3('IsGet.Item_Medal_Light')}))
        self.assertFalse(self.evaluate(medallions, medals | {murmur3(s.BRIDGE_PLAYED)}))
        both = s._bridge_program('dungeons')
        self.assertTrue(self.evaluate(both, medals | stones))
        self.assertFalse(self.evaluate(both, medals))
        self.assertFalse(self.evaluate(both, stones))
        with self.assertRaises(ValueError):
            s._bridge_program('open')

    def test_every_combination_and_one_shot_guard_for_each_count(self):
        from itertools import combinations
        medallions = tuple(murmur3(n) for n in s.BRIDGE_ALL_MEDALS)
        played = murmur3(s.BRIDGE_PLAYED)
        for count in range(1, 7):
            program = s._bridge_program('medallions', count)
            # Keep the largest program small and cap the operand stack at five entries.
            self.assertLessEqual(len(program), 60)
            depth = max_depth = 0
            for op, *_ in program:
                depth += {0: 1, 3: -1, 4: -1, 5: 0}[op]
                max_depth = max(max_depth, depth)
            self.assertLessEqual(max_depth, 5)
            for held_count in range(7):
                for held in combinations(medallions, held_count):
                    self.assertEqual(self.evaluate(program, set(held)), held_count >= count, (count, held))
                    self.assertFalse(self.evaluate(program, {*held, played}))

    def test_binary_round_trip_and_exact_legacy_program(self):
        from oot_rando.formats import byml_codec

        flags = {s.CHILDHOOD, s.BRIDGE_PLAYED, *s.BRIDGE_ALL_MEDALS, *s.BRIDGE_REWARDS['dungeons']}
        raw = byml_codec.dump({'version': 7, 'endian': '<', 'root': {'Data': {
            'Bool': [{'Hash': byml_codec.U32(murmur3(name))} for name in sorted(flags)],
            'BoolExp': [{'Hash': byml_codec.U32(murmur3(name))} for name in (s.WATER_GATE_STEP, s.BRIDGE_VANILLA)],
        }}})
        expected = [[0, murmur3(s.BRIDGE_ALL_MEDALS[0])]]
        for name in s.BRIDGE_ALL_MEDALS[1:]:
            expected.extend([[0, murmur3(name)], [3]])
        expected.extend([[0, murmur3(s.BRIDGE_PLAYED)], [5], [3]])
        self.assertEqual(s._bridge_program('medallions', 6), expected)
        self.assertEqual(s.scene_expressions(raw, 'medallions'), s.scene_expressions(raw, 'medallions', 6))
        self.assertEqual(s.scene_expressions(raw, 'vanilla'), s.scene_expressions(raw, 'vanilla', 3))
        self.assertEqual(s.scene_expressions(raw, 'dungeons'), s.scene_expressions(raw, 'dungeons', 3))
        for count in range(1, 7):
            result, _ = s.scene_expressions(raw, 'medallions', count)
            self.assertTrue(s.scene_expressions_applied(result, 'medallions', count))
            for other in set(range(1, 7)) - {count}:
                self.assertFalse(s.scene_expressions_applied(result, 'medallions', other))
        for invalid in (0, 7, True, None, '3'):
            with self.assertRaises(ValueError):
                s.scene_expressions(raw, 'medallions', invalid)
            with self.assertRaises(ValueError):
                rando_options.validate({'bridge': 'medallions', 'bridge_medallions': invalid}, supported_only=True)

    def test_count_round_trip_and_inactive_settings_are_not_recorded(self):
        from oot_rando.archipelago.bridge import full_options, to_ap_yaml
        from oot_rando.randomizer.randomizer_core import Settings, settings_identity

        def settings(full):
            return Settings(seed='bridge-count', randomize_chests=False, full=full)

        old = settings({'bridge': 'medallions'})
        default = settings({'bridge': 'medallions', 'bridge_medallions': 6})
        self.assertEqual(old.to_dict(), default.to_dict())
        self.assertNotIn('bridge_medallions', old.to_dict()['full'])
        self.assertEqual(settings_identity(old), settings_identity(default))

        for bridge in ('vanilla', 'dungeons'):
            ignored = settings({'bridge': bridge, 'bridge_medallions': 3})
            baseline = settings({'bridge': bridge})
            self.assertEqual(ignored.to_dict(), baseline.to_dict())
            self.assertEqual(settings_identity(ignored), settings_identity(baseline))

        custom, _ = full_options({'bridge': 'medallions', 'bridge_medallions': 3})
        self.assertEqual(rando_options.ap_settings(custom, True)['bridge_medallions'], 3)
        imported, notes = rando_options.from_ap_yaml(to_ap_yaml(custom))
        self.assertEqual((imported, notes), (custom, []))

    def test_logic_gates_the_castle(self):
        from collections import Counter
        from oot_rando.logic.rules import MEDALLIONS, STONES, Logic
        from oot_rando.logic.world import World
        world = World()
        base = ('Ocarina', 'Song of Time', 'Light Arrows', 'Hover Boots', 'Longshot', 'Progressive Hookshot', 'Bow',
                'Progressive Strength Upgrade', 'Zeldas Lullaby', 'Eponas Song', 'Suns Song', 'Sarias Song',
                'Song of Storms', 'Progressive Scale', 'Iron Boots', 'Megaton Hammer', 'Bomb Bag')

        def reaches(bridge, rewards, count=6):
            options = rando_options.validate({'bridge': bridge, 'bridge_medallions': count,
                                              'starting_age': 'adult'}, supported_only=True)
            logic = Logic(world, dict(rando_options.ap_settings(options, True), open_forest='open'))
            state, _, _ = logic.sweep({}, logic.new_state(Counter(dict.fromkeys(base + tuple(rewards), 1))))
            return 'Ganons Castle Lobby' in state.reached['adult']
        self.assertTrue(reaches('vanilla', ('Shadow Medallion', 'Spirit Medallion')))
        self.assertFalse(reaches('vanilla', ('Shadow Medallion',)))
        self.assertTrue(reaches('medallions', MEDALLIONS))
        self.assertFalse(reaches('medallions', MEDALLIONS[:5]))
        self.assertFalse(reaches('dungeons', MEDALLIONS))
        self.assertTrue(reaches('dungeons', MEDALLIONS + STONES))
        for count in range(1, 7):
            with self.subTest(count=count):
                self.assertFalse(reaches('medallions', MEDALLIONS[:count - 1], count))
                self.assertTrue(reaches('medallions', MEDALLIONS[:count], count))


if __name__ == '__main__':
    unittest.main()
