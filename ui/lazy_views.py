"""Access the data model without materializing optional Qt views on passive updates."""
from functools import cached_property


def mounted(owner, name):
    if (isinstance(getattr(type(owner), name, None), cached_property)
            or name in getattr(type(owner), '_field_pages', {})):
        return vars(owner).get(name)
    return getattr(owner, name, None)


def notify_settings(owner, method):
    callback = getattr(mounted(owner, 'settings_sidebar'), method, None)
    if callable(callback):
        callback()


class WheelPages(dict):
    """Iteration only visits live pages. Explicit indexed access requests a page."""
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def __missing__(self, key):
        return self.owner.ensure_wheel(key)
