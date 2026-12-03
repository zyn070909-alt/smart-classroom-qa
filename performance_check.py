"""Collect reproducible performance evidence without saving camera images or keys.

python performance_check.py --camera --seconds 30
Default mode benchmarks only pure business logic, without a camera or API call.
"""
import argparse
import importlib.metadata
import io
import json
import math
import multiprocessing
import platform
import queue
import statistics
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path

from classroom.config import Config, load_config
from classroom.stats import Statistics, UP, DOWN, UNKNOWN
from classroom.vision import CameraWorker, classify


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)]


def memory_peak_mib():
    """Peak resident memory of this process since launch, including native models."""
    try:
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in (
                        'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                        'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                        'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]

            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            psapi = ctypes.WinDLL('psapi', use_last_error=True)
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return None
            return round(counters.PeakWorkingSetSize / (1024 ** 2), 2)
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (1024 ** 2 if sys.platform == 'darwin' else 1024), 2)
    except (ImportError, AttributeError, OSError):
        return None


def core_benchmark():
    """Synthetic eight-face classification + accepted sampling + statistics cycle."""
    cfg = Config()
    face = {'confidence': .99, 'box': [0, 0, 100, 100], 'keypoints': {
        'left_eye': (20, 20), 'right_eye': (80, 20), 'nose': (50, 40),
        'mouth_left': (30, 80), 'mouth_right': (70, 80)}}
    stats = Statistics(cfg.window_seconds)
    stats.begin(0)
    batch_size, batches = 1000, 25
    batch_mean_us = []
    index = 0
    for _ in range(batches):
        started = time.perf_counter()
        for _ in range(batch_size):
            index += 1
            now = index * 1.02
            states = [classify(face, cfg)[0] for _ in range(8)]
            stats.add(now, states)
            stats.snapshot(now)
            stats.should_trigger(now, cfg.trigger_threshold)
        batch_mean_us.append((time.perf_counter() - started) * 1e6 / batch_size)
    return {
        'mode': 'synthetic_business_logic_only', 'faces_per_cycle': 8,
        'cycles': batch_size * batches, 'batch_size': batch_size, 'batches': batches,
        'median_batch_mean_cycle_us': round(statistics.median(batch_mean_us), 3),
        'p95_batch_mean_cycle_us': round(percentile(batch_mean_us, .95), 3),
        'last_window_records': len(stats.window),
        'scope': 'No MTCNN inference, GUI rendering, video capture or network time included.'}


def automated_tests():
    records = []

    class RecordingResult(unittest.TextTestResult):
        def startTest(self, test):
            super().startTest(test)
            self.record = {'test': test.id(), 'status': 'passed'}
            self.started = time.perf_counter()

        def addFailure(self, test, err):
            self.record['status'] = 'failed'
            super().addFailure(test, err)

        def addError(self, test, err):
            self.record['status'] = 'error'
            super().addError(test, err)

        def addSkip(self, test, reason):
            self.record['status'] = 'skipped'
            self.record['reason'] = reason
            super().addSkip(test, reason)

        def addSubTest(self, test, subtest, err):
            if err is not None:
                self.record['status'] = 'failed'
            super().addSubTest(test, subtest, err)

        def stopTest(self, test):
            self.record['duration_ms'] = round((time.perf_counter() - self.started) * 1000, 3)
            records.append(self.record)
            super().stopTest(test)

    root = Path(__file__).resolve().parent
    suite = unittest.defaultTestLoader.discover(str(root / 'tests'))
    result = unittest.TextTestRunner(stream=io.StringIO(), resultclass=RecordingResult).run(suite)
    return {'run': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
            'skipped': len(result.skipped), 'successful': result.wasSuccessful(),
            'cases': records, 'scope': 'Automated logic and mocked network/platform tests, not live API acceptance.'}


