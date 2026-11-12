"""Bounded background work; Windows UI never waits for COM or diary I/O."""

import queue
import threading
import time


class SamplingWorker:
    def __init__(self, factory, log, sink=None, interval=1.0):
        self.factory, self.log, self.sink = factory, log, sink
        self.interval = interval
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.latest = None
        self.thread = threading.Thread(target=self._run, name="BatterySensors", daemon=True)

    def start(self):
        self.thread.start()

    def snapshot(self):
        with self.lock:
            return self.latest

    def stop(self):
        self.stop_event.set()

    def _run(self):
        import pythoncom
        pythoncom.CoInitialize()
        sensor = None
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                try:
                    if sensor is None:
                        sensor = self.factory()
                    sample = sensor.sample()
                    with self.lock:
                        self.latest = sample
                    if self.sink:
                        self.sink(sample)
                except Exception as exc:
                    self.log(f"Sensor worker failed: {exc!r}")
                self.stop_event.wait(max(0.1, self.interval - (time.monotonic() - started)))
        finally:
            if sensor is not None:
                sensor.close()
            pythoncom.CoUninitialize()


class DiaryWorker:
    def __init__(self, factory, log):
        self.factory, self.log = factory, log
        self.queue = queue.Queue(maxsize=1)
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="BatteryDiary", daemon=True)

    def start(self):
        self.thread.start()

    def submit(self, sample):
        try:
            self.queue.put_nowait(sample)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(sample)
            except queue.Full:
                pass

    def stop(self):
        self.stop_event.set()

    def _run(self):
        import pythoncom
        pythoncom.CoInitialize()
        diary = None
        try:
            while not self.stop_event.is_set():
                try:
                    sample = self.queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    if diary is None:
                        diary = self.factory()
                    diary.record(sample)
                except Exception as exc:
                    self.log(f"Diary worker failed: {exc!r}")
        finally:
            pythoncom.CoUninitialize()
