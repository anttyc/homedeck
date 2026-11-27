"""Map D200X dial events to Home Assistant service calls.

Configuration (assets/configuration.yml):

    dials:
      - dial: 1                       # 1 = leftmost
        entity_id: light.living_room
        step: 5                       # brightness % per detent (default 5)
        min_interval: 1.2             # seconds between calls to this light
                                      # (default: top-level dial_min_interval, itself 1.2)
        press_action:                 # optional, same shape as a button tap_action
          action: light.toggle

Rotating sends ``light.turn_on`` with ``brightness_pct`` (0 turns the light
off) through a per-light CoalescingThrottle.
"""
from __future__ import annotations

import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .devices.ulanzi_d200x import DialAction, DialEvent
from .throttle import DEFAULT_MIN_INTERVAL, CoalescingThrottle

DEFAULT_STEP = 5
# After this long without input, re-read the light's brightness from HA
# instead of continuing from our own last target.
RESYNC_AFTER = 3.0


@dataclass
class DialActionConfig:
    action: str
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DialConfig:
    dial: int
    entity_id: str
    step: int = DEFAULT_STEP
    min_interval: Optional[float] = None  # None = global dial_min_interval
    name: Optional[str] = None  # readout label; default: HA friendly_name
    press_action: Optional[DialActionConfig] = None

    def __post_init__(self):
        if isinstance(self.press_action, dict):
            self.press_action = DialActionConfig(**self.press_action)
        if self.press_action is not None:
            self.press_action.data.setdefault('entity_id', self.entity_id)


@dataclass(frozen=True)
class ServiceCall:
    domain: str
    service: str
    service_data: Dict[str, Any]


def current_brightness_pct(state: Optional[dict]) -> int:
    """Brightness of a light as 0-100 from an HA state object (off/unknown = 0)."""
    if not state or state.get('state') != 'on':
        return 0
    brightness = (state.get('attributes') or {}).get('brightness')
    if brightness is None:
        return 100  # on, but not dimmable / not reported
    return max(0, min(100, round(brightness * 100 / 255)))


class DialController:
    def __init__(
        self,
        *,
        configs: List[DialConfig],
        throttle: CoalescingThrottle,
        get_state: Callable[[str], Optional[dict]],
        clock: Callable[[], float] = time.monotonic,
        on_target: Optional[Callable[[DialConfig, int], None]] = None,
    ):
        self._on_target = on_target
        self._configs = {c.dial: c for c in configs}
        self._throttle = throttle
        self._get_state = get_state
        self._clock = clock

        self._targets: Dict[str, int] = {}
        self._last_input: Dict[str, float] = {}

    @staticmethod
    def from_config(raw: Optional[list], *, default_min_interval: float = DEFAULT_MIN_INTERVAL, **kwargs) -> 'DialController':
        configs = [DialConfig(**c) for c in (raw or [])]
        for config in configs:
            if config.min_interval is None:
                config.min_interval = default_min_interval
        return DialController(configs=configs, **kwargs)

    def label(self, config: DialConfig) -> str:
        if config.name:
            return config.name
        state = self._get_state(config.entity_id) or {}
        return (state.get('attributes') or {}).get('friendly_name') or config.entity_id

    def get_config(self, dial: int) -> Optional[DialConfig]:
        return self._configs.get(dial)

    def target(self, entity_id: str) -> Optional[int]:
        return self._targets.get(entity_id)

    def handle(self, action: DialAction) -> Optional[ServiceCall]:
        """Process one dial event; returns the ServiceCall submitted to the throttle (if any)."""
        config = self._configs.get(action.dial)
        if not config:
            return None

        entity_id = config.entity_id
        now = self._clock()

        if action.event in (DialEvent.ROTATE_LEFT, DialEvent.ROTATE_RIGHT):
            last = self._last_input.get(entity_id)
            if last is None or now - last > RESYNC_AFTER or entity_id not in self._targets:
                base = current_brightness_pct(self._get_state(entity_id))
            else:
                base = self._targets[entity_id]

            self._last_input[entity_id] = now
            target = max(0, min(100, base + action.delta * config.step))
            if self._on_target:
                # Local feedback right away (also at the 0/100 limits); the HA call below is throttled
                try:
                    self._on_target(config, target)
                except Exception:
                    traceback.print_exc()

            if target == base and entity_id in self._targets:
                return None  # already at 0 or 100

            self._targets[entity_id] = target
            call = ServiceCall('light', 'turn_on', {'entity_id': entity_id, 'brightness_pct': target})
        elif action.event == DialEvent.PRESS and config.press_action:
            domain, service = config.press_action.action.split('.', 1)
            call = ServiceCall(domain, service, dict(config.press_action.data))
            # The light's brightness will change outside our tracking: re-read next time
            self._last_input.pop(entity_id, None)
            self._targets.pop(entity_id, None)
        else:
            # PRESSED_ROTATE has no direction info; nothing to do by default
            return None

        self._throttle.submit(entity_id, call, min_interval=config.min_interval)
        return call
