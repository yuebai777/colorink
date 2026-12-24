#!/usr/bin/env python3

"""Unit tests for the pure swap-model slot coordinator.

The coordinator is the whole virtual FG/BG <-> physical main/sub state
machine: write planning, X-swap detection, native transparent convergence and
the guarantee that a failed backend write never commits the mapping.
"""

from __future__ import annotations

import pytest

from core.swap_slot_coordinator import (
    PhysicalPaletteSnapshot,
    SwapSlotCoordinator,
    SwapWritePlan,
    rgb_close,
)

FG = (200, 30, 40)
BG = (10, 120, 240)


# ── rgb helpers ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("a,b,tol,expected", [
    ((1, 2, 3), (1, 2, 3), 0, True),
    ((1, 2, 3), (3, 4, 5), 2, True),
    ((1, 2, 3), (4, 2, 3), 2, False),
    (None, (1, 2, 3), 2, False),
    ((1, 2, 3), None, 2, False),
])
def test_rgb_close(a, b, tol, expected):
    assert rgb_close(a, b, tol) is expected


def test_rgb_close_accepts_lists_and_ignores_extra_channels():
    assert rgb_close([1, 2, 3, 4], (1, 2, 3)) is True


# ── seed_palette ──────────────────────────────────────────────────────────
def test_seed_palette_puts_active_slot_in_main():
    c = SwapSlotCoordinator()
    plan = c.seed_palette(FG, BG, active_slot=0)
    assert plan.write_main is True
    assert plan.write_sub is True
    assert plan.main_rgb == FG
    assert plan.sub_rgb == BG
    assert plan.main_transparent is False
    assert plan.swap_picker is False
    assert plan.refresh_scope == "full"


def test_seed_palette_active_bg_parks_fg():
    c = SwapSlotCoordinator()
    plan = c.seed_palette(FG, BG, active_slot=1)
    assert plan.target_active_slot == 1
    assert plan.main_rgb == BG
    assert plan.sub_rgb == FG


def test_seed_palette_carries_only_active_transparency():
    c = SwapSlotCoordinator()
    plan = c.seed_palette(
        FG, BG, active_slot=0,
        slot0_transparent=True, slot1_transparent=True,
    )
    assert plan.main_transparent is True
    assert plan.sub_transparent is False
    assert plan.refresh_scope == "swatch_only"


def test_seed_palette_does_not_mutate_until_commit():
    c = SwapSlotCoordinator()
    plan = c.seed_palette(FG, BG)
    assert c.active_slot == 0
    assert c.plan_write(0, (1, 1, 1)).write_main is True
    c.commit_write(plan)
    assert c.plan_write(0, FG, slot_change=True).is_noop is True


# ── active-slot colour edits ──────────────────────────────────────────────
def test_plan_opaque_edit_on_active_slot():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG))
    plan = c.plan_write(0, (1, 2, 3))
    assert plan.target_active_slot == 0
    assert plan.write_main is True
    assert plan.write_sub is False
    assert plan.main_rgb == (1, 2, 3)
    assert plan.main_transparent is False
    assert plan.refresh_scope == "full"
    assert plan.cleared_transparent_slots == ()


def test_opaque_edit_clears_active_transparent_highlight():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG))
    transparent = c.plan_write(0, FG, transparent=True)
    c.commit_write(transparent)
    plan = c.plan_write(0, (9, 9, 9))
    assert plan.cleared_transparent_slots == (0,)
    assert plan.main_transparent is False


def test_plan_transparent_toggle_does_not_overwrite_rgb():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG))
    plan = c.plan_write(0, FG, transparent=True)
    assert plan.write_main is False
    assert plan.write_sub is False
    assert plan.main_rgb == FG
    assert plan.main_transparent is True
    assert plan.refresh_scope == "swatch_only"


def test_slot_change_reclick_of_same_opaque_colour_is_noop():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG))
    plan = c.plan_write(0, FG, slot_change=True)
    assert plan.is_noop is True
    assert plan.refresh_scope == "none"


def test_slot_change_reclick_different_colour_is_not_noop():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG))
    plan = c.plan_write(0, (1, 2, 3), slot_change=True)
    assert plan.is_noop is False
    assert plan.write_main is True


def test_noop_commit_is_harmless():
    c = SwapSlotCoordinator()
    plan = SwapWritePlan(
        target_active_slot=0, write_main=False, write_sub=False,
        main_rgb=None, sub_rgb=None, main_transparent=False,
        is_noop=True, refresh_scope="none",
    )
    c.commit_write(plan)
    # Still uninitialised: nothing was written.
    assert c.plan_write(0, FG, slot_change=True).is_noop is False


