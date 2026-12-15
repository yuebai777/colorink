"""Sparse, host-independent element overrides for individual wheel panels."""

from core.color_modules import WHEEL_ELEMENT_KEYS as KEYS
from core.color_modules import WHEEL_ELEMENTS as KEY
from ui.panels import registry


def _is_wheel(pid):
    return isinstance(pid, str) and pid in registry.WHEEL_PANELS


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _flag(options, key, default=True):
    value = options.get(key)
    return value if type(value) is bool else default


def resolve(cfg: dict, pid: str, *, floating: bool = False) -> dict[str, bool]:
    """Read only: unedited fields keep following the current host's defaults."""
    cfg = _mapping(cfg)
    wheel = _is_wheel(pid)
    result = {key: _flag(cfg, key) for key in KEYS}
    if floating:
        pages = _mapping(cfg.get('floatingWheelPageOptions'))
        page = _mapping(pages.get(pid)) if wheel else {}
        result['showPickerSwatches'] = _flag(page, 'swatches', _flag(cfg, 'floatingWheelShowSwatches'))
        # Legacy buttons gated the lock as well. The old LAB view is not an element.
        buttons = _flag(page, 'buttons', _flag(cfg, 'floatingWheelShowButtons'))
        result['showSvLockButton'] = result['showSvLockButton'] and buttons

    if wheel:
        elements = _mapping(cfg.get(KEY))
        overrides = _mapping(elements.get(pid))
        for key in KEYS:
            result[key] = _flag(overrides, key, result[key])
    return result


def set_option(cfg: dict, pid: str, key: str, value: bool) -> bool:
    """Write one explicit override, even when it matches an inherited value."""
    if not _is_wheel(pid) or key not in KEYS or type(value) is not bool:
        return False
    elements = _mapping(cfg.get(KEY))
    page = _mapping(elements.get(pid))
    if page.get(key) is value:
        return False
    cfg[KEY] = elements | {pid: page | {key: value}}
    return True


def snapshot(cfg, ids):
    """Empty entries restore inherited values; missing IDs belong to other sessions."""
    current = _mapping(cfg.get(KEY))
    return {p: dict(_mapping(current.get(p))) for p in ids if _is_wheel(p)}


def restore(cfg, pages):
    """Apply only the wheels carried by this draft or validated preset."""
    current = _mapping(cfg.get(KEY))
    changed = {p for p in pages if current.get(p, {}) != pages[p]}
    if changed:
        result = dict(current)
        for pid in changed:
            if pages[pid]:
                result[pid] = dict(pages[pid])
            else:
                result.pop(pid, None)
        if result:
            cfg[KEY] = result
        else:
            cfg.pop(KEY, None)
    return changed
