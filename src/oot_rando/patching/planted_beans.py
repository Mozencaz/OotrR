"""Enable the eleven native plant flags without consuming any Magic Bean.

The adult platform asks its linked child soil (Plant) for its instance ID, which
indexes IsPlantedMagicBean_SmallFarm. The child actor reads the same struct.
The separately named DiveInsectGameData flags are deliberately untouched.
"""
from oot_rando.formats import byml_codec
from oot_rando.patching import game_defaults
from oot_rando.patching.soul_adapter import murmur3

PLANTED_STRUCT = 'IsPlantedMagicBean_SmallFarm'
# Decimal actor instance IDs in the supported build's maps. Keep the extra
# Kokiri soil, but never confuse these members with Gimmick_MagicBeanSoil_*.
SOILS = (
    6092667454768667954, 9976156629905609191,  # Kokiri Forest
    176409868210268833, 5234955674857122897,   # Lost Woods
    18350441421271687772, 12044463103654268862,  # Death Mountain Trail / Crater
    6833516270248855649, 17092212646454540992,  # Lake Hylia / Zora River
    10857724324414230743, 17500344509500247365, 14429198438059673734,  # Valley / Graveyard / Colossus
)
PLANTED_NAMES = tuple(f'{PLANTED_STRUCT}.{soil}' for soil in SOILS)
# All eleven native rows use mask 24 and main save slot 0. Preserve the mask;
# resetting one of these rows also restores the planted default in this seed.
PLANTED_RESET = 24


def _check_struct(raw):
    data = byml_codec.load(raw)['root']['Data']
    structs = [row for row in data['Struct'] if row['Hash'] == murmur3(PLANTED_STRUCT)]
    expected = {(murmur3(str(soil)), murmur3(name)) for soil, name in zip(SOILS, PLANTED_NAMES)}
    if len(structs) != 1:
        raise ValueError('Missing or duplicated Magic Bean plant struct.')
    actual = [(entry['Hash'], entry['Value']) for entry in structs[0]['DefaultValue']]
    if len(actual) != len(expected) or set(actual) != expected:
        raise ValueError('Unexpected Magic Bean plant struct layout.')


def apply(raw):
    """Change only the start defaults of the saved, native planting flags."""
    _check_struct(raw)
    values = dict.fromkeys(PLANTED_NAMES, True)
    if any(game_defaults.read_defaults(raw, PLANTED_NAMES).values()):
        raise ValueError('Unexpected planted Magic Bean defaults.')
    return game_defaults.set_new_game_defaults(raw, values, allow_reset=(PLANTED_RESET,))


def check_applied(raw):
    """Verify all eleven flags are enabled and still saved in the native struct."""
    _check_struct(raw)
    values = dict.fromkeys(PLANTED_NAMES, True)
    game_defaults.check_defaults(raw, values, allow_reset=(PLANTED_RESET,))
    if game_defaults.read_defaults(raw, PLANTED_NAMES) != values:
        raise ValueError('Unexpected planted Magic Bean defaults in the seed.')