# ── switching the active slot ─────────────────────────────────────────────
def test_switch_to_other_slot_puts_it_in_main_and_parks_old():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG, active_slot=0))
    plan = c.plan_write(1, BG, slot_change=True)
    assert plan.target_active_slot == 1
    assert plan.write_main is True
    assert plan.write_sub is True
    assert plan.main_rgb == BG
    assert plan.sub_rgb == FG
    assert plan.swap_picker is True
    assert plan.refresh_scope == "full"


def test_switch_with_transparent_target_uses_swatch_only_refresh():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG, active_slot=0))
    plan = c.plan_write(1, BG, transparent=True, slot_change=True)
    assert plan.main_transparent is True
    assert plan.refresh_scope == "swatch_only"


def test_switch_clears_previous_transparent_slot():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG, active_slot=0))
    c.commit_write(c.plan_write(0, FG, transparent=True))
    plan = c.plan_write(1, BG, slot_change=True)
    assert plan.main_transparent is False
    assert plan.cleared_transparent_slots == (0,)


def test_slot_change_without_known_parked_colour_writes_main_only():
    c = SwapSlotCoordinator()
    plan = c.plan_write(1, BG, slot_change=True)
    assert plan.write_main is True
    assert plan.write_sub is False
    assert plan.sub_rgb is None


# ── commit semantics ──────────────────────────────────────────────────────
def test_commit_updates_both_slots_and_mapping():
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG, active_slot=0))
    c.commit_write(c.plan_write(1, BG, slot_change=True))
    assert c.active_slot == 1
    plan = c.plan_write(1, BG, slot_change=True)
    assert plan.is_noop is True
    plan = c.plan_write(0, FG, slot_change=True)
    assert plan.main_rgb == FG
    assert plan.sub_rgb == BG


def test_failed_write_does_not_commit():
    """The backend only calls commit on success; state stays untouched."""
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG, active_slot=0))
    plan = c.plan_write(1, BG, slot_change=True)
    # Simulate a failed backend write: no commit.
    assert c.active_slot == 0
    again = c.plan_write(0, FG, slot_change=True)
    assert again.is_noop is True
    # The untouched switch plan is still fully formed.
    assert plan.target_active_slot == 1


# ── first poll / polling ──────────────────────────────────────────────────
def _seeded_coordinator(active=0):
    c = SwapSlotCoordinator()
    c.commit_write(c.seed_palette(FG, BG, active_slot=active))
    return c


def test_first_poll_records_mapping_and_emits_both_slots():
    c = SwapSlotCoordinator()
    result = c.ingest_poll(PhysicalPaletteSnapshot(FG, BG))
    assert result.active_slot == 0
    assert result.active_slot_changed is False
    assert result.raw_main_rgb == FG
    indices = {entry["index"]: entry for entry in result.colors}
    assert indices[0]["r"] == FG[0]
    assert indices[1]["r"] == BG[0]
    assert indices[0]["transparent"] is False


def test_first_poll_emits_initial_transparency():
    c = SwapSlotCoordinator()
    result = c.ingest_poll(
        PhysicalPaletteSnapshot(FG, BG, main_transparent=True))
    assert result.transparent_updates == [(0, True)]
    assert result.raw_main_changed is False
    assert result.colors[0]["transparent"] is True


def test_first_poll_on_reset_active_slot_one_maps_main_to_one():
    c = SwapSlotCoordinator()
    c.reset(1)
    result = c.ingest_poll(PhysicalPaletteSnapshot(FG, BG))
    assert result.colors[0]["index"] == 1
    assert result.colors[1]["index"] == 0


def test_second_poll_echo_does_not_report_raw_change():
    c = _seeded_coordinator()
    result = c.ingest_poll(PhysicalPaletteSnapshot(FG, BG))
    assert result.raw_main_changed is False
    assert result.active_slot_changed is False


def test_external_colour_change_reports_raw_main_changed():
    c = _seeded_coordinator()
    result = c.ingest_poll(PhysicalPaletteSnapshot((1, 2, 3), BG))
    assert result.raw_main_changed is True
    assert result.raw_main_rgb == (1, 2, 3)
    assert result.active_slot_changed is False


def test_transparent_change_never_reports_raw_main_changed():
    c = _seeded_coordinator()
    result = c.ingest_poll(
        PhysicalPaletteSnapshot(FG, BG, main_transparent=True))
    assert result.raw_main_changed is False
    assert result.transparent_updates == [(0, True)]


# ── external X swap ───────────────────────────────────────────────────────
def test_external_x_swap_flips_active_slot_without_colour_shuffle():
    c = _seeded_coordinator(active=0)
    result = c.ingest_poll(PhysicalPaletteSnapshot(BG, FG))
    assert result.active_slot_changed is True
    assert result.active_slot == 1
    # main is now BG and is reported as virtual slot 1; sub is FG as slot 0.
    by_index = {entry["index"]: entry for entry in result.colors}
    assert (by_index[1]["r"], by_index[1]["g"], by_index[1]["b"]) == BG
    assert (by_index[0]["r"], by_index[0]["g"], by_index[0]["b"]) == FG
    assert result.raw_main_changed is True


