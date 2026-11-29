"""Windows audio endpoint helper: mute for the cable output.

pycaw is optional: without it the window still runs, the mute item is disabled
and the app logs a hint. All calls are made from the Tk main thread, so the COM
interfaces live in the same apartment as the caller.
"""

from __future__ import annotations

try:
    from pycaw.constants import AudioDeviceState
    from pycaw.pycaw import AudioUtilities

    AVAILABLE = True
except Exception:  # noqa: BLE001 - optional dependency, any import error disables it
    AudioUtilities = None  # type: ignore[assignment]
    AudioDeviceState = None  # type: ignore[assignment]
    AVAILABLE = False


class EndpointControl:
    """One playback endpoint: find it by name, read and set its mute state."""

    def __init__(self) -> None:
        self._device = None

    @property
    def bound(self) -> bool:
        """True when an endpoint is selected."""
        return self._device is not None

    def resolve(self, wanted: str) -> bool:
        """Bind to the endpoint whose name matches `wanted` (exact, then part).

        Returns False when pycaw is missing or the device is not there; the
        caller keeps working, only mute is unavailable.
        """
        self._device = None
        if not AVAILABLE or not wanted.strip():
            return False

        try:
            devices = AudioUtilities.GetAllDevices()
        except Exception:  # noqa: BLE001 - COM failure: mute stays off
            return False

        want = wanted.casefold().strip()
        active = []
        for device in devices:
            try:
                name = device.FriendlyName
            except Exception:  # noqa: BLE001 - a dead endpoint, skip it
                continue
            state = getattr(device, "state", None)
            if AudioDeviceState is not None and state is not None:
                try:
                    if state != AudioDeviceState.Active:
                        continue
                except Exception:  # noqa: BLE001 - unknown enum shape
                    pass
            active.append((name, device))

        if not active:
            # State filtering did not match (a different pycaw version): try
            # every endpoint rather than refusing to mute.
            for device in devices:
                try:
                    active.append((device.FriendlyName, device))
                except Exception:  # noqa: BLE001
                    continue

        chosen = next((d for name, d in active if name.casefold() == want), None)
        if chosen is None:
            chosen = next((d for name, d in active if want in name.casefold()), None)
        if chosen is None:
            return False

        self._device = chosen
        return True

    def muted(self) -> bool | None:
        if self._device is None:
            return None
        try:
            return bool(self._device.EndpointVolume.GetMute())
        except Exception:  # noqa: BLE001
            return None

    def set_muted(self, muted: bool) -> bool:
        if self._device is None:
            return False
        try:
            self._device.EndpointVolume.SetMute(1 if muted else 0, None)
            return True
        except Exception:  # noqa: BLE001
            return False
