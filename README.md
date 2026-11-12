# Surface Battery Widget

A lightweight Windows 11 battery-runtime overlay developed on a Surface Pro 8.
The backend reads live system power draw and remaining battery energy, then
estimates the time left on battery.

The V10 UI is a compact, DPI-aware Win11 taskbar companion using Segoe UI
Variable and a theme-aware native layered window.

## Current behavior

- Reads system power from the Windows PDH `Power Meter` counter.
- Reads remaining battery capacity and AC state through WMI.
- Reads the hottest valid ACPI thermal zone every five seconds.
- Refreshes the UI once per second. Sensors and diagnostics run on separate
  COM-initialized worker threads with bounded latest-only handoff.
- Shows unavailable readings when sensor data expires; a slow WMI provider
  cannot block the window thread or create unbounded work queues.
- Uses a native Win32 per-pixel-alpha layered window.
- Matches the Win11 taskbar font metrics and dark/light system theme.
- Displays remaining minutes, device temperature, and live watts in one row.
- Supports per-monitor DPI scaling, always-on-top display, mouse click-through,
  and per-user startup. No dragging or right-click menu.
- Tracks the taskbar edge and work area after resume, display/DPI changes and
  Explorer restart, with periodic visibility and position recovery.
- Uses native clock geometry where exposed; XAML-only taskbars retain the
  calibrated right-margin fallback rather than guessing battery-icon bounds.
- Keeps a local power diary with total power and top process activity for
  battery-life diagnosis.
- Prevents duplicate instances with a named mutex.
- Uses one persistent startup path and remembers an explicit startup opt-out.
- Rotates runtime logs and diary CSV files to prevent unbounded disk growth.

## Requirements

- Windows 11
- Python 3.10 or newer
- A machine exposing `Power Meter` PDH data and WMI battery data

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

Run:

```powershell
pythonw SurfaceBatteryWidgetV10.py
```

Or run the hidden-GUI launcher from PowerShell (no CMD window):

```powershell
.\Start_SurfaceBatteryWidgetV10.ps1
```

Use `-CheckOnly` to inspect its selected Python runtime without starting the app.
The launcher prefers `.venv\Scripts\pythonw.exe`, then installed runtimes.
Startup directly runs `pythonw.exe`, with no shell or script execution policy
dependency. The manual PowerShell launcher respects Windows script policy;
it does not weaken execution policy. Dependencies must exist in that runtime.

## Power Diary

The widget writes local diagnostics under `power-diary/`:

- `summary.txt`: readable power and top-process summary with suggestions.
- `power_samples_v3.csv`: total power, battery and Energy Saver observations,
  with session identifiers, valid interval durations and battery freshness.
- `process_activity_v3.csv`: process CPU activity (not per-app watts).
- Earlier v2 files are preserved without migration or rewriting.

Energy integration excludes sleep, gaps over 30 seconds, clock discontinuities,
invalid measurements and AC transitions. Summaries report only observed active
energy, not whole-day or full-cycle battery consumption. Charging watts are net
battery charge rate, not USB-PD adapter input. System and battery power remain
separate. Resume does not extrapolate wake-up power over sleep.

These files are ignored by Git because they contain local usage history.

Run `python AnalyzeEnergySaver.py` to compare average power while Energy Saver
is on and off. It filters to battery-only valid power and reads rotated files.
This is an observational comparison, not proof of Energy Saver's causal effect.

## Files

- `SurfaceBatteryWidgetV10.py`: current backend and native Win11 UI.
- `battery_backend.py`: sensor adapters, recovery and power diary.
- `battery_core.py`: pure display state and gap-aware energy integration.
- `battery_runtime.py`: bounded background workers and COM lifecycle.
- `battery_positioning.py`: pure taskbar attachment geometry.
- `battery_storage.py`: bounded local logs and paths.
- `Start_SurfaceBatteryWidgetV10.ps1`: PowerShell GUI launcher.
- `AnalyzeEnergySaver.py`: summarizes Energy Saver on/off power samples.
- `GEMINI_FRONTEND_BRIEF.md`: frontend redesign brief and invariants.

Runtime logs, battery reports, local screenshots, caches, and personal context
are intentionally excluded from version control.

## Tests

```powershell
python -m unittest discover -s tests -v
python -m compileall -q SurfaceBatteryWidgetV10.py battery_core.py battery_backend.py battery_runtime.py battery_positioning.py battery_storage.py AnalyzeEnergySaver.py tests
```

Pure calculation, worker and geometry tests do not need real sensors. Windows
adapter tests use mocks and temporary files, not the active diary. Actual
sleep/wake and taskbar auto-hide still require hardware acceptance testing.

Optional live check (briefly hides/moves only the widget, then verifies recovery):

```powershell
python tests/smoke_widget.py --exercise-recovery
```
