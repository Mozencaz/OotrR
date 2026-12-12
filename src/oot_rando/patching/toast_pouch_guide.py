"""Non-blocking HUD pickup toasts in ``GetPouchContent`` and ``ActionGuide``.

Replaces modal ``SystemTextNPC:EventTalk`` item-get dialogs in ``GetPouchContent``
with ``UISystemActor:EventTriggerRequestOpenPickUpWindow`` +
``UISystemActor:EventTriggerRequestOpenSimpleInfo`` (``SimpleInfo_00`` banner) +
``PouchSystemActor:EventTriggerSetHavePlayedGetEvent``, bypasses the 60-frame rupee
close stall, and severs the vanilla ``ActionGuide`` / ``ActionGuideForShop`` modal
tutorial tails (``Event44`` / ``Event88``) after all randomizer item-get hooks.
"""
from __future__ import annotations

from oot_rando.formats.evfl_tools import case_target, links_to
from oot_rando.patching.event_info import reachable
from oot_rando.patching.progressive import FlowEditor, link

GET_POUCH_CONTENT_FLOW = 'Event/EventFlow/GetPouchContent.bfevfl.zs'
ACTION_GUIDE_FLOW = 'Event/EventFlow/ActionGuide.bfevfl.zs'
SIMPLE_INFO_TOAST_TYPE = 27  # CannotUseUnsupportedAmiibo in LayoutMsg/SimpleInfo_00.msbt

POUCH_TOAST_ENTRIES = (
    'GetPouchContent', 'DisplayGetByActorName', 'DisplayRutoGetByActorName',
    'PushToEmptyBottle', 'PushToSelectedBottle',
)
GUIDE_ENTRIES = ('ActionGuide', 'ActionGuideForShop')
OCARINA_GUIDE_ENTRY = 'OpenActionGuideSceenForOcarina'
MODAL_GUIDE_TAILS = ('Event44', 'Event88')
OPTIONAL_MODAL_GUIDE_TAILS = ('RandoOcarinaHeld', 'RandoOcarinaGuide')
NOOP_FLAG = 'UI_IsNeedOpenShortCutActionGuide'


def _sync_subflow_indices(chart, entry) -> None:
    from evfl.event import SubFlowEvent
    reached = {id(ev) for ev in reachable(entry.main_event.v)} if entry.main_event.v is not None else set()
    entry._sub_flow_event_indices = [
        idx for idx, ev in enumerate(chart.events) if id(ev) in reached and isinstance(ev.data, SubFlowEvent)
    ]


def _next_of(event):
    nxt = getattr(event.data, 'nxt', None)
    return nxt.v if nxt is not None else None


def patch_get_pouch_content(raw: bytes) -> tuple[bytes, dict]:
    """Replace modal ``OpenGetWindow*`` dialogs in ``GetPouchContent`` with silent non-blocking hooks."""
    from evfl.util import make_index

    editor = FlowEditor(raw, 'GetPouchContent')
    chart = editor.chart
    entries = {e.name: e for e in chart.entry_points}
    events = {e.name: e for e in chart.events}
    if any(e.name.startswith(('RandoToast_', 'RandoBanner_', 'RandoPlayed_')) for e in chart.events):
        raise ValueError('GetPouchContent toasts already applied.')
    if any(name not in entries for name in (*POUCH_TOAST_ENTRIES, 'OpenRupeeUIIfNeed', 'CloseRupeeUIIfNeed')):
        raise ValueError('Unexpected GetPouchContent entry points.')

    expected_dialog_hops = (
        ('GetPouchContent', 'Event11', 'Event7', 'OpenGetWindow', 'Event82'),
        ('DisplayGetByActorName', 'Event15', 'Event14', 'OpenGetWindow', None),
        ('DisplayRutoGetByActorName', 'Event31', 'Event38', 'OpenGetWindowForRuto', None),
        ('PushToEmptyBottle', 'Event12', 'Event5', 'OpenGetWindow', 'Event3'),
        ('PushToSelectedBottle', 'Event20', 'Event75', 'OpenGetWindowForBottle', None),
    )
    for ep_name, head_name, win_name, sub_ep, tail_name in expected_dialog_hops:
        head, win = events.get(head_name), events.get(win_name)
        tail = events.get(tail_name) if tail_name is not None else None
        if (head is None or win is None or entries[ep_name].main_event.v is not head
                or _next_of(head) is not win or getattr(win.data, 'entry_point_name', None) != sub_ep
                or _next_of(win) is not tail):
            raise ValueError(f'Unexpected GetPouchContent chain in {ep_name}.')

    def add_played_only(tag: str, after):
        played = editor.action(f'RandoPlayed_{tag}', 'PouchSystemActor', 'EventTriggerSetHavePlayedGetEvent', None)
        link(played, after)
        return played

    # Actor-named gets/displays: Event11/15/31 already set UI_MessageTargetActorName -> Played only
    # (no native PickUpWindow/SimpleInfo banner; custom HUD toasts are rendered by the companion mod).
    link(events['Event11'], add_played_only('GetPouchContent', events['Event82']))
    link(events['Event15'], add_played_only('DisplayGet', None))
    link(events['Event31'], add_played_only('DisplayRuto', None))

    # Bottle refills: Event12/20 already ran EventTriggerSetBottleForGetWindow -> Played -> Event3 / None.
    played_empty = editor.action('RandoPlayed_PushEmptyBottle', 'PouchSystemActor',
                                 'EventTriggerSetHavePlayedGetEvent', None)
    link(events['Event12'], played_empty)
    link(played_empty, events['Event3'])
    played_sel = editor.action('RandoPlayed_PushSelectedBottle', 'PouchSystemActor',
                               'EventTriggerSetHavePlayedGetEvent', None)
    link(events['Event20'], played_sel)

    # CloseRupeeUIIfNeed: bypass 60-frame Event100 wait to the existing 1-frame Event61 -> Event81.
    rupee_sw, wait_60, wait_1 = events.get('Event99'), events.get('Event100'), events.get('Event61')
    if (rupee_sw is None or wait_60 is None or wait_1 is None
            or case_target(rupee_sw, 0) is not wait_60 or case_target(rupee_sw, 1) is not wait_1):
        raise ValueError('Unexpected CloseRupeeUIIfNeed wait branch.')
    rupee_sw.data.cases[0] = make_index(wait_1)

    for ep_name in POUCH_TOAST_ENTRIES:
        _sync_subflow_indices(chart, entries[ep_name])

    result, checked = editor.write('GetPouchContent toasts')
    c_events = {e.name: e for e in checked.flowchart.events}
    if (_next_of(c_events['Event82']) is not c_events['Event0']
            or _next_of(c_events['Event0']) is not c_events['Event83']
            or _next_of(c_events['Event83']) is not c_events['Event67']
            or case_target(c_events['Event67'], 0) is not c_events['Event68']
            or _next_of(c_events['RandoPlayed_PushEmptyBottle']) is not c_events['Event3']):
        raise ValueError('GetPouchContent pouch or autosave chain broken.')
    return result, {'flow': GET_POUCH_CONTENT_FLOW, 'entries': list(POUCH_TOAST_ENTRIES), 'rupee_wait_bypassed': 'Event100'}


