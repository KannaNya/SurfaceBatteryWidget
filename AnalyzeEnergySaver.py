import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DIARY_DIR = BASE_DIR / "power-diary"
SAMPLES = DIARY_DIR / "power_samples_v3.csv"


def as_float(value: str) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except Exception:
        return None


def main() -> int:
    source = SAMPLES if SAMPLES.exists() else DIARY_DIR / "power_samples_v2.csv"
    if not source.exists():
        print(f"No power samples yet: {SAMPLES}")
        print("Keep the widget running for at least a minute, then try again.")
        return 1

    groups = defaultdict(list)
    expected_groups = defaultdict(list)
    weighted = defaultdict(lambda: [0.0, 0.0])
    latest = {}
    for path in (source.with_name(source.name + '.1'), source):
        if not path.exists():
            continue
        with path.open("r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                watts = as_float(row.get("system_watts", ""))
                if watts is None or watts <= 0 or row.get('online') != 'False':
                    continue
                if 'battery_fresh' in row and row['battery_fresh'] != 'True':
                    continue
                status = row.get("energy_saver_status") or "Unknown"
                expected = row.get("energy_saver_auto_expected") or "Unknown"
                groups[status].append(watts)
                expected_groups[expected].append(watts)
                seconds = as_float(row.get('interval_seconds', ''))
                if seconds and 0 < seconds <= 30:
                    weighted[status][0] += watts * seconds
                    weighted[status][1] += seconds
                latest = row

    print("Energy saver power analysis")
    print(f"Source: {source.name}; battery-only, valid positive power samples")
    print("Observational comparison only: workload and brightness are not controlled.")
    print(f"Samples: {sum(len(values) for values in groups.values())}")
    print("")
    print("By actual EnergySaverStatus:")
    for status, values in sorted(groups.items()):
        print(f"- {status:<12} count={len(values):4d} avg={statistics.fmean(values):5.1f} W min={min(values):5.1f} W max={max(values):5.1f} W")
        energy, seconds = weighted[status]
        if seconds:
            print(f"  Interval-weighted average: {energy / seconds:.1f} W across {seconds / 60:.1f} observed minutes")

    print("")
    print("By auto-threshold expectation:")
    for expected, values in sorted(expected_groups.items()):
        print(f"- expected={expected:<5} count={len(values):4d} avg={statistics.fmean(values):5.1f} W")

    if not {'On', 'Off'}.issubset(groups):
        print("")
        print("Not enough On/Off contrast yet.")
        print(f"Latest status: {latest.get('energy_saver_status', 'Unknown')}")
        print(f"Latest battery: {latest.get('battery_percent', '--')}%")
        print(f"Threshold: {latest.get('energy_saver_threshold', '--')}%")
        print("Compare On/Off with similar workload and brightness; uncontrolled samples do not prove savings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