def test_x_swap_from_active_bg_flips_back_to_fg():
    c = _seeded_coordinator(active=1)
    result = c.ingest_poll(PhysicalPaletteSnapshot(FG, BG))
    assert result.active_slot_changed is True
    assert result.active_slot == 0
    by_index = {entry["index"]: entry for entry in result.colors}
    assert (by_index[0]["r"], by_index[0]["g"], by_index[0]["b"]) == FG
    assert (by_index[1]["r"], by_index[1]["g"], by_index[1]["b"]) == BG


def test_x_swap_clears_old_transparent_highlight():
    c = _seeded_coordinator(active=0)
    c.ingest_poll(PhysicalPaletteSnapshot(FG, BG, main_transparent=True))
    result = c.ingest_poll(PhysicalPaletteSnapshot(BG, FG))
    assert result.active_slot == 1
    assert (0, False) in result.transparent_updates


def test_equal_colours_are_not_mistaken_for_a_swap():
    c = _seeded_coordinator(active=0)
    # Both slots hold the same colour: the pair cannot reveal an X swap.
    result = c.ingest_poll(PhysicalPaletteSnapshot(FG, FG))
    assert result.active_slot_changed is False
    assert result.active_slot == 0


def test_partial_snapshot_never_detects_a_swap():
    c = _seeded_coordinator()
    result = c.ingest_poll(PhysicalPaletteSnapshot(BG, None))
    assert result.active_slot_changed is False
    assert result.active_slot == 0


def test_transparent_active_snapshot_never_detects_a_swap():
    """While transparent, main's RGB is meaningless: no swap inference."""
    c = _seeded_coordinator()
    result = c.ingest_poll(
        PhysicalPaletteSnapshot(BG, FG, main_transparent=True))
    # SAI2 forces opaque on X, so a transparent read cannot be a swap; the RGB
    # bytes are meaningless while transparent and must not flip the highlight.
    assert result.active_slot_changed is False
    assert result.active_slot == 0
    assert result.raw_main_changed is False


def test_inactive_slot_never_carries_transparent_key():
    c = _seeded_coordinator()
    result = c.ingest_poll(
        PhysicalPaletteSnapshot(FG, BG, main_transparent=True))
    inactive = [entry for entry in result.colors if entry["index"] == 1]
    assert inactive and "transparent" not in inactive[0]


def test_unsupported_transparency_omits_key_and_updates():
    c = _seeded_coordinator()
    result = c.ingest_poll(
        PhysicalPaletteSnapshot(FG, BG, main_transparent=True),
        supports_transparent=False,
    )
    assert all("transparent" not in entry for entry in result.colors)
    assert result.transparent_updates == []


def test_reset_clears_initialised_mapping():
    c = _seeded_coordinator()
    c.reset(1)
    assert c.active_slot == 1
    result = c.ingest_poll(PhysicalPaletteSnapshot(FG, BG))
    assert result.active_slot_changed is False
    assert result.colors[0]["index"] == 1


def test_plan_write_inactive_slot_updates_sub_without_activating():
    red = (255, 0, 0)
    blue = (0, 0, 255)
    green = (0, 255, 0)
    c = SwapSlotCoordinator()
    seed = c.seed_palette(red, blue, active_slot=0)
    c.commit_write(seed)

    plan = c.plan_write(1, green, activate=False)
    assert plan.target_active_slot == 0
    assert plan.write_main is False
    assert plan.write_sub is True
    assert plan.main_rgb is None
    assert plan.sub_rgb == green
    assert plan.swap_picker is False
    assert plan.is_noop is False

    c.commit_write(plan)
    assert c.active_slot == 0
    assert c._raw_main == red
    assert c._raw_sub == green
    assert c._slot_rgb == {0: red, 1: green}

    # Transparent inactive write is a no-op and never flips active slot.
    tplan = c.plan_write(1, green, transparent=True, activate=False)
    assert tplan.is_noop is True
    assert tplan.target_active_slot == 0


def test_inactive_write_before_initialization_does_not_skip_first_poll():
    green = (0, 255, 0)
    red = (255, 0, 0)
    blue = (0, 0, 255)
    c = SwapSlotCoordinator()
    plan = c.plan_write(1, green, activate=False)
    c.commit_write(plan)
    assert c._initialized is False

    result = c.ingest_poll(PhysicalPaletteSnapshot(red, blue))
    assert result.active_slot == 0
    assert result.active_slot_changed is False
    assert result.colors == [
        {"r": red[0], "g": red[1], "b": red[2], "index": 0, "transparent": False},
        {"r": blue[0], "g": blue[1], "b": blue[2], "index": 1},
    ]
