#!/usr/bin/env python3

"""Pure state machine for Swap-Model drawing apps (SAI2 and friends).

SAI2 keeps a single physical *main* colour slot (the one the brush paints
with) and a physical *sub* slot behind it.  Colorink, however, exposes a
virtual foreground/background pair with an independently active slot:

* Colorink slot ``0`` is FG, slot ``1`` is BG.
* Physical ``main`` always holds Colorink's active slot; physical ``sub``
  always holds the other one.

Pressing ``X`` inside SAI2 physically swaps main and sub.  The colour pair is
not re-ordered in Colorink: only the active slot flips.  This module owns
that mapping, the transparent-colour rule, and the write plans the memory
backend executes.  It is deliberately free of Qt and Win32 imports so the
whole state machine is unit-testable without SAI or a running app.
"""

from __future__ import annotations

from dataclasses import dataclass

RGB = tuple[int, int, int]


def rgb_close(a: RGB | None, b: RGB | None, tol: int = 2) -> bool:
    """True when two RGB triples match within *tol* per channel."""
    if a is None or b is None:
        return False
    try:
        return all(abs(int(x) - int(y)) <= int(tol) for x, y in zip(a[:3], b[:3]))
    except (TypeError, ValueError):
        return False


def _norm_slot(index: int) -> int:
    """Virtual slot index normalised to ``0`` (FG) or ``1`` (BG)."""
    return 0 if int(index) == 0 else 1


def _norm_rgb(rgb: RGB) -> RGB:
    return (int(rgb[0]), int(rgb[1]), int(rgb[2]))


@dataclass(frozen=True)
class PhysicalPaletteSnapshot:
    """One raw read of SAI2's physical main/sub colour block."""

    main_rgb: RGB
    sub_rgb: RGB | None = None
    main_transparent: bool = False
    sub_transparent: bool = False


@dataclass(frozen=True)
class SwapPollResult:
    """Result of folding one physical snapshot into the virtual mapping."""

    colors: list[dict[str, int | bool]]
    active_slot: int
    active_slot_changed: bool
    transparent_updates: list[tuple[int, bool]]
    raw_main_changed: bool
    raw_main_rgb: RGB


@dataclass(frozen=True)
class SwapWritePlan:
    """What the backend must write for one virtual palette change."""

    target_active_slot: int
    write_main: bool
    write_sub: bool
    main_rgb: RGB | None
    sub_rgb: RGB | None
    main_transparent: bool
    sub_transparent: bool = False
    swap_picker: bool = False
    is_noop: bool = False
    refresh_scope: str = "full"          # "none" | "swatch_only" | "full"
    cleared_transparent_slots: tuple[int, ...] = ()


