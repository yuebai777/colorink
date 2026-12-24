"""Per-software sync backend adapters for ``MemorySyncThread``."""

from core.sync_backends.base import (
    BackendCapabilities,
    BaseSyncBackend,
    PollResult,
    SyncBackend,
    WritePayload,
    detect_foreground_painting,
    rgb_close,
    sai_picker_source,
    write_succeeded,
)
from core.sync_backends.csp_companion import CspCompanionBackend
from core.sync_backends.csp_memory import CspMemoryBackend
from core.sync_backends.photocraft import PhotoCraftBackend
from core.sync_backends.photoshop import PhotoshopBackend
from core.sync_backends.sai2 import Sai2Backend
from core.sync_backends.udm import UdmBackend


def build_default_backends(owner) -> dict[str, SyncBackend]:
    """Build the default mapping from software mode id to backend adapter."""
    return {
        "csp": CspMemoryBackend(owner),
        "sai": Sai2Backend(owner),
        "udm": UdmBackend(owner),
        "ps": PhotoshopBackend(owner),
        "photocraft": PhotoCraftBackend(owner),
        "companion": CspCompanionBackend(owner),
    }


__all__ = [
    "BackendCapabilities",
    "BaseSyncBackend",
    "CspCompanionBackend",
    "CspMemoryBackend",
    "PhotoCraftBackend",
    "PhotoshopBackend",
    "PollResult",
    "Sai2Backend",
    "SyncBackend",
    "UdmBackend",
    "WritePayload",
    "build_default_backends",
    "detect_foreground_painting",
    "rgb_close",
    "sai_picker_source",
    "write_succeeded",
]
