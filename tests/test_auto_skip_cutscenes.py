"""Unit and full-seed NUP tests for Auto-Skip All Cutscenes (``auto_skip_cutscenes``)."""
import _src_path  # noqa: F401
import os
from pathlib import Path
import tempfile
import unittest

from oot_rando.formats.evfl_tools import links_to, next_events, parse_flow
from oot_rando.formats.inspect_nup import Nup
from oot_rando.formats.inspect_resources import decompress, dictionaries
from oot_rando.game.world_maps import effective_members
from oot_rando.logic import rando_options
from oot_rando.patching import auto_skip_cutscenes
from oot_rando.patching import qol_patches
from oot_rando.patching.qol_patches import DIALOGUE_ACTIONS, EVENT_SETTINGS
from oot_rando.randomizer import randomizer_core, verify

NUP = os.environ.get('OOT_NUP')


class AutoSkipOptionIdentityTest(unittest.TestCase):
    def test_false_default_preserves_seed_identity(self):
        s_default = randomizer_core.Settings(
            'autoskip-id-test', randomize_chests=False, full=rando_options.preset('ap_defaults')
        )
        s_explicit_false = randomizer_core.Settings(
            'autoskip-id-test',
            randomize_chests=False,
            auto_skip_cutscenes=False,
            full=dict(rando_options.preset('ap_defaults'), auto_skip_cutscenes=False),
        )
        s_true = randomizer_core.Settings(
            'autoskip-id-test',
            randomize_chests=False,
            auto_skip_cutscenes=True,
            full=dict(rando_options.preset('ap_defaults'), auto_skip_cutscenes=True),
        )
        self.assertEqual(s_default.to_dict(), s_explicit_false.to_dict())
        self.assertEqual(
            randomizer_core.settings_identity(s_default),
            randomizer_core.settings_identity(s_explicit_false),
        )
        self.assertNotEqual(
            randomizer_core.settings_identity(s_default),
            randomizer_core.settings_identity(s_true),
        )


