"""Sensor and diagnostic services; called only on COM worker threads."""

import csv
import ctypes
import math
import os
import time
from collections import defaultdict
from ctypes import wintypes
from pathlib import Path

import win32com.client
import winreg

from battery_core import SensorSample, EnergyIntegrator, display_state
from battery_storage import DIARY_DIR, MAX_DIARY_BYTES, log, rotate_file

POWER_DIARY_INTERVAL = 10.0
POWER_DIARY_SUMMARY_INTERVAL = 60.0
POWER_DIARY_TOP_N = 12
MAX_REASONABLE_BATTERY_WATTS = 180.0
ENERGY_SAVER_STATUS_INTERVAL = 60.0
SYSTEM_BATTERY_STATE_LEVEL = 5
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_INFORMATION = 0x0200
NORMAL_PRIORITY_CLASS = 0x00000020
IDLE_PRIORITY_CLASS = 0x00000040
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
ProcessPowerThrottling = 4
PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
powrprof = ctypes.WinDLL("powrprof", use_last_error=True)


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class SYSTEM_BATTERY_STATE(ctypes.Structure):
    _fields_ = [
        ("AcOnLine", ctypes.c_ubyte),
        ("BatteryPresent", ctypes.c_ubyte),
        ("Charging", ctypes.c_ubyte),
        ("Discharging", ctypes.c_ubyte),
        ("Spare1", ctypes.c_ubyte * 3),
        ("Tag", ctypes.c_ubyte),
        ("MaxCapacity", wintypes.DWORD),
        ("RemainingCapacity", wintypes.DWORD),
        ("Rate", ctypes.c_long),
        ("EstimatedTime", wintypes.DWORD),
        ("DefaultAlert1", wintypes.DWORD),
        ("DefaultAlert2", wintypes.DWORD),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [
        ("Version", wintypes.ULONG),
        ("ControlMask", wintypes.ULONG),
        ("StateMask", wintypes.ULONG),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(SYSTEM_POWER_STATUS)]
kernel32.GetSystemPowerStatus.restype = wintypes.BOOL
kernel32.GetSystemTimeAsFileTime.argtypes = [ctypes.POINTER(FILETIME)]
kernel32.GetSystemTimeAsFileTime.restype = None
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GetProcessTimes.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(FILETIME),
    ctypes.POINTER(FILETIME),
    ctypes.POINTER(FILETIME),
    ctypes.POINTER(FILETIME),
]
kernel32.GetProcessTimes.restype = wintypes.BOOL
kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
kernel32.GetPriorityClass.restype = wintypes.DWORD
kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.SetPriorityClass.restype = wintypes.BOOL
kernel32.SetProcessInformation.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
]
kernel32.SetProcessInformation.restype = wintypes.BOOL
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
powrprof.CallNtPowerInformation.argtypes = [
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.ULONG,
    ctypes.c_void_p,
    wintypes.ULONG,
]
powrprof.CallNtPowerInformation.restype = wintypes.LONG


