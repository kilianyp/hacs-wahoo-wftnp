"""FTMS clients for TCP and Bluetooth transports."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from math import isclose, isfinite

DataCallback = Callable[[dict[str, float]], Awaitable[None]]


class FTMSError(RuntimeError):
    """FTMS communication failed."""


@dataclass(frozen=True)
class ControlCapabilities:
    """Control settings and power limits reported by the trainer."""

    settings: frozenset[str] = frozenset()
    power_range: tuple[float, float, float] | None = None

    def validate(self, setting: str, value: float | None = None) -> None:
        if setting not in self.settings:
            raise FTMSError(f"Trainer does not support {setting}")
        if setting == "target_power" and self.power_range is not None:
            minimum, maximum, step = self.power_range
            if value is None or not isfinite(value) or not minimum <= value <= maximum:
                raise FTMSError(f"Power must be between {minimum:g} and {maximum:g} W")
            if step > 0 and not isclose(
                (value - minimum) / step, round((value - minimum) / step), abs_tol=1e-6
            ):
                raise FTMSError(f"Power must use {step:g} W steps from {minimum:g} W")
