"""The part of the charger's power that does not reach the battery. Pure logic, no Home Assistant.

While charging, the car's onboard charger, pumps and electronics take a few hundred watts plus
a share of the power (charger losses). A Sealion 7 measured about 250 W plus 4.6 % of the
charger's power, 30 Nov to 6 Dec 2026: 325 W at 2.5 kW (13 %), 594 W at 7.5 kW (8 %). So energy
per 1% measured at the wall changes with the charge rate; at the battery it does not. The charge
tracker counts the charger's power less this overhead, and learns energy per 1% at the battery.

It is measured at every car reading during a charge: the charger's power less the battery
power the car reports. The fixed part and the share are fitted to those samples (a straight
line, older samples counting less), once charges at different powers have been seen; until
then the samples' average is used at any power. Readings taken while the power changes are
far off (the car measured a moment before or after the charger's reading): only readings
after the charger's power has held steady for STEADY_FOR count (see SteadyPower), and once
settled a sample far from the fit is ignored. On 6 Dec 2026 a cloudy solar charge without
that check put the fit at 643 W with no share.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

# Samples need a real charge: at a trickle the car's own reading is too coarse.
MIN_SAMPLE_CHARGER_W = 1000.0
# Larger is not an overhead but a mismatch (a reading from before the power changed, say).
MAX_OVERHEAD_W = 1500.0
MAX_OVERHEAD_SHARE = 0.5
# Each sample counts this much less than the one after it (a memory of about 50 samples).
DECAY = 0.98
# Samples before the estimate is trusted: to move values learned at the wall over, and to
# drop samples far from it.
SETTLED_SAMPLES = 3
OUTLIER_W = 300.0
# The spread of charge power (standard deviation, W) needed to fit the share; less and the
# average is used at any power.
MIN_POWER_SPREAD_W = 700.0
MAX_SHARE = 0.15

_KEYS = ("n", "sx", "sy", "sxx", "sxy")
# Stored models from before the steady check are dropped.
MODEL_VERSION = 2
# Seconds the charger's power must hold within STEADY_TOLERANCE before a reading counts.
STEADY_FOR = 180
STEADY_TOLERANCE = 0.05


class ChargeOverhead:
    """The charging overhead, None until a charge has measured it."""

    def __init__(self, stored: Mapping[str, Any] | None = None) -> None:
        # Decayed sums of the samples: weight, power, gap, power squared, power times gap.
        self._sums = dict.fromkeys(_KEYS, 0.0)
        if stored and stored.get("v") == MODEL_VERSION:
            try:
                self._sums = {key: float(stored[key]) for key in _KEYS}
            except (KeyError, TypeError, ValueError):
                self._sums = dict.fromkeys(_KEYS, 0.0)
        # Accepted since start (see settled).
        self.samples = 0

    def _add(self, x: float, y: float) -> None:
        s = {key: value * DECAY for key, value in self._sums.items()}
        s["n"] += 1
        s["sx"] += x
        s["sy"] += y
        s["sxx"] += x * x
        s["sxy"] += x * y
        self._sums = s

    def fit(self) -> tuple[float, float] | None:
        """The fixed part (W) and share of the charger's power, or None before any sample."""
        n = self._sums["n"]
        if n <= 0:
            return None
        mean_x = self._sums["sx"] / n
        mean_y = self._sums["sy"] / n
        var_x = max(0.0, self._sums["sxx"] / n - mean_x * mean_x)
        if math.sqrt(var_x) < MIN_POWER_SPREAD_W:
            return max(0.0, mean_y), 0.0
        share = (self._sums["sxy"] / n - mean_x * mean_y) / var_x
        share = min(MAX_SHARE, max(0.0, share))
        return max(0.0, mean_y - share * mean_x), share

    def watts_at(self, charger_w: float) -> float | None:
        """The overhead at this charger power, or None before any sample."""
        fit = self.fit()
        if fit is None:
            return None
        fixed, share = fit
        return min(MAX_OVERHEAD_W, fixed + share * max(0.0, charger_w))

    @property
    def settled(self) -> bool:
        return self.samples >= SETTLED_SAMPLES

    def sample(self, charger_w: float | None, battery_w: float | None) -> bool:
        """A car reading during a charge. Returns True if the estimate changed.

        `charger_w` is the trusted charger's power, `battery_w` the power the car says is going
        into its battery (positive), both in W.
        """
        if charger_w is None or battery_w is None or charger_w < MIN_SAMPLE_CHARGER_W:
            return False
        gap = charger_w - battery_w
        if gap < 0 or gap > min(MAX_OVERHEAD_W, charger_w * MAX_OVERHEAD_SHARE):
            return False
        expected = self.watts_at(charger_w)
        if self.settled and expected is not None and self._near_seen(charger_w):
            if abs(gap - expected) > OUTLIER_W:
                return False
            return False
        self._add(charger_w, gap)
        self.samples += 1
        return True

    def _near_seen(self, charger_w: float) -> bool:
        """Whether charges near this power were seen, so the fit can judge a sample here.

        Fitted from fast charges only, the overhead has no share yet and is too high for a
        slow one: those first slow samples must count, or the share is never learned.
        """
        n = self._sums["n"]
        mean_x = self._sums["sx"] / n
        spread = math.sqrt(max(0.0, self._sums["sxx"] / n - mean_x * mean_x))
        return abs(charger_w - mean_x) <= max(spread, MIN_POWER_SPREAD_W)

    def battery_w(self, charger_w: float) -> float:
        """The charger's power less the overhead: what reaches the battery."""
        return max(0.0, charger_w - (self.watts_at(charger_w) or 0.0))

    def to_store(self) -> dict[str, float]:
        return {"v": MODEL_VERSION, **{key: round(value, 3) for key, value in self._sums.items()}}


class SteadyPower:
    """How long the charger's power has held within STEADY_TOLERANCE of one value."""

    def __init__(self) -> None:
        self._since: float | None = None
        self._watts: float | None = None

    def power(self, now: float, watts: float | None) -> None:
        if watts is None:
            self._since = self._watts = None
            return
        if self._watts is None or abs(watts - self._watts) > STEADY_TOLERANCE * max(
            self._watts, 1.0
        ):
            self._since, self._watts = now, watts

    def steady(self, now: float) -> bool:
        return self._since is not None and now - self._since >= STEADY_FOR
