"""Off-grid load fed by the grid through the bypass relay (UPS mode)."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.marstek.helpers.offgrid_bypass import (
    BYPASS_EVIDENCE_WH,
    MAX_STEP_S,
    OFFGRID_BYPASS_KEY,
    OffgridBypassDetector,
)
from tests.test_energy_get_data import _client, _entry, _setup

POLL_S = 30.0


def _status(
    *,
    offgrid: float = 200,
    ongrid: float = 0,
    pv: float = 0,
    soc: float = 100,
    discharge: float | None = 0.0,
    derived: bool = True,
    fresh: bool = True,
) -> dict[str, Any]:
    """One poll shaped like a Venus E 3.0 on firmware 401 in UPS mode."""
    raw = pv - ongrid - offgrid
    battery_power = -raw
    status: dict[str, Any] = {
        "battery_soc": soc,
        "battery_power": battery_power,
        "battery_power_derived": derived,
        "battery_status": (
            "discharging" if battery_power > 0 else "charging" if battery_power < 0 else "idle"
        ),
        "ongrid_power": ongrid,
        "offgrid_power": offgrid,
        "pv_power": pv,
        "es_status_fresh": fresh,
    }
    if discharge is not None:
        status["energy_total_discharge"] = discharge
    return status


def _polls_to_flag(offgrid: float) -> int:
    """Polls after the first one until the evidence threshold is reached."""
    needed_s = BYPASS_EVIDENCE_WH / offgrid * 3600
    return int(-(-needed_s // POLL_S))


def _run(detector: OffgridBypassDetector, polls: int, start: float = 0.0, **kwargs: Any):
    """Apply ``polls`` identical polls and return the last status and time."""
    now = start
    status: dict[str, Any] = {}
    for _ in range(polls):
        status = _status(**kwargs)
        detector.apply(status, now)
        now += POLL_S
    return status, now


def test_grid_fed_offgrid_load_becomes_idle_after_evidence() -> None:
    """The balance shows discharge until the counter proves it wrong."""
    detector = OffgridBypassDetector()
    polls = _polls_to_flag(200)
    status, _ = _run(detector, polls)
    assert status[OFFGRID_BYPASS_KEY] is False
    assert status["battery_power"] == 200
    assert status["battery_status"] == "discharging"

    status, _ = _run(detector, 2, start=polls * POLL_S)
    assert status[OFFGRID_BYPASS_KEY] is True
    assert status["battery_power"] == 0
    assert status["battery_status"] == "idle"
    # The off-grid reading itself is left alone.
    assert status["offgrid_power"] == 200


def test_grid_top_up_reads_as_full_charge_power_while_bypassed() -> None:
    """The hourly top-up from the grid is charge power, not charge minus load."""
    detector = OffgridBypassDetector()
    _, now = _run(detector, _polls_to_flag(200) + 2)
    status = _status(ongrid=-1990)
    detector.apply(status, now)
    assert status[OFFGRID_BYPASS_KEY] is True
    assert status["battery_power"] == -1990
    assert status["battery_status"] == "charging"


def test_discharge_counter_growth_clears_bypass() -> None:
    """A grid outage moves the counter, and the balance is used again."""
    detector = OffgridBypassDetector()
    _, now = _run(detector, _polls_to_flag(200) + 2)
    status = _status(discharge=0.01)
    detector.apply(status, now)
    assert status[OFFGRID_BYPASS_KEY] is False
    assert status["battery_power"] == 200
    assert status["battery_status"] == "discharging"


def test_counter_growth_explained_by_export_keeps_bypass() -> None:
    """Discharge to the grid moves the counter without clearing the flag."""
    detector = OffgridBypassDetector()
    _, now = _run(detector, _polls_to_flag(200) + 2)
    # 800 W export for 60 s is about 13 Wh; the counter moves one step.
    _, now = _run(detector, 2, start=now, ongrid=800)
    status = _status(ongrid=800, discharge=0.01)
    detector.apply(status, now)
    assert status[OFFGRID_BYPASS_KEY] is True
    assert status["battery_power"] == 800
    assert status["battery_status"] == "discharging"


def test_soc_drop_clears_bypass() -> None:
    """A falling SoC clears the flag even before the counter moves."""
    detector = OffgridBypassDetector()
    _, now = _run(detector, _polls_to_flag(200) + 2)
    status, now = _run(detector, 1, start=now, soc=99)
    assert status[OFFGRID_BYPASS_KEY] is True
    status, _ = _run(detector, 1, start=now, soc=98)
    assert status[OFFGRID_BYPASS_KEY] is False
    assert status["battery_power"] == 200


def test_soc_peak_follows_top_up() -> None:
    """Standby dips to 99% and top-ups back to 100% keep the flag."""
    detector = OffgridBypassDetector()
    _, now = _run(detector, _polls_to_flag(200) + 2)
    for soc in (99, 100, 99, 100, 99):
        status, now = _run(detector, 1, start=now, soc=soc)
        assert status[OFFGRID_BYPASS_KEY] is True


def test_counter_reset_starts_over() -> None:
    """A lifetime counter that goes backwards drops the evidence."""
    detector = OffgridBypassDetector()
    _, now = _run(detector, _polls_to_flag(200) + 2, discharge=5.0)
    status, _ = _run(detector, 1, start=now, discharge=0.0)
    assert status[OFFGRID_BYPASS_KEY] is False
    assert status["battery_power"] == 200


@pytest.mark.parametrize(
    "kwargs",
    [
        {"discharge": None},
        {"derived": False},
    ],
)
def test_no_counter_or_native_power_leaves_status_alone(kwargs: dict[str, Any]) -> None:
    """Without Energy.GetData or with a device bat_power nothing changes."""
    detector = OffgridBypassDetector()
    status, _ = _run(detector, _polls_to_flag(200) + 5, **kwargs)
    assert status[OFFGRID_BYPASS_KEY] is False
    assert status["battery_power"] == 200
    assert detector.offgrid_wh == 0.0


def test_carried_poll_adds_no_evidence() -> None:
    """A poll whose ES.GetStatus did not answer is not integrated."""
    detector = OffgridBypassDetector()
    status, _ = _run(detector, _polls_to_flag(200) + 5, fresh=False)
    assert status[OFFGRID_BYPASS_KEY] is False
    assert detector.offgrid_wh == 0.0


def test_pv_covered_offgrid_load_adds_no_evidence() -> None:
    """With PV producing, the off-grid load may come from PV, so it is not counted."""
    detector = OffgridBypassDetector()
    status, _ = _run(detector, _polls_to_flag(200) + 5, pv=300)
    assert status[OFFGRID_BYPASS_KEY] is False
    assert detector.offgrid_wh == 0.0


def test_long_gap_between_polls_is_capped() -> None:
    """A stretch without polls cannot add more than one capped step."""
    detector = OffgridBypassDetector()
    detector.apply(_status(), 0.0)
    detector.apply(_status(), 10_000.0)
    assert detector.offgrid_wh == pytest.approx(200 * MAX_STEP_S / 3600)
    assert detector.active is False


async def test_coordinator_applies_bypass_to_published_sensors(hass: HomeAssistant) -> None:
    """The coordinator runs the detector after Energy.GetData on every poll."""
    entry = _entry(version=401)
    client = _client(supported=True)
    client.energy_state["energy"]["total_discharge"] = 0
    ups_status = _status()
    client.get_device_status.return_value = ups_status
    client.get_device_status.side_effect = None
    await _setup(hass, entry, client)
    coordinator = entry.runtime_data.coordinator
    assert coordinator.data["battery_status"] == "discharging"
    assert coordinator.data[OFFGRID_BYPASS_KEY] is False

    # Enough off-grid energy has passed with the counter standing still.
    coordinator._offgrid_bypass.offgrid_wh = BYPASS_EVIDENCE_WH
    client.get_device_status.return_value = _status()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.data[OFFGRID_BYPASS_KEY] is True
    assert coordinator.data["battery_power"] == 0
    assert coordinator.data["battery_status"] == "idle"
    assert hass.states.get("sensor.venus_e_3_0_battery_status").state == "idle"