def camera_benchmark(cfg, seconds, demo=False, startup_timeout=120):
    events = queue.Queue()
    worker = CameraWorker(cfg, 1, events, demo=demo)
    started = time.monotonic()
    first_frame = first_detection = ready = phase_cpu = None
    stamps, consumer_delays, face_counts = [], [], []
    state_counts = {UP: 0, DOWN: 0, UNKNOWN: 0}
    resolution, error, phase_end, cpu_end = None, None, None, None
    worker.start()
    print('正在加载模型并打开摄像头…' if not demo else '正在测量明确标注的模拟流程…', flush=True)
    try:
        while True:
            now = time.monotonic()
            while True:
                try:
                    _, kind, value = events.get_nowait()
                except queue.Empty:
                    break
                if kind == 'ready' and ready is None:
                    ready = now
                elif kind == 'error':
                    error = value
                elif kind == 'ended' and not error:
                    error = '工作线程提前结束。'
            if error:
                break
            with worker.lock:
                if worker.latest is not None:
                    if first_frame is None:
                        first_frame = now
                    if resolution is None:
                        height, width = worker.latest.shape[:2]
                        resolution = [int(width), int(height)]
            detection = worker.take_detection()
            if detection:
                stamp, faces, _ = detection
                if first_detection is None:
                    first_detection = now
                    phase_cpu = time.process_time()
                    print(f'开始采集 {seconds} 秒检测更新数据，请保持脸部在画面内。', flush=True)
                stamps.append(stamp)
                consumer_delays.append(max(0, now - stamp))
                face_counts.append(len(faces))
                for face in faces:
                    state_counts[face['status']] += 1
            if first_detection is None and now - started >= startup_timeout:
                error = '启动后120秒内没有收到检测结果。'
                break
            if first_detection is not None and now - first_detection >= seconds:
                phase_end, cpu_end = now, time.process_time()
                break
            time.sleep(.02)
    finally:
        worker.stop()
        worker.thread.join(timeout=3)
    intervals = [b - a for a, b in zip(stamps, stamps[1:])]
    phase_seconds = phase_end - first_detection if phase_end is not None else None
    cpu_percent = (cpu_end - phase_cpu) / phase_seconds * 100 if phase_seconds else None
    return {
        'mode': 'simulation' if demo else 'real_camera',
        'status': 'failed' if error else 'completed', 'error': error,
        'requested_measurement_seconds': seconds,
        'actual_measurement_seconds': round(phase_seconds, 3) if phase_seconds else None,
        'device_ready_seconds': round(ready - started, 3) if ready is not None else None,
        'first_frame_seconds': round(first_frame - started, 3) if first_frame is not None else None,
        'first_detection_seconds': round(first_detection - started, 3) if first_detection is not None else None,
        'actual_frame_resolution': resolution,
        'detection_results_observed': len(stamps),
        'update_interval_median_ms': round(statistics.median(intervals) * 1000, 2) if intervals else None,
        'update_interval_p95_ms': round(percentile(intervals, .95) * 1000, 2) if intervals else None,
        'result_updates_per_second': round((len(stamps) - 1) / (stamps[-1] - stamps[0]), 3)
        if len(stamps) >= 2 and stamps[-1] > stamps[0] else None,
        'result_consumer_delay_p95_ms': round(percentile(consumer_delays, .95) * 1000, 2)
        if consumer_delays else None,
        'mean_faces_per_result': round(statistics.mean(face_counts), 2) if face_counts else None,
        'face_observation_counts': state_counts,
        'process_cpu_percent_single_core_basis': round(cpu_percent, 2) if cpu_percent is not None else None,
        'process_peak_resident_memory_mib': memory_peak_mib(),
        'worker_stopped_within_join': not worker.thread.is_alive(),
        'scope': ('Reuses production CameraWorker without GUI or API. Update interval includes configured pacing, '
                  'so it is not inference latency or display FPS. CPU covers this process across all threads, '
                  'may exceed 100%, excludes startup and the GUI/API processes. Peak memory includes startup. '
                  'No labels are collected, so no accuracy is inferred.')}


def main():
    parser = argparse.ArgumentParser(description='性能数据采集，不保存相机图像，不调用大模型API。')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--camera', action='store_true', help='使用真实摄像头采集检测性能')
    modes.add_argument('--demo', action='store_true', help='只测模拟流程，不代表真实识别性能')
    parser.add_argument('--seconds', type=int, default=30)
    parser.add_argument('--tests', action='store_true', help='同时执行自动测试并保存逐项结果')
    parser.add_argument('--output', type=Path, default=Path('性能测试结果.json'))
    args = parser.parse_args()
    if not 3 <= args.seconds <= 600:
        parser.error('--seconds必须介于3和600之间')
    cfg, warnings = load_config()
    versions = {}
    for name in ('opencv-python', 'mtcnn', 'tensorflow', 'numpy', 'certifi'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    report = {'schema_version': 1, 'generated_at': datetime.now().astimezone().isoformat(),
              'environment': {'os': platform.system(), 'os_release': platform.release(),
                              'architecture': platform.machine(), 'processor': platform.processor(),
                              'python': platform.python_version(), 'dependencies': versions},
              'config': {'camera_index': cfg.camera_index, 'window_seconds': cfg.window_seconds,
                         'max_faces': cfg.max_faces},
              'config_warnings': warnings, 'core_logic': core_benchmark(),
              'automated_tests': automated_tests() if args.tests else None,
              'camera': None}
    if args.camera or args.demo:
        report['camera'] = camera_benchmark(cfg, args.seconds, args.demo)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('结果已保存：' + str(args.output.resolve()))
    print('不包含照片、视频、API密钥；不测量识别准确率或界面帧率。')
    failed = ((report['camera'] and report['camera']['status'] == 'failed') or
              (report['automated_tests'] and not report['automated_tests']['successful']))
    return 1 if failed else 0


if __name__ == '__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