class SwapSlotCoordinator:
    """Translate virtual FG/BG state to SAI2's physical swap model.

    The coordinator never touches memory.  :meth:`plan_write` computes a
    :class:`SwapWritePlan`, the caller performs the physical write, and only
    then :meth:`commit_write` updates the mapped state.  A failed write
    therefore leaves the coordinator exactly where it was.
    """

    def __init__(self) -> None:
        self._active_slot: int = 0
        self._raw_main: RGB | None = None
        self._raw_sub: RGB | None = None
        self._slot_rgb: dict[int, RGB] = {}
        self._main_transparent: bool = False
        self._supports_transparent: bool = True
        self._initialized: bool = False

    # -- state -----------------------------------------------------------
    @property
    def active_slot(self) -> int:
        return self._active_slot

    def reset(self, active_slot: int = 0) -> None:
        """Forget the physical mapping (app restart / reconnect)."""
        self._active_slot = _norm_slot(active_slot)
        self._raw_main = None
        self._raw_sub = None
        self._slot_rgb = {}
        self._main_transparent = False
        self._supports_transparent = True
        self._initialized = False

    # -- write planning --------------------------------------------------
    def seed_palette(
        self,
        slot0_rgb: RGB,
        slot1_rgb: RGB,
        active_slot: int = 0,
        *,
        slot0_transparent: bool = False,
        slot1_transparent: bool = False,
    ) -> SwapWritePlan:
        """Plan the atomic dual write used when attaching to a new app.

        The active virtual slot goes into physical ``main`` (carrying its
        transparent flag) and the other slot is parked *opaque* in ``sub``.
        """
        active = _norm_slot(active_slot)
        slot0 = _norm_rgb(slot0_rgb)
        slot1 = _norm_rgb(slot1_rgb)
        if active == 0:
            main_rgb, sub_rgb = slot0, slot1
            main_transparent = bool(slot0_transparent)
        else:
            main_rgb, sub_rgb = slot1, slot0
            main_transparent = bool(slot1_transparent)
        return SwapWritePlan(
            target_active_slot=active,
            write_main=True,
            write_sub=True,
            main_rgb=main_rgb,
            sub_rgb=sub_rgb,
            main_transparent=main_transparent,
            sub_transparent=False,
            swap_picker=False,
            refresh_scope="swatch_only" if main_transparent else "full",
        )

    def plan_write(
        self,
        color_index: int,
        rgb: RGB,
        *,
        transparent: bool = False,
        slot_change: bool = False,
        activate: bool = True,
    ) -> SwapWritePlan:
        """Plan a colour write for virtual slot *color_index*.

        ``slot_change`` distinguishes a normal swatch click (which may be a
        redundant re-push of the active slot) from an ordinary colour edit.
        When ``activate`` is ``False`` and *color_index* is not the active
        slot, only the parked physical ``sub`` slot is written.
        """
        index = _norm_slot(color_index)
        color = _norm_rgb(rgb)
        transparent = bool(transparent)

        if index == self._active_slot:
            # Editing the slot that is already physically in main.
            if (
                slot_change
                and self._initialized
                and self._raw_main == color
                and self._main_transparent == transparent
            ):
                return SwapWritePlan(
                    target_active_slot=self._active_slot,
                    write_main=False,
                    write_sub=False,
                    main_rgb=color,
                    sub_rgb=None,
                    main_transparent=transparent,
                    is_noop=True,
                    refresh_scope="none",
                )
            if transparent:
                # Keep the RGB bytes, flip only the alpha byte / picker alpha.
                return SwapWritePlan(
                    target_active_slot=self._active_slot,
                    write_main=False,
                    write_sub=False,
                    main_rgb=color,
                    sub_rgb=None,
                    main_transparent=True,
                    refresh_scope="swatch_only",
                )
            cleared: tuple[int, ...] = (
                (self._active_slot,) if self._main_transparent else ()
            )
            return SwapWritePlan(
                target_active_slot=self._active_slot,
                write_main=True,
                write_sub=False,
                main_rgb=color,
                sub_rgb=None,
                main_transparent=False,
                refresh_scope="full",
                cleared_transparent_slots=cleared,
            )

        if not activate:
            if transparent:
                return SwapWritePlan(
                    target_active_slot=self._active_slot,
                    write_main=False,
                    write_sub=False,
                    main_rgb=None,
                    sub_rgb=None,
                    main_transparent=self._main_transparent,
                    is_noop=True,
                    refresh_scope="none",
                )
            return SwapWritePlan(
                target_active_slot=self._active_slot,
                write_main=False,
                write_sub=True,
                main_rgb=None,
                sub_rgb=color,
                main_transparent=self._main_transparent,
                sub_transparent=False,
                swap_picker=False,
                refresh_scope="swatch_only",
                cleared_transparent_slots=(),
            )

        # Switching the virtual active slot.  SAI2 always exits transparent
        # mode when it swaps main/sub (and this is also what clicking the
        # other swatch does), so an old transparent highlight must be cleared
        # locally as well.
        other = 1 - index
        parked_sub = self._slot_rgb.get(other)
        if parked_sub is None:
            parked_sub = self._raw_main
        cleared = (other,) if self._main_transparent else ()
        return SwapWritePlan(
            target_active_slot=index,
            write_main=True,
            write_sub=parked_sub is not None,
            main_rgb=color,
            sub_rgb=parked_sub,
            main_transparent=transparent,
            sub_transparent=False,
            swap_picker=True,
            refresh_scope="swatch_only" if transparent else "full",
            cleared_transparent_slots=cleared,
        )

    def commit_write(self, plan: SwapWritePlan) -> None:
        """Apply *plan* to the mapped state after the backend write succeeded."""
        if plan.is_noop:
            return
        self._active_slot = _norm_slot(plan.target_active_slot)
        if plan.main_rgb is not None:
            self._raw_main = plan.main_rgb
            self._slot_rgb[self._active_slot] = plan.main_rgb
        if plan.write_sub:
            self._raw_sub = plan.sub_rgb
            if plan.sub_rgb is not None:
                self._slot_rgb[1 - self._active_slot] = plan.sub_rgb
        self._main_transparent = bool(plan.main_transparent)
        if plan.main_rgb is not None or self._raw_main is not None:
            self._initialized = True

    # -- physical read-back ----------------------------------------------
    def ingest_poll(
        self,
        snapshot: PhysicalPaletteSnapshot,
        *,
        supports_transparent: bool = True,
    ) -> SwapPollResult:
        """Fold a physical snapshot into the virtual slot mapping."""
        supports_transparent = bool(supports_transparent)
        raw_main = _norm_rgb(snapshot.main_rgb)
        raw_sub = _norm_rgb(snapshot.sub_rgb) if snapshot.sub_rgb is not None else None
        main_transparent = bool(snapshot.main_transparent) if supports_transparent else False

        if not self._initialized:
            return self._first_poll(
                snapshot, raw_main, raw_sub, main_transparent, supports_transparent,
            )

        prev_main = self._raw_main
        prev_sub = self._raw_sub
        prev_transparent = self._main_transparent
        active_changed = False
        updates: list[tuple[int, bool]] = []
        old_slot = self._active_slot

        # External X in SAI2: physical main/sub traded places.  Only treat it
        # as a swap when both slots really did trade and the two previous
        # colours were different (equal colours are indistinguishable).
        swapped = (
            raw_sub is not None
            and not snapshot.main_transparent
            and prev_main is not None
            and prev_sub is not None
            and not rgb_close(prev_main, prev_sub)
            and rgb_close(raw_main, prev_sub)
            and rgb_close(raw_sub, prev_main)
        )
        if swapped:
            self._active_slot = 1 - old_slot
            active_changed = True
            if prev_transparent and not snapshot.main_transparent:
                updates.append((old_slot, False))

        # On an X swap that exited transparent mode, the generic transition is
        # the same clear already recorded for the OLD active slot.  Emitting it
        # again for the new active slot would make the UI activate that slot a
        # second time (and potentially echo a write back to SAI2).
        cleared_on_swap = bool(
            swapped and prev_transparent and not snapshot.main_transparent
        )
        if (supports_transparent and main_transparent != prev_transparent
                and not cleared_on_swap):
            update = (self._active_slot, main_transparent)
            if update not in updates:
                updates.append(update)

        colors: list[dict[str, int | bool]] = []
        main_entry: dict[str, int | bool] = {
            "r": raw_main[0], "g": raw_main[1], "b": raw_main[2],
            "index": self._active_slot,
        }
        if supports_transparent:
            # Only the ACTIVE slot carries the transparent key.  Adding it to
            # the parked slot would let a routine background RGB observation
            # clear the foreground's transparent state.
            main_entry["transparent"] = main_transparent
        colors.append(main_entry)
        if raw_sub is not None:
            colors.append({
                "r": raw_sub[0], "g": raw_sub[1], "b": raw_sub[2],
                "index": 1 - self._active_slot,
            })

        raw_main_changed = (
            (not bool(snapshot.main_transparent))
            and (prev_main is None or not rgb_close(raw_main, prev_main))
        )

        self._raw_main = raw_main
        self._raw_sub = raw_sub
        self._main_transparent = main_transparent
        self._slot_rgb = {self._active_slot: raw_main}
        if raw_sub is not None:
            self._slot_rgb[1 - self._active_slot] = raw_sub
        self._supports_transparent = supports_transparent
        return SwapPollResult(
            colors=colors,
            active_slot=self._active_slot,
            active_slot_changed=active_changed,
            transparent_updates=updates,
            raw_main_changed=raw_main_changed,
            raw_main_rgb=raw_main,
        )

    def _first_poll(
        self,
        snapshot: PhysicalPaletteSnapshot,
        raw_main: RGB,
        raw_sub: RGB | None,
        main_transparent: bool,
        supports_transparent: bool,
    ) -> SwapPollResult:
        active = self._active_slot
        colors: list[dict[str, int | bool]] = []
        main_entry: dict[str, int | bool] = {
            "r": raw_main[0], "g": raw_main[1], "b": raw_main[2],
            "index": active,
        }
        if supports_transparent:
            main_entry["transparent"] = main_transparent
        colors.append(main_entry)
        if raw_sub is not None:
            colors.append({
                "r": raw_sub[0], "g": raw_sub[1], "b": raw_sub[2],
                "index": 1 - active,
            })

        updates: list[tuple[int, bool]] = []
        if supports_transparent and main_transparent:
            updates.append((active, True))

        self._raw_main = raw_main
        self._raw_sub = raw_sub
        self._main_transparent = main_transparent
        self._slot_rgb = {active: raw_main}
        if raw_sub is not None:
            self._slot_rgb[1 - active] = raw_sub
        self._supports_transparent = supports_transparent
        self._initialized = True
        return SwapPollResult(
            colors=colors,
            active_slot=active,
            active_slot_changed=False,
            transparent_updates=updates,
            raw_main_changed=not bool(snapshot.main_transparent),
            raw_main_rgb=raw_main,
        )
