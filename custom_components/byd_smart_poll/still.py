"""Whether a car that is on has stayed put. Pure logic, no Home Assistant imports.

A car switched on but not driven (someone waiting in it, camping, the cabin kept cool) reads as
driving, and was polled every minute: about 900 polls for one night on 29 Nov 2026. It is
awake anyway, so the polls cost little battery, but they are no use either. Once it has not
moved for STILL_AFTER, it is polled at the slower "on but not moving" rate until it moves
(the odometer changes or a reading shows speed) or a phone connects to it.
"""

from __future__ import annotations

STILL_AFTER = 600


class StillCheck:
    def __init__(self) -> None:
        self._moved_at: float | None = None
        self._odometer: float | None = None

    def moved(self, now: float) -> None:
        """The car moved, or something says it is about to (a drive started, a phone connected)."""
        self._moved_at = now

    def reading(self, now: float, *, odometer: float | None, speed: float | None) -> None:
        """A fresh reading from the car."""
        if speed is not None and speed > 0:
            self.moved(now)
        if odometer is not None:
            if self._odometer is not None and odometer != self._odometer:
                self.moved(now)
            self._odometer = odometer

    def still(self, now: float) -> bool:
        return self._moved_at is not None and now - self._moved_at >= STILL_AFTER