class PdhPowerMeter:
    PDH_FMT_DOUBLE = 0x00000200

    class PDH_FMT_COUNTERVALUE(ctypes.Structure):
        _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]

    def __init__(self) -> None:
        self.pdh = ctypes.WinDLL("pdh.dll", use_last_error=True)
        self.pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)]
        self.pdh.PdhOpenQueryW.restype = wintypes.LONG
        for name in ("PdhAddEnglishCounterW", "PdhAddCounterW"):
            fn = getattr(self.pdh, name, None)
            if fn is not None:
                fn.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)]
                fn.restype = wintypes.LONG
        self.pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
        self.pdh.PdhCollectQueryData.restype = wintypes.LONG
        self.pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]
        self.pdh.PdhCloseQuery.restype = wintypes.LONG
        self.pdh.PdhGetFormattedCounterValue.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(self.PDH_FMT_COUNTERVALUE),
        ]
        self.pdh.PdhGetFormattedCounterValue.restype = wintypes.LONG
        self.query = wintypes.HANDLE()
        self.counter = wintypes.HANDLE()
        self.ready = False
        self.failures = 0
        self.retry_at = 0.0
        self._init_counter()

    def _init_counter(self) -> None:
        self.retry_at = time.monotonic() + 5.0
        for path in (r"\Power Meter(_Total)\Power", r"\Power Meter(power meter (0))\Power"):
            query = wintypes.HANDLE()
            counter = wintypes.HANDLE()
            if self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
                continue
            add_counter = getattr(self.pdh, "PdhAddEnglishCounterW", self.pdh.PdhAddCounterW)
            if add_counter(query, path, 0, ctypes.byref(counter)) == 0:
                self.query = query
                self.counter = counter
                self.ready = True
                self.pdh.PdhCollectQueryData(self.query)
                log(f"PDH initialized: {path}")
                return
            self.pdh.PdhCloseQuery(query)
        log("PDH initialization failed")

    def read_mw(self) -> float | None:
        if not self.ready:
            if time.monotonic() < self.retry_at:
                return None
            self._init_counter()
            if not self.ready:
                return None
        try:
            status = self.pdh.PdhCollectQueryData(self.query)
            if status != 0:
                self._read_failed(status)
                return None
            value = self.PDH_FMT_COUNTERVALUE()
            value_type = wintypes.DWORD()
            status = self.pdh.PdhGetFormattedCounterValue(
                self.counter,
                self.PDH_FMT_DOUBLE,
                ctypes.byref(value_type),
                ctypes.byref(value),
            )
            if (status == 0 and value.CStatus in (0, 1)
                    and math.isfinite(value.doubleValue)
                    and 0 < value.doubleValue <= MAX_REASONABLE_BATTERY_WATTS * 1000):
                self.failures = 0
                return float(value.doubleValue)
            self._read_failed(status or value.CStatus)
        except Exception as exc:
            log(f"PDH read failed: {exc}")
            self.close()
        return None

    def _read_failed(self, status) -> None:
        self.failures += 1
        if self.failures >= 3:
            log(f"PDH counter reset after failures: {status}")
            self.close()
            self.retry_at = time.monotonic() + 5.0

    def close(self) -> None:
        try:
            if self.query:
                self.pdh.PdhCloseQuery(self.query)
        except Exception:
            pass
        self.query = wintypes.HANDLE()
        self.counter = wintypes.HANDLE()
        self.ready = False
        self.failures = 0


def valid_battery_watts(value) -> float | None:
    try:
        watts = float(value) / 1000.0
    except Exception:
        return None
    if 0 < watts <= MAX_REASONABLE_BATTERY_WATTS:
        return watts
    return None