@unittest.skipUnless(NUP and Path(NUP).is_file(), 'OOT_NUP not set')
class AutoSkipCutscenesNupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nup = Nup(NUP)
        cls.addClassCleanup(cls.nup.stream.close)
        cls.d = dictionaries(cls.nup)
        cls.members = effective_members(cls.nup)
        cls.ev_raw = decompress(cls.nup.read(cls.members[EVENT_SETTINGS]), cls.d)
        cls.tl_ids = frozenset(auto_skip_cutscenes.timeline_cutscene_ids(cls.ev_raw))
        cls.mixed = auto_skip_cutscenes.mixed_quest_entry_map(cls.ev_raw)

    def _raw_flow(self, name: str) -> bytes:
        return decompress(self.nup.read(self.members[f'Event/EventFlow/{name}.bfevfl.zs']), self.d)

    def _assert_open_house(self, seed_dir, manifest):
        self.assertIs(manifest['skips']['link_house_open'], True)
        initial = manifest['start_values']
        house_flags = auto_skip_cutscenes.LINK_HOUSE_START_VALUES
        self.assertEqual({name: initial[name] for name in house_flags}, house_flags)
        self.assertNotIn('Dm_Kokiri_0050_After_Near_End', initial)
        self.assertNotIn('HavePlayedEvent.Dm_Kokiri_0060', initial)
        self.assertNotIn(qol_patches.flow_path(qol_patches.LINK_HOUSE_EXIT), manifest['files'])
        opening = seed_dir / 'romfs' / qol_patches.flow_path('OpeningEvent')
        chart = parse_flow(decompress(opening.read_bytes(), self.d)).flowchart
        marker = next(e for e in chart.events if e.name == 'RandoCollected_Event3')
        flags = {}
        seen, stack = set(), [marker]
        while stack:
            ev = stack.pop()
            if ev.name in seen:
                continue
            seen.add(ev.name)
            if ev.name.startswith('RandoStartValue_'):
                self.assertEqual(ev.data.actor_action.v.v, 'EventTriggerSetGameDataBool'
                                 if type(ev.data.params.data['Value']) is bool else 'EventTriggerSetGameDataInt')
                flags[ev.data.params.data['GameDataName']] = ev.data.params.data['Value']
            stack.extend(next_events(ev))
        self.assertEqual({name: flags[name] for name in house_flags}, house_flags)

    def test_timeline_cutscene_count_and_exclusions(self):
        self.assertEqual(len(self.tl_ids), 99)
        self.assertIn('Dm_Kokiri_0000', self.tl_ids)
        self.assertIn('Dm_Kokiri_0030', self.tl_ids)
        self.assertIn('Dm_Deku_BossIn', self.tl_ids)
        for movie_id in (
            'Dm_Kakariko_0025',
            'Dm_Kokiri_0095',
            'Dm_HrlCastle_0045',
            'Dm_LostWood_0021',
            'Dm_TimeTemple_0095',
            'Dm_TimeTemple_0115',
            'Dm_MelodyGet_Sun_01',
        ):
            self.assertIn(movie_id, self.tl_ids)
        for tl in self.tl_ids:
            self.assertFalse(tl.startswith(('Dm_Ending_', 'Dm_StaffCredit_', 'Dm_Title_')))

    def test_opening_event_bypasses_intro_and_routes_to_skip_cleanup(self):
        patched, rep = auto_skip_cutscenes.patch_flow(
            'OpeningEvent', self._raw_flow('OpeningEvent'), self.tl_ids, self.mixed
        )
        self.assertIsNotNone(rep)
        self.assertIn('Event3:Dm_Kokiri_0000', rep['timelines'])
        self.assertIn('Event5:Dm_Kokiri_0030', rep['timelines'])
        self.assertIn('Event23', rep['skip_checks'])
        self.assertNotIn('RandoAutoFadeIn_Event3', rep.get('fade_ins', []))

        chart = parse_flow(patched).flowchart
        events = {e.name: e for e in chart.events}
        self.assertEqual(events['Event3'].data.actor_action.v.v, 'EventTriggerSetGameDataBool')
        self.assertEqual(dict(events['Event3'].data.params.data)['GameDataName'], 'HavePlayedEvent.Dm_Kokiri_0000')
        self.assertEqual(events['Event5'].data.actor_action.v.v, 'EventTriggerSetGameDataBool')
        self.assertEqual(dict(events['Event5'].data.params.data)['GameDataName'], 'HavePlayedEvent.Dm_Kokiri_0030')
        self.assertEqual(events['Event5'].data.nxt.v.name, 'Event25')
        self.assertEqual(links_to(chart, events['Event23']), [])

    def test_link_house_door_keeps_native_opening_and_fade(self):
        # The real house door starts this flow. Event67 releases the physical door;
        # Event81 must yield while polling, and Event77's timeline owns the fade-in.
        name = qol_patches.LINK_HOUSE_EXIT
        original = self._raw_flow(name)
        for flow_name in (name, name + '.110'):
            patched, report = auto_skip_cutscenes.patch_flow(flow_name, original, self.tl_ids, self.mixed)
            self.assertIsNone(report)
            self.assertEqual(patched, original)
        self.assertNotIn(name, qol_patches.skip_window_candidates(self.ev_raw))
        e = {ev.name: ev for ev in parse_flow(original).flowchart.events}
        self.assertEqual(e['Event67'].data.params.data['GameDataName'], 'KokiriForest_LinkHouseDoor_Open')
        self.assertTrue(e['Event81'].data.params.data['IsWaitEnd'])
        self.assertEqual(e['Event77'].data.params.data['EventName'], 'Dm_Kokiri_0050')
        self.assertEqual(e['Event58'].data.actor_action.v.v, 'EventPlayerWarpToStarterLinkAnchor')

    def test_gerudo_valley_epona_bridge_jumps_keep_native_root_motion_animation(self):
        # Dm_GerudoValley_0010 (East->West) and Dm_GerudoValley_0020 (West->East) warp Epona
        # to the takeoff ledge and rely on root-motion Epona_jump / Epona_jump_return with no
        # destination warp; neither auto_skip_cutscenes nor + skip windows may touch them.
        candidates = qol_patches.skip_window_candidates(self.ev_raw)
        for name, expected_as in (
            ('Dm_GerudoValley_0010', 'Epona_jump'),
            ('Dm_GerudoValley_0020', 'Epona_jump_return'),
        ):
            self.assertIn(name, qol_patches.GERUDO_VALLEY_HORSE_JUMPS)
            self.assertNotIn(name, candidates)
            original = self._raw_flow(name)
            for flow_name in (name, name + '.110'):
                patched, report = auto_skip_cutscenes.patch_flow(flow_name, original, self.tl_ids, self.mixed)
                self.assertIsNone(report)
                self.assertEqual(patched, original)
            jump_events = [
                ev for ev in parse_flow(original).flowchart.events
                if getattr(getattr(ev.data, 'actor_action', None), 'v', None) is not None
                and ev.data.actor_action.v.v == 'EventPlayAS'
                and ev.data.params is not None
                and ev.data.params.data.get('ASName') == expected_as
            ]
            self.assertEqual(len(jump_events), 2)
            for ev in jump_events:
                self.assertIs(ev.data.params.data.get('IsAnimeDriven'), True)
                self.assertIs(ev.data.params.data.get('IsWaitEnd'), True)

        gv_raw = self._raw_flow('GerudoValley')
        gv_patched, gv_rep = auto_skip_cutscenes.patch_flow('GerudoValley', gv_raw, self.tl_ids, self.mixed)
        self.assertIsNone(gv_rep)
        self.assertEqual(gv_patched, gv_raw)

    def test_house_flags_drive_the_native_open_door_and_leave_the_followup_asleep(self):
        import ainb
        from oot_rando.formats.inspect_resources import Byml

        flags = auto_skip_cutscenes.LINK_HOUSE_START_VALUES
        path = 'Logic/Land_Kokiri_House_A_Prefab_5d58.logic.module.ainb'
        nodes = ainb.AINB.from_binary(self.nup.read(self.members[path])).as_dict()['Nodes']

        def plug(node, kind, name):
            return next(x for x in nodes[node]['Parameters']['Inputs'][kind] if x['Name'] == name)

        def sources(node):
            return [(s['Node Index'], s['Output Index']) for s in plug(node, 'Bool', 'BoolMulti')['Sources']]

        self.assertEqual(nodes[3]['Name'], 'ActorLogicEventDoor')
        self.assertEqual(plug(3, 'Bool', 'Logic_Delete')['Node Index'], 5)
        self.assertIn((12, 1), sources(5))
        self.assertIn((13, 0), sources(12))
        self.assertTrue(flags[plug(13, 'String', 'GameDataNameBool')['Default Value']])
        self.assertEqual(nodes[11]['Name'], 'ActorLogicSimpleActor')
        self.assertEqual(plug(11, 'Bool', 'Logic_Create')['Node Index'], 0)
        self.assertIn((1, 0), sources(0))
        self.assertTrue(flags['HavePlayedEvent.' + plug(1, 'String', 'EventName')['Default Value']])
        self.assertEqual(plug(7, 'Bool', 'EventRequestTrigger')['Node Index'], 8)
        self.assertEqual(plug(8, 'Bool', 'BoolMulti')['Node Index'], 9)
        self.assertNotIn(plug(9, 'String', 'GameDataNameBool')['Default Value'], flags)

        map_path = 'Banc/KokiriForest/KokiriForest_Child_Static.bcett.byml.zs'
        kokiri = Byml(decompress(self.nup.read(self.members[map_path]), self.d)).root
        group = next(g for g in kokiri['AiGroups'] if 'Land_Kokiri_House_A_Prefab_5d58' in g['Logic'])
        actors = {a['Hash']: a['Gyaml'] for a in kokiri['Actors']}
        self.assertEqual([actors[r['Reference']] for r in group['References']],
                         ['Obj_Kokiri_Door_A_01', 'EventRequestActor', 'Obj_Kokiri_Door_A_04'])

    def test_legacy_seed_with_auto_skip_opens_house_at_start(self):
        settings = randomizer_core.Settings('auto-skip-house-legacy', randomize_chests=False,
                                            auto_skip_cutscenes=True)
        with tempfile.TemporaryDirectory() as tmp:
            seed_dir = Path(tmp) / 'seed'
            manifest = randomizer_core.generate(NUP, seed_dir, settings)
            self._assert_open_house(seed_dir, manifest)

    def test_boss_intro_keeps_pre_battle_setup_and_runs_boss_appear_skip(self):
        for fname, tl_ev, skip_sw, skip_target in (
            ('Get_StoneOfFire', 'Event6', 'Event245', 'Event75'),
            ('SageOfFire', 'Event315', 'Event73', 'Event145'),
            ('SageOfSpirit', 'Event6', 'Event76', 'Event459'),
            ('Defeat_Ganon', 'Event34', 'Event358', 'Event666'),
        ):
            patched, rep = auto_skip_cutscenes.patch_flow(fname, self._raw_flow(fname), self.tl_ids, self.mixed)
            self.assertIn(skip_sw, rep['skip_checks'])
            chart = parse_flow(patched).flowchart
            events = {e.name: e for e in chart.events}
            self.assertEqual(links_to(chart, events[skip_sw]), [])
            # Verify skip_target (BossAppearSkip_* / BGM setup) is directly reachable after tl_ev
            seen, stack = set(), [events[tl_ev]]
            while stack:
                cur = stack.pop()
                if cur is None or cur.name in seen:
                    continue
                seen.add(cur.name)
                stack.extend(next_events(cur))
            self.assertIn(skip_target, seen)

    def test_fake_choices_resolved_without_cycles_and_interactive_choices_kept(self):
        # Zelda courtyard 4-switch Q&A loop
        patched_zelda, rep_zelda = auto_skip_cutscenes.patch_flow(
            'Dm_HrlCastle_0050', self._raw_flow('Dm_HrlCastle_0050'), self.tl_ids, self.mixed
        )
        self.assertEqual(sorted(rep_zelda['choices']), ['Event100->0', 'Event15->2', 'Event17->3', 'Event53->2'])
        z_chart = parse_flow(patched_zelda).flowchart
        for ev in z_chart.events:
            act = getattr(getattr(ev.data, 'actor_action', None), 'v', None)
            if act is not None:
                self.assertNotIn(act.v, DIALOGUE_ACTIONS)

        # Biggoron trade (Dm_DeathMtTrail_0050) strips non-choice dialogue, keeps ChoiceNumber > 0 prompt, and skips fast-forwarding
        patched_bg, rep_bg = auto_skip_cutscenes.patch_flow(
            'Dm_DeathMtTrail_0050', self._raw_flow('Dm_DeathMtTrail_0050'), self.tl_ids, self.mixed
        )
        self.assertGreater(rep_bg.get('dialogues', 0), 0)
        self.assertNotIn('fast', rep_bg)
        bg_chart = parse_flow(patched_bg).flowchart
        choice_talks = [
            ev for ev in bg_chart.events
            if getattr(getattr(ev.data, 'actor_action', None), 'v', None) is not None
            and ev.data.actor_action.v.v == 'EventTalk'
            and ev.data.params is not None
            and ev.data.params.data.get('ChoiceNumber', 0) > 0
        ]
        self.assertGreaterEqual(len(choice_talks), 1)

        # Dodongo mouth world-gimmick (Dm_DodongoCave_0020) keeps EventRequestActor timings untouched
        raw_dc = self._raw_flow('Dm_DodongoCave_0020')
        patched_dc, rep_dc = auto_skip_cutscenes.patch_flow('Dm_DodongoCave_0020', raw_dc, self.tl_ids, self.mixed)
        self.assertIsNone(rep_dc)
        self.assertEqual(patched_dc, raw_dc)

        # Saria ladder (Dm_Kokiri_0060) strips all dialogue AND fast-forwards waits/cameras
        patched_saria, rep_saria = auto_skip_cutscenes.patch_flow(
            'Dm_Kokiri_0060', self._raw_flow('Dm_Kokiri_0060'), self.tl_ids, self.mixed
        )
        self.assertGreater(rep_saria.get('dialogues', 0), 0)
        self.assertGreater(rep_saria.get('fast', 0), 0)
        s_chart = parse_flow(patched_saria).flowchart
        for ev in s_chart.events:
            act = getattr(getattr(ev.data, 'actor_action', None), 'v', None)
            if act is not None:
                self.assertNotIn(act.v, DIALOGUE_ACTIONS)

    def test_king_zora_scoot_warps_to_anchor_action2_instead_of_staying_in_place(self):
        patched_kz, rep_kz = auto_skip_cutscenes.patch_flow(
            'Dm_Zora_0010', self._raw_flow('Dm_Zora_0010'), self.tl_ids, self.mixed
        )
        self.assertGreater(rep_kz.get('fast', 0), 0)
        kz_chart = parse_flow(patched_kz).flowchart
        ev67 = next(ev for ev in kz_chart.events if ev.name == 'Event67')
        self.assertEqual(ev67.data.actor.v.identifier.name, 'Npc_Zora_KingZora_child')
        self.assertEqual(ev67.data.actor_action.v.v, 'EventAIScheduleWarpToAnchor')
        self.assertEqual(ev67.data.params.data, {
            'AnchorType': 2,
            'ArrivalState': 1,
            'ClothWarpMode': -1,
            'ForceGetUpDuringSleep': True,
            'InstanceName': '',
            'IsWaitEnd': True,
        })

    def test_full_seed_generation_and_verify_with_auto_skip_cutscenes(self):
        full_opts = dict(
            rando_options.preset('ap_defaults'),
            shuffle_song_items='any',
            shuffle_npc_gifts=True,
            shuffle_quest_rewards=True,
            shuffle_boss_rewards=True,
            shuffle_cows=True,
            auto_skip_cutscenes=True,
        )
        settings = randomizer_core.Settings(
            seed='autoskip-full-verify-seed',
            randomize_chests=False,
            open_forest=True,
            skip_locked_cutscenes=True,
            skip_auto_dialogues=True,
            skip_chest_cutscenes=True,
            auto_skip_cutscenes=True,
            full=full_opts,
        )
        with tempfile.TemporaryDirectory() as tmp:
            seed_dir = Path(tmp) / 'seed'
            manifest = randomizer_core.generate(NUP, seed_dir, settings)
            self.assertTrue(manifest['settings']['auto_skip_cutscenes'])
            self.assertTrue(manifest['settings']['full']['auto_skip_cutscenes'])
            self._assert_open_house(seed_dir, manifest)
            for jump_flow in qol_patches.GERUDO_VALLEY_HORSE_JUMPS:
                self.assertNotIn(qol_patches.flow_path(jump_flow), manifest['files'])
                self.assertNotIn(jump_flow, manifest['skips']['auto_skip_cutscenes'])
                self.assertNotIn(jump_flow, manifest['skips'].get('cutscene_windows', ()))
            self.assertGreaterEqual(len(manifest['skips']['auto_skip_cutscenes']), 188)
            rep = verify.verify(NUP, seed_dir)
            self.assertTrue(rep['beatable'])
            self.assertEqual(rep['auto_skip_flows'], len(manifest['skips']['auto_skip_cutscenes']))

    def test_upgraded_manual_plus_skip_windows_for_dialogue_cutscenes(self):
        # Saria ladder (Dm_Kokiri_0060) and Deku Tree opening (Dm_Kokiri_0075) get safe + skip windows
        flow_names = {
            p[len('Event/EventFlow/'):-len('.bfevfl.zs')]
            for p in self.members
            if p.startswith('Event/EventFlow/') and p.endswith('.bfevfl.zs')
        }
        load_flow, external = qol_patches.skip_window_context(
            lambda p: decompress(self.nup.read(self.members[p]), self.d), flow_names
        )
        for fname in ('Dm_Kokiri_0060', 'Dm_Kokiri_0075'):
            patched, windows = qol_patches.add_skip_windows_with_replay(
                self._raw_flow(fname),
                load_flow=load_flow,
                external_entries=external.get(fname, ()),
                allow_dialogue=True,
            )
            self.assertTrue(any(w.get('closed_dialogue') for w in windows))
            chart = parse_flow(patched).flowchart
            events = {e.name: e for e in chart.events}
            self.assertEqual(events['RandoSkipEnd_2'].data.params.data['FadeInType'], 2)
            close_ev = events['RandoSkipCloseDialog_3']
            self.assertEqual(close_ev.data.actor.v.identifier.name, 'GameSystemActor')
            self.assertEqual(close_ev.data.actor_action.v.v, 'EventCloseMessageDialog')
            fade_ev = next(e for e in chart.events if e.name.startswith('RandoSkipFadeIn_'))
            self.assertEqual(fade_ev.data.actor.v.identifier.name, 'UISystemActor')
            self.assertEqual(fade_ev.data.actor_action.v.v, 'EventEventFadeIn')
            self.assertEqual(fade_ev.data.params.data, qol_patches.SKIP_FADE_IN_PARAMS)
            # Every EventTalk inside Dm_Kokiri_0060 has IsNotOpenIfSkipedMostRecent=True
            if fname == 'Dm_Kokiri_0060':
                talks = [
                    ev for ev in chart.events
                    if getattr(getattr(ev.data, 'actor_action', None), 'v', None) is not None
                    and ev.data.actor_action.v.v == 'EventTalk'
                ]
                self.assertGreater(len(talks), 0)
                self.assertTrue(all(ev.data.params.data['IsNotOpenIfSkipedMostRecent'] is True for ev in talks))

        # Full seed with skip_locked_cutscenes=True, auto_skip_cutscenes=False passes verify()
        settings = randomizer_core.Settings(
            seed='manual-plus-dialogue-windows-verify',
            randomize_chests=False,
            open_forest=True,
            skip_locked_cutscenes=True,
            skip_auto_dialogues=True,
            skip_chest_cutscenes=True,
            auto_skip_cutscenes=False,
            full=rando_options.preset('ap_defaults'),
        )
        with tempfile.TemporaryDirectory() as tmp:
            seed_dir = Path(tmp) / 'seed_manual'
            manifest = randomizer_core.generate(NUP, seed_dir, settings)
            self.assertNotIn('auto_skip_cutscenes', manifest['skips'])
            self.assertNotIn('link_house_open', manifest['skips'])
            self.assertFalse(set(auto_skip_cutscenes.LINK_HOUSE_START_VALUES) & set(manifest['start_values']))
            self.assertIn('Dm_Kokiri_0060', manifest['skips']['cutscene_windows'])
            self.assertIn('Dm_Kokiri_0075', manifest['skips']['cutscene_windows'])
            for jump_flow in qol_patches.GERUDO_VALLEY_HORSE_JUMPS:
                self.assertNotIn(qol_patches.flow_path(jump_flow), manifest['files'])
                self.assertNotIn(jump_flow, manifest['skips']['cutscene_windows'])
            self.assertGreaterEqual(manifest['skips']['dialogues'].get('cutscene_rows', 0), 10)
            rep = verify.verify(NUP, seed_dir)
            self.assertTrue(rep['beatable'])

    def test_adult_start_auto_skip_without_child_zelda_skip_preserves_castle_zelda_impa_and_malon_once(self):
        # Regression test for adult_start + auto_skip_cutscenes=True + skip_child_zelda=False + vanilla songs/trade:
        # 1. Dm_SY_BancChange_EscapeDungeon::Event4 (Step01) is guarded so beating Gohma after waking Talon (Step04)
        #    never pulls Goto_HyruleCastle back to Step01/Step02 (which locked Zelda's Step04 trigger & Impa's Step01 spawn).
        # 2. Goto_HyruleCastle::Event41 checks Malon's saved HaveTalked_Special flag so Malon never double-grants Weird Egg.
        # 3. Goto_HyruleCastle_MeetZelda, Dm_HrlCastle_0050 (Zelda's Letter), and Dm_MelodyGet_Zelda (Impa's Lullaby) verify cleanly.
        full_opts = dict(
            rando_options.preset('ap_defaults'),
            starting_age='adult',
            open_door_of_time=True,
            open_kakariko='open',
            zora_fountain='open',
            auto_skip_cutscenes=True,
            skip_child_zelda=False,
            shuffle_child_trade='vanilla',
            shuffle_song_items='song',
        )
        settings = randomizer_core.Settings(
            seed='adult-autoskip-child-castle-verify',
            randomize_chests=False,
            open_forest=True,
            skip_chest_cutscenes=True,
            auto_skip_cutscenes=True,
            full=full_opts,
        )
        with tempfile.TemporaryDirectory() as tmp:
            seed_dir = Path(tmp) / 'seed_adult_castle'
            manifest = randomizer_core.generate(NUP, seed_dir, settings)
            rep = verify.verify(NUP, seed_dir)
            self.assertTrue(rep['beatable'])
            self.assertIn('malon_castle_egg_once', manifest['skips']['story_fixes'])

            esc_chart = parse_flow(
                decompress((seed_dir / 'romfs/Event/EventFlow/Dm_SY_BancChange_EscapeDungeon.bfevfl.zs').read_bytes(), self.d)
            ).flowchart
            esc_ev = {e.name: e for e in esc_chart.events}
            self.assertEqual(esc_ev['Event1'].data.nxt.v.name, 'RandoArrivalForward0_0')

            castle_chart = parse_flow(
                decompress((seed_dir / 'romfs/Event/EventFlow/Goto_HyruleCastle.bfevfl.zs').read_bytes(), self.d)
            ).flowchart
            castle_ev = {e.name: e for e in castle_chart.events}
            self.assertEqual(castle_ev['Event41'].data.actor_query.v.v, 'EventQueryIsGameDataBool')
            self.assertEqual(
                castle_ev['Event41'].data.params.data['GameDataName'],
                'HaveTalked_Special.Goto_HyruleCastle_Goto_HyruleCastle_AfterMalonAppear_Event38',
            )
            # MeetZelda still runs Dm_HrlCastle_0035 -> 0045 -> 0050 and advances Goto_HyruleCastle=Complete & DoorOfTime=Step01
            self.assertEqual(castle_ev['Event30'].data.params.data['StepName'], 'Complete')
            self.assertEqual(castle_ev['Event32'].data.params.data['ChallengeName'], 'DoorOfTime')
            self.assertEqual(castle_ev['Event32'].data.params.data['StepName'], 'Step01')

    def test_sage_medallion_and_banc_change_cutscene_skips_serialize_fades_and_guard_loading_fade(self):
        # Regression test for post-boss SageRoom freeze (e.g. Morpha -> SageOfWater_SageRoom):
        # 1. All 5 Dm_Awake_{Forest,Fire,Water,Shadow,Spirit}_Get(.110) flows plus Dm_SageRoom_0005
        #    and Dm_InsideGanonCastle_0090 serialize UISystemActor.EventEventFadeIn with
        #    IsNoPlayAnime=True, IsWaitEnd=True so EventFade_00 never has an active 30-frame fade-in
        #    colliding with the downstream EventEventFadeOut.
        for base in (
            'Dm_Awake_Forest_Get',
            'Dm_Awake_Fire_Get',
            'Dm_Awake_Water_Get',
            'Dm_Awake_Shadow_Get',
            'Dm_Awake_Spirit_Get',
            'Dm_SageRoom_0005',
            'Dm_InsideGanonCastle_0090',
        ):
            variants = [base]
            if f'Event/EventFlow/{base}.110.bfevfl.zs' in self.members:
                variants.append(f'{base}.110')
            for fname in variants:
                patched, rep = auto_skip_cutscenes.patch_flow(fname, self._raw_flow(fname), self.tl_ids, self.mixed)
                self.assertIsNotNone(rep, fname)
                chart = parse_flow(patched).flowchart
                fade_ins = [
                    ev for ev in chart.events
                    if getattr(getattr(ev.data, 'actor_action', None), 'v', None) is not None
                    and ev.data.actor_action.v.v == 'EventEventFadeIn'
                ]
                self.assertGreaterEqual(len(fade_ins), 1, fname)
                for fev in fade_ins:
                    self.assertIs(fev.data.params.data.get('IsNoPlayAnime'), True, f'{fname}::{fev.name}')
                    self.assertIs(fev.data.params.data.get('IsWaitEnd'), True, f'{fname}::{fev.name}')

        # 2. Every EventReserveBancChange in auto-skipped escape/arrival/temple flows is guarded by
        #    UISystemActor.EventWaitCloseLoadingFade(IsWaitEnd=True) -> EventWait(Frames=2, IsWaitEnd=True)
        #    so ReserveBancChange never races an incoming LoadingFade_00 close-and-auto-unload lifecycle.
        for fname, expected_reserves in (
            ('Dm_SY_BancChange_EscapeDungeon', ('Event212', 'Event24', 'Event35', 'Event72', 'Event110', 'Event142')),
            ('DoorOfTime', ('Event96', 'Event97', 'Event144')),
            ('Dm_SY_BancChangeArrive', ('Event329', 'Event379')),
            ('Defeat_Ganon', ('Event42', 'Event176')),
            ('Goto_HyruleCastle', ('Event42',)),
        ):
            patched, rep = auto_skip_cutscenes.patch_flow(fname, self._raw_flow(fname), self.tl_ids, self.mixed)
            self.assertIsNotNone(rep, fname)
            for rev_name in expected_reserves:
                self.assertIn(rev_name, rep.get('banc_guards', ()), f'{fname}::{rev_name}')
            chart = parse_flow(patched).flowchart
            events = {e.name: e for e in chart.events}
            for rev_name in expected_reserves:
                wc = events[f'RandoWaitCloseLoading_{rev_name}']
                st = events[f'RandoLoadingUnloadSettle_{rev_name}']
                self.assertEqual(wc.data.actor.v.identifier.name, 'UISystemActor')
                self.assertEqual(wc.data.actor_action.v.v, 'EventWaitCloseLoadingFade')
                self.assertEqual(dict(wc.data.params.data), {'IsWaitEnd': True})
                self.assertEqual(wc.data.nxt.v.name, st.name)
                self.assertEqual(st.data.actor.v.identifier.name, 'EventSystemActor')
                self.assertEqual(st.data.actor_action.v.v, 'EventWait')
                self.assertEqual(dict(st.data.params.data), {'Frames': 2, 'IsWaitEnd': True})
                self.assertEqual(st.data.nxt.v.name, rev_name)
                # All incoming edges to rev_name now go exclusively through st
                incoming_owners = [owner.name for owner, _, _ in links_to(chart, events[rev_name])]
                self.assertEqual(incoming_owners, [st.name], f'{fname}::{rev_name}')

        # 3. Scan all 914 patched/unpatched EventFlows under auto_skip_files: zero non-blocking
        #    EventEventFadeIn(IsWaitEnd=False) events may reach a downstream EventEventFadeOut.
        flow_paths = [p for p in self.members if p.startswith('Event/EventFlow/') and p.endswith('.bfevfl.zs')]
        raw_map = {p: decompress(self.nup.read(self.members[p]), self.d) for p in flow_paths}
        patched_map, _ = auto_skip_cutscenes.auto_skip_files(lambda p: raw_map[p], flow_paths, self.ev_raw)
        merged = dict(raw_map, **patched_map)
        hazards = []
        for p, fbytes in merged.items():
            chart = parse_flow(fbytes).flowchart
            if chart is None:
                continue
            for ev in chart.events:
                act = getattr(getattr(ev.data, 'actor_action', None), 'v', None)
                if act is None or act.v != 'EventEventFadeIn' or ev.data.params is None:
                    continue
                if ev.data.params.data.get('IsWaitEnd') is not False:
                    continue
                seen, stack = set(), list(next_events(ev))
                while stack:
                    cur = stack.pop()
                    if cur is None or cur.name in seen:
                        continue
                    seen.add(cur.name)
                    cact = getattr(getattr(cur.data, 'actor_action', None), 'v', None)
                    if cact is not None and cact.v == 'EventEventFadeOut':
                        hazards.append(f'{p}::{ev.name}->{cur.name}')
                        break
                    stack.extend(next_events(cur))
        self.assertEqual(hazards, [])

    def test_fire_temple_all_nine_goron_rescues_skip_explanation_and_boss_door_pan(self):
        from evfl.event import ActionEvent, SubFlowEvent

        patched, rep = auto_skip_cutscenes.patch_flow(
            'Dm_FireTemple_0020', self._raw_flow('Dm_FireTemple_0020'), self.tl_ids, self.mixed
        )
        self.assertIsNotNone(rep)
        self.assertGreater(rep.get('dialogues', 0), 0)
        self.assertGreater(rep.get('fast', 0), 0)

        chart = parse_flow(patched).flowchart
        events = {e.name: e for e in chart.events}
        entry_names = {e.name for e in chart.entry_points}
        for ep_idx in range(9):
            self.assertIn(f'EntryPoint{ep_idx}', entry_names)

        # 1. Zero remaining dialogue actions across all 9 Goron rescues
        for ev in chart.events:
            if isinstance(ev.data, ActionEvent) and ev.data.actor_action and ev.data.actor_action.v:
                self.assertNotIn(ev.data.actor_action.v.v, DIALOGUE_ACTIONS, ev.name)

        # 2. Boss-Key-Door camera pans (Event329 C02-03 & Event330 C02-04) neutralized to non-blocking EventWait
        for cam_ev_name in ('Event329', 'Event330'):
            cam_ev = events[cam_ev_name]
            self.assertEqual(cam_ev.data.actor.v.identifier.name, 'EventSystemActor')
            self.assertEqual(cam_ev.data.actor_action.v.v, 'EventWait')
            self.assertEqual(dict(cam_ev.data.params.data), {'Frames': 1, 'IsWaitEnd': False})

        # 3. Link's 400-frame DoF hold (Event613) and all DoF actions clamped to RequiredFrame=0, IsWaitEnd=False
        self.assertEqual(events['Event613'].data.params.data['RequiredFrame'], 0)
        self.assertIs(events['Event613'].data.params.data['IsWaitEnd'], False)
        for ev in chart.events:
            if not isinstance(ev.data, ActionEvent) or not ev.data.actor_action or not ev.data.actor_action.v:
                continue
            if ev.data.actor_action.v.v in (
                'EventSetDoFForFlowchart',
                'EventSetAdvancedDoFForFlowchart',
                'EventSetDoFInNaviHintForFlowchart',
            ):
                if 'RequiredFrame' in ev.data.params.data:
                    self.assertEqual(ev.data.params.data['RequiredFrame'], 0, ev.name)
                if 'IsWaitEnd' in ev.data.params.data:
                    self.assertIs(ev.data.params.data['IsWaitEnd'], False, ev.name)

        # 4. Link's EvtTalkingL explanation SubFlow calls (Event605..Event610) are non-blocking
        talking_subflows = [
            ev for ev in chart.events
            if isinstance(ev.data, SubFlowEvent)
            and ev.data.res_flowchart_name == 'NpcCommon'
            and ev.data.entry_point_name == 'NpcCommon_PlayerEvtTalking_NpcWait'
        ]
        self.assertEqual(len(talking_subflows), 6)
        for sev in talking_subflows:
            self.assertIs(sev.data.params.data.get('Player_IsWaitEnd'), False, sev.name)

        # 5. Player camera reset, SoundReleaseDucking, NumberOfCoughtGoron, Goron delete flags, and synchronous fade-ins intact
        self.assertEqual(
            events['Event380'].data.actor_action.v.v,
            'EventTriggerSendReserveCameraResetMessageToPlayerCamera',
        )
        has_ducking_release = any(
            isinstance(ev.data, ActionEvent)
            and ev.data.actor_action and ev.data.actor_action.v
            and ev.data.actor_action.v.v == 'EventSoundReleaseDucking'
            for ev in chart.events
        )
        self.assertTrue(has_ducking_release)
        delete_flags = {
            ev.data.params.data.get('GameDataName')
            for ev in chart.events
            if isinstance(ev.data, ActionEvent)
            and ev.data.actor_action and ev.data.actor_action.v
            and ev.data.actor_action.v.v == 'EventTriggerSetGameDataBool'
            and ev.data.params is not None
            and str(ev.data.params.data.get('GameDataName', '')).endswith('_FireTemple_Delete')
        }
        self.assertEqual(len(delete_flags), 9)
        for ev in chart.events:
            if (isinstance(ev.data, ActionEvent)
                    and ev.data.actor_action and ev.data.actor_action.v
                    and ev.data.actor_action.v.v == 'EventEventFadeIn'):
                self.assertIs(ev.data.params.data.get('IsNoPlayAnime'), True, ev.name)
                self.assertIs(ev.data.params.data.get('IsWaitEnd'), True, ev.name)

    def test_post_volvagia_kakariko_and_prerendered_movie_cutscenes_auto_skipped(self):
        # 1. Post-Volvagia Kakariko Death Mountain cloud-clearing movie (FireTemple_SageOfFire_Kakariko
        #    -> Event20: Dm_Kakariko_0025) and Goddess creation movie (Event315: Dm_Kokiri_0095)
        patched_esc, rep_esc = auto_skip_cutscenes.patch_flow(
            'Dm_SY_BancChange_EscapeDungeon',
            self._raw_flow('Dm_SY_BancChange_EscapeDungeon'),
            self.tl_ids,
            self.mixed,
        )
        self.assertIn('Event20:Dm_Kakariko_0025', rep_esc['timelines'])
        self.assertIn('Event315:Dm_Kokiri_0095', rep_esc['timelines'])
        self.assertIn('RandoAutoFadeIn_Event20', rep_esc['fade_ins'])
        self.assertIn('RandoAutoFadeIn_Event315', rep_esc['fade_ins'])
        self.assertIn('Event35', rep_esc['banc_guards'])

        esc_chart = parse_flow(patched_esc).flowchart
        esc_ev = {e.name: e for e in esc_chart.events}
        self.assertEqual(esc_ev['Event20'].data.actor.v.identifier.name, 'GameDataActor')
        self.assertEqual(esc_ev['Event20'].data.actor_action.v.v, 'EventTriggerSetGameDataBool')
        self.assertEqual(
            dict(esc_ev['Event20'].data.params.data),
            {'GameDataName': 'HavePlayedEvent.Dm_Kakariko_0025', 'Index': -1, 'Value': True},
        )
        # Verify exact post-Volvagia Kakariko -> SageRoom chain:
        # Event20 -> RandoAutoFadeIn_Event20 -> RandoWaitCloseLoading_Event35 -> RandoLoadingUnloadSettle_Event35 -> Event35
        fade_20 = esc_ev['RandoAutoFadeIn_Event20']
        self.assertEqual(esc_ev['Event20'].data.nxt.v.name, 'RandoAutoFadeIn_Event20')
        self.assertEqual(dict(fade_20.data.params.data), qol_patches.SKIP_FADE_IN_PARAMS)
        self.assertEqual(fade_20.data.nxt.v.name, 'RandoWaitCloseLoading_Event35')
        self.assertEqual(esc_ev['RandoWaitCloseLoading_Event35'].data.nxt.v.name, 'RandoLoadingUnloadSettle_Event35')
        self.assertEqual(esc_ev['RandoLoadingUnloadSettle_Event35'].data.nxt.v.name, 'Event35')
        self.assertEqual(esc_ev['Event35'].data.params.data['NextBanc'], 'SageRoom')
        self.assertEqual(esc_ev['Event35'].data.params.data['BootEventName'], 'FireTemple_SageOfFire_SageRoom')

        # 2. All other RecordMovieTimelineEvent cutscenes (AllSage, Goto_HyruleCastle, SageOfForest, RoyalFamilyTomb)
        for fname, expected_tls in (
            ('AllSage', ('Event13:Dm_TimeTemple_0095', 'Event16:Dm_TimeTemple_0115')),
            ('Goto_HyruleCastle', ('Event23:Dm_HrlCastle_0045',)),
            ('SageOfForest', ('Event170:Dm_LostWood_0021',)),
            (
                'GimmickFlow_RoyalFamilyTomb',
                (
                    'Event56:Dm_MelodyGet_Sun_01',
                    'Event5:Dm_MelodyGet_Sun_04',
                    'Event59:Dm_MelodyGet_Sun_05',
                    'Event60:Dm_MelodyGet_Sun_06',
                    'Event21:Dm_MelodyGet_Sun_07',
                    'Event34:Dm_MelodyGet_Sun_08',
                    'Event46:Dm_MelodyGet_Sun_09',
                    'Event48:Dm_MelodyGet_Sun_10',
                ),
            ),
        ):
            _, rep = auto_skip_cutscenes.patch_flow(fname, self._raw_flow(fname), self.tl_ids, self.mixed)
            self.assertIsNotNone(rep, fname)
            for exp_tl in expected_tls:
                self.assertIn(exp_tl, rep.get('timelines', ()), f'{fname} missing {exp_tl}')


if __name__ == '__main__':
    unittest.main()
