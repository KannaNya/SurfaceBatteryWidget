import contextlib
import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import AnalyzeEnergySaver as analysis


class AnalysisTests(unittest.TestCase):
    def test_v3_filters_ac_stale_and_invalid_power_and_reads_rotation(self):
        header = ['online', 'system_watts', 'energy_saver_status', 'battery_fresh', 'interval_seconds']
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'power_samples_v3.csv'
            with path.open('w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(header)
                writer.writerows([
                    ['False', '10', 'On', 'True', '10'],
                    ['True', '99', 'On', 'True', '10'],
                    ['False', '99', 'On', 'False', '10'],
                    ['False', 'nan', 'On', 'True', '10'],
                    ['False', '0', 'On', 'True', '10'],
                ])
            with path.with_name(path.name + '.1').open('w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(header)
                writer.writerow(['False', '12', 'Off', 'True', '10'])
            output = io.StringIO()
            with patch.object(analysis, 'SAMPLES', path), contextlib.redirect_stdout(output):
                self.assertEqual(analysis.main(), 0)
            self.assertIn('Samples: 2', output.getvalue())
            self.assertNotIn('Not enough On/Off', output.getvalue())


if __name__ == '__main__':
    unittest.main()