class BatteryReader:
    def __init__(self) -> None:
        self.wmi_default = None
        self.wmi_battery = None
        self.updated_at = None
        self.snapshot = {
            "percent": None,
            "remaining_wh": None,
            "online": False,
            "charging": False,
            "charge_rate_w": None,
            "full_charge_wh": None,
        }

    def _connect(self) -> None:
        try:
            self.wmi_default = win32com.client.GetObject("winmgmts:")
            self.wmi_battery = win32com.client.GetObject(r"winmgmts:\\.\root\wmi")
        except Exception as exc:
            self.wmi_default = None
            self.wmi_battery = None
            log(f"WMI battery connection failed: {exc}")

    def _refresh_from_nt_power(self) -> bool:
        state = SYSTEM_BATTERY_STATE()
        if powrprof.CallNtPowerInformation(
            SYSTEM_BATTERY_STATE_LEVEL,
            None,
            0,
            ctypes.byref(state),
            ctypes.sizeof(state),
        ) != 0 or not state.BatteryPresent:
            return False
        power_status = SYSTEM_POWER_STATUS()
        percent = None
        if kernel32.GetSystemPowerStatus(ctypes.byref(power_status)):
            if 0 <= power_status.BatteryLifePercent <= 100:
                percent = int(power_status.BatteryLifePercent)
        remaining_wh = float(state.RemainingCapacity) / 1000.0 if state.RemainingCapacity else 0.0
        full_charge_wh = float(state.MaxCapacity) / 1000.0 if state.MaxCapacity else None
        if percent is None and full_charge_wh and full_charge_wh > 0:
            percent = min(100, max(0, round((remaining_wh / full_charge_wh) * 100)))
        charge_rate = valid_battery_watts(state.Rate) if state.Charging and state.Rate > 0 else None
        self.snapshot = {
            "percent": percent,
            "remaining_wh": remaining_wh,
            "online": bool(state.AcOnLine),
            "charging": bool(state.Charging),
            "charge_rate_w": charge_rate,
            "full_charge_wh": full_charge_wh,
        }
        self.updated_at = time.monotonic()
        return True

    def refresh(self) -> dict:
        if getattr(self, "wmi_default", None) is None and getattr(self, "wmi_battery", None) is None:
            try:
                if self._refresh_from_nt_power():
                    return self.snapshot
            except Exception as exc:
                log(f"NT battery read failed: {exc}")
        try:
            if self.wmi_default is None or self.wmi_battery is None:
                self._connect()
            if self.wmi_default is None or self.wmi_battery is None:
                return self.snapshot
            battery = list(self.wmi_default.InstancesOf("Win32_Battery"))
            statuses = list(self.wmi_battery.InstancesOf("BatteryStatus"))
            full = list(self.wmi_battery.InstancesOf("BatteryFullChargedCapacity"))
            b = battery[0] if battery else None
            s = statuses[0] if statuses else None
            full_capacity = full[0] if full else None
            charge_rate = valid_battery_watts(s.ChargeRate) if s is not None else None
            self.snapshot = {
                "percent": (int(b.EstimatedChargeRemaining)
                            if b is not None and b.EstimatedChargeRemaining is not None else None),
                "remaining_wh": (float(s.RemainingCapacity) / 1000.0
                                 if s is not None and s.RemainingCapacity is not None else None),
                "online": bool(s.PowerOnline) if s is not None else False,
                "charging": bool(s.Charging) if s is not None else False,
                "charge_rate_w": charge_rate,
                "full_charge_wh": (
                    float(full_capacity.FullChargedCapacity) / 1000.0
                    if full_capacity is not None and full_capacity.FullChargedCapacity is not None else None
                ),
            }
            if s is not None:
                self.updated_at = time.monotonic()
        except Exception as exc:
            self.wmi_default = None
            self.wmi_battery = None
            log(f"WMI battery read failed: {exc}")
        return self.snapshot


class ThermalReader:
    def __init__(self) -> None:
        self.wmi = None
        self.temperature_c: float | None = None
        self.updated_at = None
        self._connect()

    def _connect(self) -> None:
        try:
            self.wmi = win32com.client.GetObject("winmgmts:")
        except Exception as exc:
            self.wmi = None
            log(f"WMI thermal connection failed: {exc}")

    def refresh(self) -> float | None:
        try:
            if self.wmi is None:
                self._connect()
            if self.wmi is None:
                return self.temperature_c
            rows = self.wmi.ExecQuery(
                "SELECT Temperature,HighPrecisionTemperature "
                "FROM Win32_PerfFormattedData_Counters_ThermalZoneInformation"
            )
            temperatures = []
            for row in rows:
                high_precision = float(row.HighPrecisionTemperature or 0)
                kelvin = high_precision / 10.0 if high_precision >= 1000 else float(row.Temperature or 0)
                temperature_c = kelvin - 273.15
                if 0.0 < temperature_c < 120.0:
                    temperatures.append(temperature_c)
            if temperatures:
                self.temperature_c = max(temperatures)
                self.updated_at = time.monotonic()
        except Exception as exc:
            self.wmi = None
            log(f"Thermal-zone read failed: {exc}")
        return self.temperature_c


def process_base_name(name: str) -> str:
    return name.split("#", 1)[0].strip() or name


