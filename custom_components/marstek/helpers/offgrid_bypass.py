"""Detect off-grid output that the grid feeds through the bypass relay.

Venus A/E firmware that omits ``bat_power`` gets battery power from the AC
balance ``pv - ongrid - offgrid`` (see ``pymarstek.data_parser``). That holds
while the battery feeds the off-grid (EPS) socket. While the grid is present
in UPS mode, a Venus E 3.0 on firmware 401 passes the grid straight through
to that socket instead: ``ongrid_power`` stays 0, ``offgrid_power`` shows the
load, the SoC stays at 100%, and the Energy.GetData discharge counter does not
move. The balance then reports the whole load as battery discharge.

The detector uses the Energy.GetData lifetime discharge counter as evidence.
Off-grid energy the balance assigns to the battery is integrated per poll. When
that sum reaches ``BYPASS_EVIDENCE_WH`` and the discharge counter has not moved
by more than export to the grid explains, the off-grid load is treated as grid
bypass and left out of the balance. The flag clears as soon as the counter
moves by more than export explains, or the SoC falls ``BYPASS_SOC_DROP``
points below its highest value since the flag was set, so a real grid outage
switches back to the balance.

Firmware without Energy.GetData keeps the plain balance. No extra UDP traffic
is sent; the detector reads values the poll already has.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

OFFGRID_BYPASS_KEY: Final = "offgrid_bypass"

# Energy.GetData counts in 0.01 kWh, so 50 Wh is five counter steps.
BYPASS_EVIDENCE_WH: Final = 50.0
# Counter growth beyond what export explains, in Wh, that means the battery
# fed the off-grid socket: one counter step.
DISCHARGE_MARGIN_WH: Final = 10.0
BYPASS_SOC_DROP: Final = 2.0
# Longer gaps between polls are not integrated, so a missed stretch cannot
# add evidence the device never showed.
MAX_STEP_S: Final = 300.0


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _status_from_power(battery_power: float) -> str:
    if battery_power > 0:
        return "discharging"
    if battery_power < 0:
        return "charging"
    return "idle"


@dataclass
class OffgridBypassDetector:
    """Per-device state for off-grid bypass detection."""

    active: bool = False
    offgrid_wh: float = 0.0
    export_wh: float = 0.0
    discharge_ref_kwh: float | None = None
    soc_peak: float | None = None
    last_at: float | None = None

    def reset(self) -> None:
        """Forget all evidence."""
        self.active = False
        self.offgrid_wh = 0.0
        self.export_wh = 0.0
        self.discharge_ref_kwh = None
        self.soc_peak = None
        self.last_at = None

    def apply(self, status: dict[str, Any], now: float) -> None:
        """Update the evidence from one poll and correct ``status`` in place.

        ``status`` must already hold the Energy.GetData counters for this poll.
        """
        discharge = _number(status.get("energy_total_discharge"))
        if status.get("battery_power_derived") is not True or discharge is None:
            # Native bat_power, or no counter to check against.
            self.reset()
            status[OFFGRID_BYPASS_KEY] = False
            return
        if status.get("es_status_fresh") is False:
            # Carried readings: keep the evidence, add nothing, and leave the
            # carried (already corrected) battery power alone.
            status[OFFGRID_BYPASS_KEY] = self.active
            return

        pv = _number(status.get("pv_power")) or 0.0
        ongrid = _number(status.get("ongrid_power")) or 0.0
        offgrid = _number(status.get("offgrid_power")) or 0.0
        soc = _number(status.get("battery_soc"))

        step_s = 0.0
        if self.last_at is not None:
            step_s = min(max(now - self.last_at, 0.0), MAX_STEP_S)
        self.last_at = now
        step_h = step_s / 3600.0
        if ongrid > 0:
            self.export_wh += ongrid * step_h
        if offgrid > 0 and pv <= 0:
            self.offgrid_wh += offgrid * step_h

        if self.discharge_ref_kwh is None or discharge < self.discharge_ref_kwh:
            # First reading, or a counter reset: start over from here.
            self.discharge_ref_kwh = discharge
            self.export_wh = 0.0
            self.offgrid_wh = 0.0
            self.active = False
        elif discharge > self.discharge_ref_kwh:
            grew_wh = (discharge - self.discharge_ref_kwh) * 1000.0
            if grew_wh - self.export_wh >= DISCHARGE_MARGIN_WH:
                # The battery fed the off-grid socket.
                self.active = False
                self.offgrid_wh = 0.0
            self.discharge_ref_kwh = discharge
            self.export_wh = 0.0

        if self.active and soc is not None and self.soc_peak is not None:
            if soc > self.soc_peak:
                self.soc_peak = soc
            elif self.soc_peak - soc >= BYPASS_SOC_DROP:
                self.active = False
                self.offgrid_wh = 0.0

        if not self.active and self.offgrid_wh >= BYPASS_EVIDENCE_WH:
            self.active = True
            self.soc_peak = soc

        status[OFFGRID_BYPASS_KEY] = self.active
        if not self.active:
            return
        # API sign: + charging. The off-grid load is not part of the battery
        # flow while the grid feeds it.
        battery_power = -(pv - ongrid)
        if battery_power == 0:
            battery_power = 0  # avoid -0.0 and keep the int type for idle
        status["battery_power"] = battery_power
        status["battery_status"] = _status_from_power(battery_power)
