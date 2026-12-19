"""The charging overhead, and the slower rate for a car that is on but not moving."""

import pytest
from bsp.charge_overhead import STEADY_FOR, ChargeOverhead, SteadyPower
from bsp.charge_tracker import Bands, ChargeTracker
from bsp.modes import BYD_DEFAULTS, Intervals, Mode, Settings, pick_originals
from bsp.signals import charge_power_w
from bsp.still import STILL_AFTER, StillCheck

# ---------- overhead ----------


def test_first_samples_give_the_overhead_at_any_power():
    # A Sealion 7 at 2.9 kW, 30 Nov to 3 Dec 2026: 2880 W at the wall, 2590 W into the battery.
    overhead = ChargeOverhead()
    assert overhead.watts_at(2880) is None
    assert overhead.sample(2880, 2590)
    assert overhead.watts_at(2880) == pytest.approx(290)
    # One power only: no share can be told, so the same at any power.
    assert overhead.watts_at(7000) == pytest.approx(290)
    assert not overhead.settled
    assert overhead.sample(2880, 2580)
    assert overhead.sample(2880, 2600)
    assert overhead.settled


def test_a_fixed_part_and_a_share_from_charges_at_different_powers():
    # Measured on the Sealion 7, 30 Nov to 6 Dec 2026: about 250 W plus 4.6 %.
    overhead = ChargeOverhead()
    for _ in range(10):
        for charger_w in (2500, 2900, 6500, 7500):
            overhead.sample(charger_w, charger_w - (250 + 0.046 * charger_w))
    fixed, share = overhead.fit()
    assert fixed == pytest.approx(250, abs=1)
    assert share == pytest.approx(0.046, abs=0.001)
    assert overhead.watts_at(2500) == pytest.approx(365, abs=2)
    assert overhead.watts_at(7500) == pytest.approx(595, abs=2)


def test_once_settled_a_sample_far_from_the_fit_is_ignored():
    overhead = ChargeOverhead()
    for _ in range(3):
        overhead.sample(2880, 2580)
    # A reading from before the power changed: 900 W off.
    assert not overhead.sample(2880, 1980)
    assert overhead.watts_at(2880) == pytest.approx(300)


@pytest.mark.parametrize(
    ("charger_w", "battery_w"),
    [
        (None, 2590),
        (2880, None),
        # A trickle: the car's reading is too coarse.
        (800, 600),
        # The battery taking more than the charger gives: a reading from before a change.
        (2880, 3000),
        # Half the power or over 1.5 kW is a mismatch, not an overhead.
        (2880, 1200),
        (11000, 9000),
    ],
)
def test_samples_that_are_not_an_overhead_are_ignored(charger_w, battery_w):
    overhead = ChargeOverhead()
    assert not overhead.sample(charger_w, battery_w)
    assert overhead.watts_at(2880) is None


def test_stored_overhead_round_trips_and_older_models_are_dropped():
    overhead = ChargeOverhead()
    for charger_w in (2500, 7500):
        overhead.sample(charger_w, charger_w - 400)
    again = ChargeOverhead(overhead.to_store())
    assert again.watts_at(5000) == pytest.approx(overhead.watts_at(5000), abs=0.5)
    # 0.3.0b5's one value and the first fitted model were learned without the steady check.
    assert ChargeOverhead({"charger": "x", "watts": 460}).watts_at(2900) is None
    old = {key: value for key, value in overhead.to_store().items() if key != "v"}
    assert ChargeOverhead(old).watts_at(2900) is None
    assert ChargeOverhead({"v": 2, "n": "bad"}).watts_at(2900) is None


def test_battery_power_is_the_charger_less_the_overhead():
    assert ChargeOverhead().battery_w(2880) == 2880
    overhead = ChargeOverhead()
    overhead.sample(2880, 2580)
    assert overhead.battery_w(2880) == pytest.approx(2580)
    assert overhead.battery_w(200) == 0


def test_steady_power():
    steady = SteadyPower()
    assert not steady.steady(1000)
    steady.power(0, 2880)
    # Small wobbles keep it steady.
    steady.power(60, 2900)
    steady.power(120, 2850)
    assert not steady.steady(STEADY_FOR - 1)
    assert steady.steady(STEADY_FOR)
    # A cloud: the power drops by a third, and it starts again.
    steady.power(300, 1900)
    assert not steady.steady(300 + STEADY_FOR - 1)
    assert steady.steady(300 + STEADY_FOR)
    steady.power(600, None)
    assert not steady.steady(10_000)


def test_charge_power_takes_the_overhead_off_the_charger_only():
    kwargs = {"cable_connected": True, "car_says": True, "min_power_w": 300}
    assert charge_power_w(2880, 2590, overhead_w=300, **kwargs) == 2580
    # A public charge: the car's own battery power is already what reaches the battery.
    assert charge_power_w(None, 7000, overhead_w=300, **kwargs) == 7000


def test_rescale_moves_prior_and_learned_values():
    tracker = ChargeTracker(Bands(0.94, 1.0))
    tracker.learned = {}
    tracker.rescale(0.9)
    assert tracker.prior.below == pytest.approx(0.846)
    assert tracker.prior.above == pytest.approx(0.9)


# ---------- on but not moving ----------


def test_still_after_ten_minutes_without_moving():
    still = StillCheck()
    assert not still.still(1000)
    still.moved(0)
    still.reading(60, odometer=12345, speed=0)
    assert not still.still(STILL_AFTER - 1)
    still.reading(STILL_AFTER, odometer=12345, speed=0)
    assert still.still(STILL_AFTER)


def test_moving_again_ends_it():
    still = StillCheck()
    still.moved(0)
    still.reading(0, odometer=12345, speed=None)
    assert still.still(STILL_AFTER)
    # The odometer changed.
    still.reading(STILL_AFTER + 60, odometer=12346, speed=None)
    assert not still.still(STILL_AFTER + 60)
    assert still.still(2 * STILL_AFTER + 60)
    # Or a reading shows speed.
    still.reading(3 * STILL_AFTER, odometer=12346, speed=12)
    assert not still.still(3 * STILL_AFTER)


def test_still_intervals_and_originals():
    settings = Settings()
    assert settings.intervals(Mode.DRIVING, still=True) == Intervals(300, 300)
    assert settings.intervals(Mode.DRIVING) == Intervals(60, 120)
    # Only driving has a still rate.
    assert settings.intervals(Mode.PARKED, still=True) == settings.intervals(Mode.PARKED)
    # Our own still rate is never taken for the user's originals (300 s is also BYD's default).
    settings = Settings(still_telemetry=400)
    assert pick_originals(Intervals(400, 400), settings) == BYD_DEFAULTS


def test_a_slow_charge_counts_after_only_fast_ones():
    # Fitted from overnight charges at 6 to 7 kW only: no share, about 600 W at any power.
    overhead = ChargeOverhead()
    for charger_w in (6200, 7000, 6500, 7000):
        overhead.sample(charger_w, charger_w - 600)
    # A 2 kW solar charge really has about 280 W: far from the fit, but no fast charge can
    # judge it, so it counts and the share starts to show.
    assert overhead.sample(2000, 1720)
    assert overhead.watts_at(2000) < 600
    # Near the powers seen, a far-off sample is still ignored.
    assert not overhead.sample(6800, 6800 - 1000)
