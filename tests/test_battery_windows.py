import csv
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from battery_core import SensorSample

if os.name == 'nt':
    import battery_backend as backend
    import SurfaceBatteryWidgetV10 as ui


@unittest.skipUnless(os.name == 'nt', 'Windows APIs')
class BackendTests(unittest.TestCase):
    def test_pdh_resets_and_retries_after_errors(self):
        meter = backend.PdhPowerMeter.__new__(backend.PdhPowerMeter)
        meter.ready = True
        meter.retry_at = 0
        meter.failures = 0
        meter.query = None
        meter.counter = None
        meter.pdh = SimpleNamespace(PdhCollectQueryData=lambda _: 123)
        with patch.object(backend, 'log'), patch.object(backend.time, 'monotonic', return_value=100):
            for _ in range(3):
                self.assertIsNone(meter.read_mw())
            self.assertFalse(meter.ready)
            with patch.object(meter, '_init_counter') as connect:
                meter.read_mw()
                connect.assert_not_called()
                with patch.object(backend.time, 'monotonic', return_value=106):
                    meter.read_mw()
                connect.assert_called_once()

    def test_battery_null_percent_does_not_discard_other_fields(self):
        reader = backend.BatteryReader.__new__(backend.BatteryReader)
        reader.updated_at = None
        reader.snapshot = {}
        reader.wmi_default = SimpleNamespace(InstancesOf=lambda _: [SimpleNamespace(EstimatedChargeRemaining=None)])
        status = SimpleNamespace(ChargeRate=20000, RemainingCapacity=30000, PowerOnline=True, Charging=True)
        reader.wmi_battery = SimpleNamespace(InstancesOf=lambda name:
            [status] if name == 'BatteryStatus' else [SimpleNamespace(FullChargedCapacity=40000)])
        self.assertEqual(reader.refresh()['remaining_wh'], 30)
        self.assertIsNotNone(reader.updated_at)

    def test_diary_sleep_and_v3_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(backend, 'DIARY_DIR', Path(directory)), \
                 patch.object(backend.win32com.client, 'GetObject', return_value=None), \
                 patch.object(backend, 'log'):
                diary = backend.PowerDiary()
            diary.current_energy_saver_status = lambda: 'Off'
            diary.read_process_cpu = lambda elapsed: [{'pid': 42, 'name': 'example', 'cpu_percent': 10.0}]
            for t in (100, 110, 3710):
                observation = SensorSample(t, 10000+t, t, 75, 30, 40, False,
                                           system_watts=20)
                with patch.object(backend.time, 'monotonic', return_value=t):
                    diary.record(observation)
            self.assertEqual(diary.power_seconds, 200)
            self.assertEqual(diary.power_sample_seconds, 10)
            with diary.power_path.open(newline='', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[-1]['interval_seconds'], '')
            self.assertEqual(rows[-1]['battery_fresh'], 'True')
            with diary.process_path.open(newline='', encoding='utf-8') as f:
                header = next(csv.reader(f))
            self.assertNotIn('cpu_weighted_w_guess', header)

    def test_diary_wmi_iteration_failure_reconnects(self):
        diary = backend.PowerDiary.__new__(backend.PowerDiary)
        diary.last_raw = {'old': 'stale'}

        def broken():
            raise RuntimeError('cancelled')
            yield

        diary.wmi_perf = SimpleNamespace(ExecQuery=lambda _: broken())
        with patch.object(backend, 'log'):
            self.assertEqual(diary.read_process_cpu(10), [])
        self.assertIsNone(diary.wmi_perf)
        self.assertFalse(diary.last_raw)

    def test_unchanged_view_skips_layered_window_render(self):
        widget = ui.SurfaceBatteryWidget.__new__(ui.SurfaceBatteryWidget)
        widget.last_eta, widget.last_watts = '150', 12.5
        widget.last_temperature_c, widget.last_charging = 38, False
        widget.dpi, widget.last_render_key = 192, None
        with patch.object(widget, 'update_layered_window') as draw:
            widget.render()
            widget.render()
            self.assertEqual(draw.call_count, 1)
            widget.render(force=True)
            self.assertEqual(draw.call_count, 2)

    def test_startup_directly_uses_pythonw_not_cmd_or_powershell(self):
        with patch.object(ui.winreg, 'OpenKey'), patch.object(ui.winreg, 'SetValueEx') as write, \
             patch.object(ui, 'startup_shortcut_path') as shortcut, patch.object(ui, 'log'):
            ui.enable_startup()
        command = write.call_args.args[-1]
        self.assertIn('pythonw.exe', command)
        self.assertNotIn('powershell', command.lower())
        self.assertNotIn('cmd.exe', command.lower())
        self.assertNotIn('codex-runtimes', command.lower())

    def test_premultiply_bgra_matches_formula(self):
        img = ui.Image.new('RGBA', (2, 2), (100, 150, 200, 128))
        raw = ui.premultiply_bgra(img)
        self.assertEqual(list(raw[:4]), [100, 75, 50, 128])

    def test_charging_render_distinguishes_from_discharging(self):
        img_charge = ui.render_widget_image('235', '+4.3W', dpi=192, charging=True, temperature_text='38°', light_theme=True)
        img_drain = ui.render_widget_image('235', '4.3W', dpi=192, charging=False, temperature_text='38°', light_theme=True)
        self.assertEqual(img_charge.size, (200, 60))
        self.assertNotEqual(img_charge.tobytes(), img_drain.tobytes())
        # Charging image should contain green accent pixels (G > R + 30 and G > B + 30)
        pixels_charge = img_charge.get_flattened_data() if hasattr(img_charge, 'get_flattened_data') else img_charge.getdata()
        pixels_drain = img_drain.get_flattened_data() if hasattr(img_drain, 'get_flattened_data') else img_drain.getdata()
        green_pixels = sum(1 for r, g, b, a in pixels_charge if a > 128 and g > r + 30 and g > b + 30)
        drain_green = sum(1 for r, g, b, a in pixels_drain if a > 128 and g > r + 30 and g > b + 30)
        self.assertGreater(green_pixels, 20)
        self.assertEqual(drain_green, 0)


if __name__ == '__main__':
    unittest.main()
