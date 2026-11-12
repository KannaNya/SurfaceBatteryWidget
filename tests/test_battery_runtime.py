import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from battery_runtime import SamplingWorker, DiaryWorker


class WorkerTests(unittest.TestCase):
    def test_blocked_sensor_does_not_block_snapshot_or_spawn_more_workers(self):
        entered, release = threading.Event(), threading.Event()
        fake_com = SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None)

        class Sensor:
            def sample(self):
                entered.set()
                release.wait(3)
                return 'fresh'

            def close(self):
                pass

        worker = SamplingWorker(Sensor, lambda _: None, interval=0.01)
        with patch.dict(sys.modules, pythoncom=fake_com):
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                start = time.monotonic()
                for _ in range(100):
                    self.assertIsNone(worker.snapshot())
                self.assertLess(time.monotonic() - start, 0.2)
            finally:
                worker.stop()
                release.set()
                worker.thread.join(2)
        self.assertFalse(worker.thread.is_alive())

    def test_latest_only_queue(self):
        worker = DiaryWorker(lambda: None, lambda _: None)
        for value in range(100):
            worker.submit(value)
        self.assertEqual(worker.queue.qsize(), 1)
        self.assertEqual(worker.queue.get_nowait(), 99)

    def test_blocked_diary_does_not_block_sampling(self):
        entered, release = threading.Event(), threading.Event()
        fake_com = SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None)

        class Diary:
            def record(self, sample):
                entered.set()
                release.wait(3)

        counter = [0]

        class Sensor:
            def sample(self):
                counter[0] += 1
                return counter[0]

            def close(self):
                pass

        diary = DiaryWorker(Diary, lambda _: None)
        sensor = SamplingWorker(Sensor, lambda _: None, diary.submit, interval=0.05)
        with patch.dict(sys.modules, pythoncom=fake_com):
            diary.start()
            sensor.start()
            try:
                self.assertTrue(entered.wait(2))
                time.sleep(0.3)
                self.assertGreater(sensor.snapshot(), 1)
                self.assertLessEqual(diary.queue.qsize(), 1)
            finally:
                sensor.stop()
                diary.stop()
                release.set()
                sensor.thread.join(2)
                diary.thread.join(2)


if __name__ == '__main__':
    unittest.main()
