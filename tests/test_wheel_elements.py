"""Element overrides travel with a real wheel, not its current window."""

from copy import deepcopy

import pytest

from ui.panels import registry, wheel_elements

DEFAULTS = {
    'showPickerSwatches': True,
    'showColorCompare': True,
    'showSvLockButton': True,
    'showColorValueReadout': True,
}


def test_reading_sparse_config_does_not_materialize_defaults():
    cfg = {}
    assert wheel_elements.KEY == 'wheelElements'
    for pid in registry.WHEEL_PANELS:
        for floating in (False, True):
            assert wheel_elements.resolve(cfg, pid, floating=floating) == DEFAULTS
    assert cfg == {}


def test_legacy_defaults_and_pages_only_affect_their_own_host():
    cfg = {'showPickerSwatches': False, 'showColorCompare': False,
           'showColorValueReadout': False, 'floatingWheelShowButtons': False,
           'floatingWheelPageOptions': {
               'wheel.rgb': {'view': 'lab', 'swatches': False, 'buttons': True},
           }}
    before = deepcopy(cfg)
    shared = DEFAULTS | {'showColorCompare': False, 'showColorValueReadout': False}
    assert wheel_elements.resolve(cfg, 'wheel.rgb') == shared | {'showPickerSwatches': False}
    assert wheel_elements.resolve(cfg, 'wheel.hsv', floating=True) == shared | {'showSvLockButton': False}
    assert wheel_elements.resolve(cfg, 'wheel.rgb', floating=True) == shared | {'showPickerSwatches': False}
    assert cfg == before
    cfg['showSvLockButton'] = False
    assert not wheel_elements.resolve(cfg, 'wheel.rgb', floating=True)['showSvLockButton']


def test_legacy_buttons_hide_only_the_lock_and_view_is_ignored():
    cfg = {'floatingWheelShowSwatches': False, 'floatingWheelPageOptions': {
        'wheel.hsv': {'buttons': False, 'swatches': True},
        'wheel.lch': {'view': 'lab', 'lab_enabled': True, 'follow_global_lab': False},
    }}
    assert wheel_elements.resolve(cfg, 'wheel.hsv', floating=True) == DEFAULTS | {'showSvLockButton': False}
    assert wheel_elements.resolve(cfg, 'wheel.hsv') == DEFAULTS
    assert wheel_elements.resolve(cfg, 'wheel.lch', floating=True) == DEFAULTS | {'showPickerSwatches': False}


@pytest.mark.parametrize('key', DEFAULTS)
def test_first_explicit_value_is_an_edit_even_if_equal_to_the_current_default(key):
    cfg = {'floatingWheelPageOptions': {'wheel.rgb': {'buttons': False, 'swatches': False}}}
    before = deepcopy(cfg)
    assert wheel_elements.set_option(cfg, 'wheel.rgb', key, True) is True
    assert cfg == before | {'wheelElements': {'wheel.rgb': {key: True}}}
    assert wheel_elements.set_option(cfg, 'wheel.rgb', key, True) is False
    cfg[key] = False
    for floating in (False, True):
        assert wheel_elements.resolve(cfg, 'wheel.rgb', floating=floating)[key] is True
    assert wheel_elements.resolve(cfg, 'wheel.hsv')[key] is False
    assert wheel_elements.set_option(cfg, 'wheel.rgb', key, False) is True
    assert wheel_elements.resolve(cfg, 'wheel.rgb')[key] is False


def test_overrides_are_sparse_and_read_results_are_detached():
    cfg = {'wheelElements': {'wheel.rgb': {'showColorCompare': False},
                             'wheel.hsv': {'showSvLockButton': False}},
           'floatingWheelShowSwatches': False}
    before = deepcopy(cfg)
    assert wheel_elements.set_option(cfg, 'wheel.rgb', 'showColorValueReadout', False)
    expected = DEFAULTS | {'showColorCompare': False, 'showColorValueReadout': False}
    assert wheel_elements.resolve(cfg, 'wheel.rgb') == expected
    resolved = wheel_elements.resolve(cfg, 'wheel.rgb', floating=True)
    assert resolved == expected | {'showPickerSwatches': False}
    resolved.clear()
    before['wheelElements']['wheel.rgb']['showColorValueReadout'] = False
    assert cfg == before


@pytest.mark.parametrize('pid', ['picker', 'rgb', 'wheel.RGB', 'wheel.unknown', 'lab.visualizer'])
def test_only_canonical_wheel_ids_can_supply_page_options(pid):
    cfg = {'wheelElements': {pid: {'showColorCompare': False}},
           'floatingWheelPageOptions': {pid: {'swatches': False, 'buttons': False}}}
    assert wheel_elements.resolve(cfg, pid, floating=True) == DEFAULTS
    assert wheel_elements.set_option(cfg, pid, 'showColorCompare', True) is False


@pytest.mark.parametrize('pid,key,value', [
    ([], 'showColorCompare', False), (None, 'showColorCompare', True),
    ('wheel.rgb', 'view', True), ('wheel.rgb', 'showSvLockButton', 1),
])
def test_invalid_edits_do_not_create_overrides(pid, key, value):
    cfg = {}
    assert wheel_elements.set_option(cfg, pid, key, value) is False
    assert cfg == {}


@pytest.mark.parametrize('options', [None, [], {'wheel.rgb': 1}, {'wheel.rgb': {'showColorCompare': 'no'}}])
def test_invalid_stored_options_do_not_break_reads(options):
    cfg = {'wheelElements': options, 'floatingWheelPageOptions': options}
    before = deepcopy(cfg)
    assert wheel_elements.resolve(cfg, 'wheel.rgb', floating=True) == DEFAULTS
    assert cfg == before


def test_old_settings_ignore_invalid_overrides_without_losing_valid_wheels():
    from core.config import merge_imported_config
    dirty = {'wheel.hls': {'showColorCompare': True, 'showPickerSwatches': 1, 'unknown': False},
             'wheel.invalid': {'showColorValueReadout': True}, 'wheel.lch': None}
    assert merge_imported_config({'wheelElements': dirty})['wheelElements'] == {
        'wheel.hls': {'showColorCompare': True}}
    for value in [[], None, 1, 'bad']:
        assert not merge_imported_config({'wheelElements': value}).get('wheelElements')
