"""Keep the first-launch decision local and commit the guide as one edit."""
from pathlib import Path

from core import config, drawing_startup

_SKIPPED = ".onboarding-skipped"
_FIELDS = (
    "onlyShowInCsp", "noFocusMode", "hideOnPopupMenu", "followMouseEnabled",
    "pickKey", "followMouseKey", "hideWindowKey", "grayscaleFilterKey", "regionGrayscaleKey",
    "popupMainWindowKey",
)


def should_offer(*, automatic: bool) -> bool:
    if automatic:
        return False
    root = Path(config.get_user_data_dir())
    return not any((root / name).exists() for name in (
        config.HOTKEY_CFG_NAME, config.CFG_NAME, "before-workspace", _SKIPPED,
    ))


def skip() -> None:
    config._atomic_write_bytes(Path(config.get_user_data_dir()) / _SKIPPED, b"1\n")


def save(initial: dict, draft: dict) -> dict:
    cfg, snapshot = drawing_startup._latest()
    previous = drawing_startup.startup_mode(cfg)
    cfg.update({key: draft[key] for key in _FIELDS if initial.get(key) != draft.get(key)})
    changed = draft["drawingStartupPaths"] != initial["drawingStartupPaths"]
    if changed:
        drawing_startup.prepare_choices(cfg, open_at_login=False, paths=draft["drawingStartupPaths"])
    return drawing_startup._apply(
        cfg, explicit=previous != drawing_startup.startup_mode(cfg), save=snapshot, register=changed,
    )
