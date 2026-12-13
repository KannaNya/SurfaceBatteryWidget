import unittest

from battery_core import SensorSample, EnergyIntegrator, display_state, format_eta, format_charge_eta
from battery_positioning import attached_position


def sample(t=100.0, **kwargs):
    values = dict(observed_at=t, wall_time=10000.0 + t, battery_updated_at=t,
                  remaining_wh=30.0, full_charge_wh=40.0, percent=75,
                  online=False, system_watts=10.0, temperature_c=38.0)
    values.update(kwargs)
    return SensorSample(**values)


class DisplayTests(unittest.TestCase):
    def test_minutes(self):
        for hours, expected in ((0.7, '42'), (65/60, '65'), (10.25, '600+')):
            self.assertEqual(format_eta(hours), expected)

    def test_invalid_eta(self):
        for value in (None, 0, -1, float('nan'), float('inf'), 'invalid'):
            self.assertEqual(format_eta(value), '--')

    def test_charge_eta(self):
        self.assertEqual(format_charge_eta(30, 40, 20), '30')
        self.assertEqual(format_charge_eta(0, 40, 20), '120')
        self.assertEqual(format_charge_eta(40, 40, None), 'FULL')
        self.assertEqual(format_charge_eta(30, 40, None), 'AC')
        self.assertEqual(format_charge_eta(-1, 40, 20), 'AC')

    def test_discharge(self):
        view = display_state(sample(), 101)
        self.assertEqual((view.eta, view.watts, view.on_ac, view.charging), ('180', 10, False, False))

    def test_charging(self):
        view = display_state(sample(online=True, charging=True, charge_rate_w=20), 101)
        self.assertEqual((view.eta, view.watts, view.on_ac, view.charging), ('30', 20, True, True))

    def test_ac_idle_does_not_show_system_draw_as_charge_power(self):
        view = display_state(sample(online=True, charging=False, charge_rate_w=20), 101)
        self.assertEqual((view.eta, view.watts, view.on_ac, view.charging), ('AC', None, True, False))

    def test_weak_ac_discharging_shows_drain_eta_and_watts(self):
        view = display_state(
            sample(online=True, charging=False, discharging=True,
                   discharge_rate_w=12.0, system_watts=None),
            101,
        )
        self.assertEqual((view.eta, view.watts, view.on_ac, view.charging), ('150', 12.0, False, False))

    def test_stale_data(self):
        self.assertEqual(display_state(sample(), 116).eta, '--')
        self.assertIsNone(display_state(sample(), 116).watts)
        self.assertEqual(display_state(None, 101).eta, '--')
        view = display_state(sample(battery_updated_at=70), 101)
        self.assertEqual(view.eta, '--')
        self.assertEqual(view.watts, 10)


class EnergyTests(unittest.TestCase):
    def test_trapezoid(self):
        meter = EnergyIntegrator()
        self.assertIsNone(meter.add(sample()))
        self.assertEqual(meter.add(sample(110, system_watts=20)), 10)
        self.assertEqual(meter.joules, 150)
        self.assertEqual(meter.discharge_joules, 150)

    def test_sleep_does_not_count(self):
        meter = EnergyIntegrator()
        meter.add(sample())
        self.assertIsNone(meter.add(sample(3700, system_watts=20)))
        self.assertEqual((meter.joules, meter.seconds), (0, 0))
        self.assertEqual(meter.add(sample(3710)), 10)

    def test_wall_sleep_when_monotonic_does_not_advance(self):
        meter = EnergyIntegrator()
        meter.add(sample())
        self.assertIsNone(meter.add(sample(110, wall_time=13700)))
        self.assertEqual(meter.joules, 0)

    def test_clock_rollback(self):
        meter = EnergyIntegrator()
        meter.add(sample())
        self.assertIsNone(meter.add(sample(110, wall_time=9999)))

    def test_ac_transition(self):
        meter = EnergyIntegrator()
        meter.add(sample())
        self.assertIsNone(meter.add(sample(110, online=True)))
        meter.add(sample(120, online=True))
        self.assertEqual(meter.discharge_joules, 0)
        self.assertEqual(meter.ac_joules, 100)

    def test_missing_or_stale_power(self):
        for invalid in (None, 0, float('nan')):
            meter = EnergyIntegrator()
            meter.add(sample(system_watts=invalid))
            self.assertIsNone(meter.add(sample(110)))
        meter = EnergyIntegrator()
        meter.add(sample())
        self.assertIsNone(meter.add(sample(110, battery_updated_at=0)))


class PositionTests(unittest.TestCase):
    def test_bottom_preserves_current_alignment(self):
        self.assertEqual(attached_position((0,0,2880,1824), (0,0,2880,1920),
                         (0,1824,2880,1920), (200,60), 178, 2), (2502,1766))

    def test_top_and_side_taskbars(self):
        monitor = (0,0,1920,1080)
        self.assertEqual(attached_position((0,48,1920,1080), monitor,
                         (0,0,1920,48), (100,30), 89, 1)[1], 47)
        self.assertEqual(attached_position((0,0,1872,1080), monitor,
                         (1872,0,1920,1080), (100,30), 89, 1)[0], 1773)

    def test_auto_hidden_and_negative_monitor(self):
        self.assertEqual(attached_position((0,0,1920,1080), (0,0,1920,1080),
                         (0,1078,1920,1126), (100,30), 89, 1)[1], 1049)
        x, y = attached_position((-1920,0,0,1040), (-1920,0,0,1080),
                                 None, (100,30), 89, 1)
        self.assertTrue(-1920 <= x <= -100)
        self.assertEqual(y, 1011)


if __name__ == '__main__':
    unittest.main()