def patch_action_guide_toasts(raw: bytes) -> tuple[bytes, dict]:
    """Sever modal tutorial tails (``Event44`` / ``Event88`` / ``RandoOcarina*``) and bypass modal ``OpenActionGuideSceenForOcarina``."""
    from evfl.util import make_index

    editor = FlowEditor(raw, 'ActionGuide')
    chart = editor.chart
    entries = {e.name: e for e in chart.entry_points}
    events = {e.name: e for e in chart.events}
    if any(name not in entries for name in (*GUIDE_ENTRIES, OCARINA_GUIDE_ENTRY)):
        raise ValueError('Unexpected ActionGuide entry points.')
    if any(t not in events for t in MODAL_GUIDE_TAILS):
        raise ValueError('Unexpected ActionGuide modal tail events.')

    active_tails = (*MODAL_GUIDE_TAILS, *(t for t in OPTIONAL_MODAL_GUIDE_TAILS if t in events))
    incoming = {t: links_to(chart, events[t]) for t in active_tails}
    if not any(incoming[t] for t in MODAL_GUIDE_TAILS):
        raise ValueError('ActionGuide toasts already applied.')

    severed: dict[str, list[dict]] = {t: [] for t in active_tails if t in MODAL_GUIDE_TAILS or incoming[t]}
    for tail_name in active_tails:
        for owner, kind, key in incoming[tail_name]:
            if kind == 'nxt':
                owner.data.nxt = make_index(None)
                severed.setdefault(tail_name, []).append({'owner': owner.name, 'kind': 'nxt', 'key': None})
            elif kind == 'case':
                del owner.data.cases[key]
                severed.setdefault(tail_name, []).append({'owner': owner.name, 'kind': 'case', 'key': int(key)})
            elif kind == 'entry':
                noop = editor.switch(f'RandoToastNoop_{owner.name}', 'GameDataActor', 'EventQueryIsGameDataBool',
                                     {'GameDataName': NOOP_FLAG, 'Index': -1}, None, None)
                owner.main_event = make_index(noop)
                severed.setdefault(tail_name, []).append({'owner': owner.name, 'kind': 'entry', 'key': noop.name})
            else:
                raise ValueError(f'Unexpected {kind} link to {tail_name}.')

    # Bypass modal Event53 (OpenActionGuideSceen, 60f wait + blocking close) on OpenActionGuideSceenForOcarina
    # so neither ActionGuide nor Dm_SY_BancChangeArrive::Event219 ever pops the modal Ocarina tutorial screen
    # when starting with Ocarina (e.g. on the first Heart Piece pickup) or entering Hyrule Field.
    oc_entry = entries[OCARINA_GUIDE_ENTRY]
    oc_head, oc_tail = events.get('Event53'), events.get('Event42')
    ocarina_bypassed = False
    if oc_head is not None and oc_tail is not None and oc_entry.main_event.v is oc_head and _next_of(oc_head) is oc_tail:
        oc_entry.main_event = make_index(oc_tail)
        ocarina_bypassed = True

    for ep_name in (*GUIDE_ENTRIES, OCARINA_GUIDE_ENTRY):
        _sync_subflow_indices(chart, entries[ep_name])

    result, checked = editor.write('ActionGuide toasts')
    c_chart = checked.flowchart
    c_entries = {e.name: e for e in c_chart.entry_points}
    c_events = {e.name: e for e in c_chart.events}
    for tail_name in active_tails:
        if tail_name in MODAL_GUIDE_TAILS and links_to(c_chart, c_events[tail_name]):
            raise ValueError(f'Residual link to {tail_name} in ActionGuide.')
    for ep_name in GUIDE_ENTRIES:
        ep_reached = {ev.name for ev in reachable(c_entries[ep_name].main_event.v)}
        for tail_name in active_tails:
            if tail_name in ep_reached:
                raise ValueError(f'{tail_name} still reachable from {ep_name} in ActionGuide.')
    if c_entries[OCARINA_GUIDE_ENTRY].main_event.v is None:
        raise ValueError('OpenActionGuideSceenForOcarina broken.')
    return result, {
        'flow': ACTION_GUIDE_FLOW,
        'guides': list(GUIDE_ENTRIES),
        'severed': severed,
        'ocarina_modal_bypassed': ocarina_bypassed,
    }