def power_saving_recommendations(top_names: list[str]) -> list[str]:
    names = {name.lower() for name in top_names}
    tips = []
    if "chrome" in names or "msedge" in names:
        tips.append("Browser is active: close video/chat tabs, enable sleeping tabs, or use fewer tabs in class.")
    if "voicerecorder" in names or "audiodg" in names:
        tips.append("Audio stack is active: stop recording/playback when you do not need it.")
    if "msmpeng" in names:
        tips.append("Defender is active: avoid large downloads/unzips on battery; let scans finish while plugged in.")
    if "dwm" in names:
        tips.append("Desktop compositor is active: lower brightness, avoid full-screen animations, and use 60 Hz in class mode.")
    if "codex" in names:
        tips.append("Codex is active: pause heavy agent work when you need maximum battery life.")
    if "telegram" in names:
        tips.append("Messaging apps are active: mute/quit background messengers during lectures.")
    if not tips:
        tips.append("No clear app culprit yet; collect at least 30 minutes of samples during a real class session.")
    return tips


def read_energy_saver_threshold() -> int | None:
    try:
        schemes_key = r"SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, schemes_key) as key:
            active_scheme = str(winreg.QueryValueEx(key, "ActivePowerScheme")[0])
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            schemes_key
            + rf"\{active_scheme}"
            + r"\de830923-a562-41af-a086-e3a2c6bad2da\e69653ca-cf7f-4f05-aa73-cb833fa90ad4",
        ) as key:
            return int(winreg.QueryValueEx(key, "DCSettingIndex")[0])
    except Exception:
        return None


def read_energy_saver_status() -> str:
    status = SYSTEM_POWER_STATUS()
    if kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return "On" if status.SystemStatusFlag else "Off"
    log(f"Energy saver status read failed: {ctypes.get_last_error()}")
    return "Unknown"


