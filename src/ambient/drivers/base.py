"""Driver interface shared by all devices."""

import math
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, ClassVar

from ambient.config import DeviceConfig
from ambient.effects import DEFAULT_FPS, AnyEffect, Frame, Timeline, render

# Opaque, JSON-serializable per-driver state, so it can be persisted as a baseline.
DeviceState = dict[str, Any]

FADE_FPS = 30


class DriverError(Exception):
    """A device is misconfigured, unreachable, or rejected a request."""


@dataclass(frozen=True, slots=True)
class DiscoveredDevice:
    driver: str
    name: str
    host: str
    port: int
    details: dict[str, str] = field(default_factory=dict)


class Capability(Enum):
    COLOR = auto()
    BRIGHTNESS = auto()
    READ_STATE = auto()
    PER_ZONE = auto()
    NATIVE_TEMP_EFFECT = auto()


class Driver(ABC):
    """Base class for device drivers, registered under the ``ambient.drivers`` entry point group.

    The default :meth:`play` renders the effect to frames and calls :meth:`apply_frame`
    in real time. Drivers with a native temporary-effect feature can override it.
    """

    name: ClassVar[str]
    capabilities: ClassVar[frozenset[Capability]]
    # Frame rate for rendered effects. Networked devices use less to stay within request latency.
    fps: ClassVar[int] = DEFAULT_FPS
    # What the user must do on the device while :meth:`pair` waits.
    pairing_hint: ClassVar[str] = ""

    def __init__(
        self,
        device_id: str,
        config: DeviceConfig,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.device_id = device_id
        self.config = config
        self._sleep = sleep
        self._clock = clock

    def connect(self) -> None:  # noqa: B027 - optional hook
        pass

    @abstractmethod
    def snapshot(self) -> DeviceState: ...

    def prepare(self, state: DeviceState, effects: list[AnyEffect]) -> None:  # noqa: B027
        """Do slow setup for ``effects`` before the start shared with other devices.

        ``state`` is what :meth:`restore` will get. Devices get ready at different times,
        so this should change what they show as little as possible.
        """

    @abstractmethod
    def apply_frame(self, frame: Frame) -> None: ...

    @abstractmethod
    def restore(self, state: DeviceState) -> None: ...

    def close(self) -> None:  # noqa: B027 - optional hook
        pass

    @classmethod
    def discover(cls, timeout: float) -> list[DiscoveredDevice]:
        """Find devices on the network or bus. Drivers without discovery return nothing."""
        return []

    def pair(self, timeout: float) -> dict[str, Any]:
        """Obtain credentials, returned as config fields to store for this device."""
        raise DriverError(f"the {self.name} driver doesn't need pairing")

    def show_previous(self, state: DeviceState, level: float) -> None:  # noqa: B027
        """Show the lights saved in ``state``, dimmed to ``level`` (0-1).

        Only called between :meth:`prepare` and :meth:`restore`. Devices that can't are left as
        they are, so they switch at once while others fade.
        """

    def fade_previous(
        self, state: DeviceState, duration: float, start: float | None = None, *, out: bool
    ) -> None:
        """Dim the previous lights to dark (``out``) or bring them back, over ``duration``."""
        if start is None:
            start = self._clock()
        steps = max(1, round(duration * FADE_FPS))
        for step in range(1, steps + 1):
            due = start + duration * (step - 1) / steps
            if step < steps and self._clock() >= due + duration / steps:
                continue
            self._wait_until(due)
            # Raised cosine, like a pulse: smooth at both ends.
            level = (1 - math.cos(math.pi * step / steps)) / 2
            self.show_previous(state, 1 - level if out else level)
        self._wait_until(start + duration)

    def timeline(self, effect: AnyEffect) -> Timeline:
        """The frames :meth:`play` applies. Drivers can adjust them, e.g. to add fading."""
        return render(effect, self.fps)

    def play(self, effect: AnyEffect, start: float | None = None) -> None:
        """Play ``effect``, blocking until it finishes.

        ``start`` is when it began on this driver's clock, for devices playing in sync: one that
        is behind skips frames instead of finishing late. Defaults to now.
        """
        timeline = self.timeline(effect)
        frames = timeline.frames
        if start is None:
            start = self._clock()
        for i, frame in enumerate(frames):
            # A slow device can fall behind; skip frames whose successor is already due so the
            # effect keeps its length instead of stretching. The last frame is always shown.
            if i + 1 < len(frames) and self._clock() >= start + frames[i + 1].t:
                continue
            self._wait_until(start + frame.t)
            self.apply_frame(frame)
        self._wait_until(start + timeline.duration)

    def _wait_until(self, deadline: float) -> None:
        remaining = deadline - self._clock()
        if remaining > 0:
            self._sleep(remaining)
