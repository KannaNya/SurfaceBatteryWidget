"""Pure state, display and interval calculations (no Windows or UI imports)."""

import math
from dataclasses import dataclass


def positive_number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def format_eta(hours):
    hours = positive_number(hours)
    if hours is None:
        return "--"
    minutes = round(hours * 60)
    return "600+" if minutes >= 600 else str(minutes)


def format_charge_eta(remaining_wh, full_charge_wh, charge_rate_w):
    full = positive_number(full_charge_wh)
    try:
        remaining = float(remaining_wh)
    except (TypeError, ValueError):
        return "AC"
    if full is None or not math.isfinite(remaining) or remaining < 0:
        return "AC"
    needed = max(0.0, full - remaining)
    if needed <= 0.15:
        return "FULL"
    rate = positive_number(charge_rate_w)
    return format_eta(needed / rate) if rate else "AC"


@dataclass(frozen=True)
class SensorSample:
    observed_at: float
    wall_time: float
    battery_updated_at: float | None = None
    percent: int | None = None
    remaining_wh: float | None = None
    full_charge_wh: float | None = None
    online: bool | None = None
    charging: bool = False
    charge_rate_w: float | None = None
    discharging: bool = False
    discharge_rate_w: float | None = None
    system_watts: float | None = None
    temperature_c: float | None = None

    def battery_fresh(self, now):
        return self.battery_updated_at is not None and 0 <= now - self.battery_updated_at <= 20


@dataclass(frozen=True)
class DisplayState:
    eta: str = "--"
    watts: float | None = None
    temperature_c: float | None = None
    on_ac: bool = False
    charging: bool = False


def display_state(sample, now):
    if sample is None or not 0 <= now - sample.observed_at <= 15:
        return DisplayState()
    watts = positive_number(sample.system_watts)
    if not sample.battery_fresh(now):
        return DisplayState(watts=watts, temperature_c=sample.temperature_c)
    if sample.online:
        if sample.discharging and not sample.charging:
            # Underpowered USB-C charger / power bank (e.g., 10W): AC is online
            # but the battery is still net-discharging. Show real net drain & ETA.
            drain = positive_number(sample.discharge_rate_w) or watts
            remaining = positive_number(sample.remaining_wh)
            eta = format_eta(remaining / drain) if remaining and drain else "--"
            return DisplayState(eta, drain, sample.temperature_c, False, False)
        # Battery charge rate is not charger input power. Do not substitute
        # system draw when AC is connected but charging is paused.
        rate = positive_number(sample.charge_rate_w) if sample.charging else None
        eta = format_charge_eta(sample.remaining_wh, sample.full_charge_wh, rate)
        return DisplayState(eta, rate, sample.temperature_c, True, bool(sample.charging))
    drain = watts or positive_number(sample.discharge_rate_w)
    remaining = positive_number(sample.remaining_wh)
    eta = format_eta(remaining / drain) if remaining and drain else "--"
    return DisplayState(eta, drain, sample.temperature_c, False, False)


class EnergyIntegrator:
    """Integrate only contiguous, same-power-state observations."""

    def __init__(self):
        self.previous = None
        self.joules = 0.0
        self.seconds = 0.0
        self.discharge_joules = 0.0
        self.ac_joules = 0.0

    def add(self, sample):
        previous, self.previous = self.previous, sample
        if previous is None:
            return None
        dt = sample.observed_at - previous.observed_at
        wall_dt = sample.wall_time - previous.wall_time
        if not (0 < dt <= 30 and 0 < wall_dt <= 30 and abs(dt - wall_dt) <= 5):
            return None
        if (not sample.battery_fresh(sample.observed_at)
                or not previous.battery_fresh(previous.observed_at)
                or sample.online is None or previous.online != sample.online):
            return None
        before = positive_number(previous.system_watts)
        after = positive_number(sample.system_watts)
        if before is None or after is None:
            return None
        energy = (before + after) * 0.5 * dt
        self.joules += energy
        self.seconds += dt
        if sample.online:
            self.ac_joules += energy
        else:
            self.discharge_joules += energy
        return dt