class PowerDiary:
    def __init__(self) -> None:
        self.ready = False
        self.wmi_perf = None
        self.own_pid = os.getpid()
        self.cpu_count = max(1, os.cpu_count() or 1)
        self.last_sample_time = 0.0
        self.last_summary_time = 0.0
        self.last_raw: dict[tuple[int, str], tuple[int, int, str]] = {}
        self.cua_spin_strikes: dict[int, int] = {}
        self.process_score = defaultdict(float)
        self.process_peak = defaultdict(float)
        self.power_seconds = 0.0
        self.power_sample_seconds = 0.0
        self.sample_count = 0
        self.energy_saver_status = "Unknown"
        self.energy_saver_threshold = read_energy_saver_threshold()
        self.last_energy_saver_check = 0.0
        self.integrator = EnergyIntegrator()
        self.session_id = f"{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
        self.power_path = DIARY_DIR / "power_samples_v3.csv"
        self.process_path = DIARY_DIR / "process_activity_v3.csv"
        self.summary_path = DIARY_DIR / "summary.txt"
        try:
            DIARY_DIR.mkdir(exist_ok=True)
            self.ready = True
            log("Power diary initialized")
        except Exception as exc:
            log(f"Power diary initialization failed: {exc}")

    def current_energy_saver_status(self) -> str:
        now = time.monotonic()
        self.energy_saver_status = read_energy_saver_status()
        if now - self.last_energy_saver_check >= ENERGY_SAVER_STATUS_INTERVAL:
            self.energy_saver_threshold = read_energy_saver_threshold()
            self.last_energy_saver_check = now
        return self.energy_saver_status

    def append_csv(self, path: Path, header: list[str], row: list) -> None:
        self.append_csv_rows(path, header, [row])

    def append_csv_rows(self, path: Path, header: list[str], rows: list[list]) -> None:
        if not rows:
            return
        try:
            rotate_file(path, MAX_DIARY_BYTES)
            needs_header = not path.exists()
            with path.open("a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                if needs_header:
                    writer.writerow(header)
                writer.writerows(rows)
        except Exception as exc:
            log(f"Power diary write failed: {exc}")

    def _read_process_cpu_native(self, elapsed: float | None) -> list[dict] | None:
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return None
        sys_ft = FILETIME()
        kernel32.GetSystemTimeAsFileTime(ctypes.byref(sys_ft))
        timestamp = (sys_ft.dwHighDateTime << 32) | sys_ft.dwLowDateTime
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        c_time, e_time, k_time, u_time = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        current: dict[tuple[int, str], tuple[int, int, str]] = {}
        activity = []
        try:
            if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                return []
            while True:
                pid = int(entry.th32ProcessID)
                exe_name = str(entry.szExeFile)
                base_name = exe_name[:-4] if exe_name.lower().endswith(".exe") else exe_name
                if pid > 4 and pid != self.own_pid and base_name not in ("Idle", "System"):
                    access = PROCESS_QUERY_LIMITED_INFORMATION
                    lower_base = base_name.lower()
                    if lower_base in ("chatgpt", "codex"):
                        access |= PROCESS_SET_INFORMATION
                    elif lower_base == "codex-computer-use":
                        access |= PROCESS_TERMINATE
                    handle = kernel32.OpenProcess(access, False, pid)
                    if not handle and access != PROCESS_QUERY_LIMITED_INFORMATION:
                        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if handle:
                        try:
                            if lower_base in ("chatgpt", "codex"):
                                pri = kernel32.GetPriorityClass(handle)
                                if pri in (IDLE_PRIORITY_CLASS, BELOW_NORMAL_PRIORITY_CLASS):
                                    kernel32.SetPriorityClass(handle, NORMAL_PRIORITY_CLASS)
                                throttle = PROCESS_POWER_THROTTLING_STATE(
                                    PROCESS_POWER_THROTTLING_CURRENT_VERSION,
                                    PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
                                    0,
                                )
                                kernel32.SetProcessInformation(
                                    handle,
                                    ProcessPowerThrottling,
                                    ctypes.byref(throttle),
                                    ctypes.sizeof(throttle),
                                )
                            if kernel32.GetProcessTimes(
                                handle,
                                ctypes.byref(c_time),
                                ctypes.byref(e_time),
                                ctypes.byref(k_time),
                                ctypes.byref(u_time),
                            ):
                                raw = (
                                    ((k_time.dwHighDateTime << 32) | k_time.dwLowDateTime)
                                    + ((u_time.dwHighDateTime << 32) | u_time.dwLowDateTime)
                                )
                                key = (pid, base_name)
                                current[key] = (raw, timestamp, base_name)
                                previous = self.last_raw.get(key)
                                if previous:
                                    prev_raw, prev_timestamp, _ = previous
                                    delta_raw = raw - prev_raw
                                    delta_timestamp = timestamp - prev_timestamp
                                    if delta_raw >= 0 and delta_timestamp > 0:
                                        cpu_percent = (delta_raw / delta_timestamp) * 100.0 / self.cpu_count
                                        if lower_base == "codex-computer-use":
                                            strikes = getattr(self, "cua_spin_strikes", {})
                                            if cpu_percent >= 2.5:
                                                strikes[pid] = strikes.get(pid, 0) + 1
                                                if strikes[pid] >= 6:
                                                    if kernel32.TerminateProcess(handle, 1):
                                                        log(
                                                            f"Terminated runaway codex-computer-use PID {pid} "
                                                            f"(sustained {cpu_percent * self.cpu_count:.1f}% of 1 core)"
                                                        )
                                                    strikes.pop(pid, None)
                                            else:
                                                strikes.pop(pid, None)
                                        if cpu_percent >= 0.1:
                                            activity.append({"pid": pid, "name": base_name, "cpu_percent": cpu_percent})
                                            if elapsed:
                                                self.process_score[base_name] += cpu_percent * elapsed
                                                self.process_peak[base_name] = max(
                                                    self.process_peak[base_name], cpu_percent
                                                )
                        finally:
                            kernel32.CloseHandle(handle)
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
        finally:
            kernel32.CloseHandle(snap)
        self.last_raw = current
        activity.sort(key=lambda item: item["cpu_percent"], reverse=True)
        return activity

    def read_process_cpu(self, elapsed: float | None) -> list[dict]:
        if getattr(self, "wmi_perf", None) is None:
            try:
                native = self._read_process_cpu_native(elapsed)
                if native is not None:
                    return native
            except Exception as exc:
                log(f"Native process CPU query failed: {exc}")
        try:
            if self.wmi_perf is None:
                self.wmi_perf = win32com.client.GetObject("winmgmts:")
            rows = list(self.wmi_perf.ExecQuery(
                "SELECT IDProcess,Name,PercentProcessorTime,TimeStamp_Sys100NS "
                "FROM Win32_PerfRawData_PerfProc_Process"
            ))
        except Exception as exc:
            self.wmi_perf = None
            self.last_raw.clear()
            log(f"Power diary process query failed: {exc}")
            return []

        current: dict[tuple[int, str], tuple[int, int, str]] = {}
        activity = []
        for row in rows:
            try:
                pid = int(row.IDProcess)
                instance_name = str(row.Name)
                if pid == 0 or pid == self.own_pid or instance_name in ("Idle", "_Total"):
                    continue
                base_name = process_base_name(instance_name)
                raw = int(row.PercentProcessorTime)
                timestamp = int(row.TimeStamp_Sys100NS)
            except Exception:
                continue

            key = (pid, instance_name)
            current[key] = (raw, timestamp, base_name)
            previous = self.last_raw.get(key)
            if not previous:
                continue
            prev_raw, prev_timestamp, _ = previous
            delta_raw = raw - prev_raw
            delta_timestamp = timestamp - prev_timestamp
            if delta_raw < 0 or delta_timestamp <= 0:
                continue

            cpu_percent = (delta_raw / delta_timestamp) * 100.0 / self.cpu_count
            if cpu_percent < 0.1:
                continue
            activity.append({"pid": pid, "name": base_name, "cpu_percent": cpu_percent})
            if elapsed:
                self.process_score[base_name] += cpu_percent * elapsed
                self.process_peak[base_name] = max(self.process_peak[base_name], cpu_percent)

        self.last_raw = current
        activity.sort(key=lambda item: item["cpu_percent"], reverse=True)
        return activity

    def record(self, sample: SensorSample) -> None:
        now = sample.observed_at
        if self.last_sample_time and now - self.last_sample_time < POWER_DIARY_INTERVAL:
            return
        elapsed = self.integrator.add(sample)
        if elapsed is None:
            self.last_raw.clear()
        self.last_sample_time = now
        view = display_state(sample, time.monotonic())
        snap = {"online": sample.online, "percent": sample.percent,
                "remaining_wh": sample.remaining_wh}
        system_watts = sample.system_watts
        charging = sample.charging
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sample.wall_time))
        activity = self.read_process_cpu(elapsed)
        top_activity = activity[:POWER_DIARY_TOP_N]
        energy_saver_status = self.current_energy_saver_status()
        threshold = self.energy_saver_threshold
        energy_saver_expected = (
            bool(not snap.get("online") and threshold is not None and snap.get("percent") is not None)
            and int(snap.get("percent")) <= threshold
        )
        self.power_seconds = self.integrator.joules
        self.power_sample_seconds = self.integrator.seconds
        self.sample_count += 1

        top_text = "; ".join(f"{item['name']}#{item['pid']}={item['cpu_percent']:.1f}%" for item in top_activity)
        self.append_csv(
            self.power_path,
            [
                "timestamp",
                "online",
                "charging",
                "battery_percent",
                "remaining_wh",
                "eta",
                "system_watts",
                "display_watts",
                "energy_saver_status",
                "energy_saver_threshold",
                "energy_saver_auto_expected",
                "top_processes_by_cpu",
                "session_id",
                "interval_seconds",
                "battery_fresh",
            ],
            [
                timestamp,
                "" if sample.online is None else sample.online,
                charging,
                snap.get("percent"),
                snap.get("remaining_wh"),
                view.eta,
                "" if system_watts is None else f"{system_watts:.2f}",
                "" if view.watts is None else f"{view.watts:.2f}",
                energy_saver_status,
                "" if threshold is None else threshold,
                energy_saver_expected,
                top_text,
                self.session_id,
                "" if elapsed is None else f"{elapsed:.3f}",
                sample.battery_fresh(now),
            ],
        )

        process_rows = []
        for item in activity:
            process_rows.append(
                [timestamp, item["pid"], item["name"], f"{item['cpu_percent']:.2f}",
                 "" if elapsed is None else f"{elapsed:.3f}", self.session_id]
            )
        self.append_csv_rows(
            self.process_path,
            ["timestamp", "pid", "name", "cpu_percent", "interval_seconds", "session_id"],
            process_rows,
        )

        if self.process_score and (
            self.last_summary_time == 0.0 or now - self.last_summary_time >= POWER_DIARY_SUMMARY_INTERVAL
        ):
            self.last_summary_time = now
            self.write_summary(timestamp)

    def write_summary(self, timestamp: str) -> None:
        top = sorted(self.process_score.items(), key=lambda item: item[1], reverse=True)[:15]
        avg_power = None
        if self.power_sample_seconds > 0:
            avg_power = self.power_seconds / self.power_sample_seconds

        lines = [
            "Surface Battery Widget power diary",
            f"Updated: {timestamp}",
            f"Samples: {self.sample_count}",
            f"Average system power: {'--' if avg_power is None else f'{avg_power:.1f} W'}",
            f"Observed active energy: {self.integrator.joules / 3600:.3f} Wh",
            f"Observed discharge energy: {self.integrator.discharge_joules / 3600:.3f} Wh",
            f"Observed AC system energy: {self.integrator.ac_joules / 3600:.3f} Wh",
            "Sleep, sampling gaps and AC transitions are excluded; these are not full-cycle totals.",
            f"Energy saver status: {self.energy_saver_status}",
            f"Energy saver auto threshold: {'--' if self.energy_saver_threshold is None else str(self.energy_saver_threshold) + '%'}",
            "",
            "Top process activity since widget start:",
        ]
        if not top:
            lines.append("No process activity baseline yet; wait for another sample.")
        else:
            for index, (name, score) in enumerate(top, 1):
                peak = self.process_peak.get(name, 0.0)
                lines.append(f"{index:2d}. {name:<28} score={score:8.1f} peak_cpu={peak:5.1f}%")
        lines.extend(["", "Suggested power-saving actions:"])
        for tip in power_saving_recommendations([name for name, _ in top]):
            lines.append(f"- {tip}")
        lines.extend(
            [
                "",
                "Reading guide:",
                "Process scores are CPU activity over time, not exact per-app watts.",
                "Use this to find apps that correlate with high total power, then limit or close them.",
            ]
        )
        try:
            self.summary_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception as exc:
            log(f"Power diary summary write failed: {exc}")


class SensorSampler:
    """All sensor objects are constructed and used on the COM worker thread."""

    def __init__(self):
        self.power = PdhPowerMeter()
        self.battery = BatteryReader()
        self.thermal = ThermalReader()
        self.next_refresh = 0.0

    def sample(self):
        now = time.monotonic()
        if now >= self.next_refresh:
            self.battery.refresh()
            self.thermal.refresh()
            self.next_refresh = time.monotonic() + 5.0
        mw = self.power.read_mw()
        now = time.monotonic()
        temperature = self.thermal.temperature_c
        if self.thermal.updated_at is None or now - self.thermal.updated_at > 20:
            temperature = None
        battery = dict(self.battery.snapshot)
        if self.battery.updated_at is None:
            battery["online"] = None
        return SensorSample(
            observed_at=now, wall_time=time.time(),
            battery_updated_at=self.battery.updated_at,
            system_watts=mw / 1000.0 if mw is not None else None,
            temperature_c=temperature, **battery,
        )

    def close(self):
        self.power.close()
