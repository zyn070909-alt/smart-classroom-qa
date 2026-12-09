"""Session statistics, request gating, and aggregate CSV export."""
import csv
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

UP, DOWN, UNKNOWN = '抬头', '低头', '无法判定'
REPORT_COLUMNS = ('时间段', '抬头率', '状态')


def percent(up, valid):
    return f'{up / valid:.2%}' if valid else '数据不足'


def _format_period(start, end):
    end_format = '%H:%M:%S' if start.date() == end.date() else '%Y-%m-%d %H:%M:%S'
    return f'{start:%Y-%m-%d %H:%M:%S} - {end:{end_format}}'


@dataclass(frozen=True)
class Snapshot:
    up: int
    down: int
    unknown: int
    window_up: int
    window_valid: int
    samples: int

    @property
    def valid(self):
        return self.up + self.down


class Statistics:
    def __init__(self, window_seconds=10):
        self.window_seconds = window_seconds
        self._reset()

    def _reset(self):
        self.start = self.end = self.started_at = self.last_sample = None
        self._stopped_at = None
        self.total_up = self.total_valid = 0
        self.running = False
        self.window = deque()
        self._report_samples = []
        self.current = (0, 0, 0)

    def begin(self, now, wall=None):
        self._reset()
        self.start = wall if wall is not None else datetime.now()
        self.started_at = now
        self.running = True

    def add(self, now, states):
        if not self.running or (self.last_sample is not None and now - self.last_sample < 1):
            return False
        self.expire(now)
        counts = Counter(states)
        up, down = counts[UP], counts[DOWN]
        valid = up + down
        self.current = (up, down, counts[UNKNOWN])
        self.last_sample = now
        self.window.append((now, up, valid))
        self.total_up += up
        self.total_valid += valid
        if valid:
            self._report_samples.append((now - self.started_at, up, valid))
        return True

    def expire(self, now):
        while self.window and self.window[0][0] <= now - self.window_seconds:
            self.window.popleft()
        if self.last_sample is not None and now - self.last_sample >= 2:
            self.current = (0, 0, 0)

    def snapshot(self, now):
        self.expire(now)
        return Snapshot(*self.current, sum(up for _, up, _ in self.window),
                        sum(valid for _, _, valid in self.window),
                        sum(valid > 0 for _, _, valid in self.window))

    def should_trigger(self, now, threshold):
        if not self.running or now - self.started_at < self.window_seconds:
            return False
        snap = self.snapshot(now)
        return (snap.samples >= 3 and snap.valid > 0 and snap.window_valid > 0
                and snap.window_up / snap.window_valid <= threshold)

    def elapsed_seconds(self, now):
        if self.start is None:
            return 0
        if self.running:
            elapsed = now - self.started_at
        elif self._stopped_at is not None:
            elapsed = self._stopped_at - self.started_at
        else:
            elapsed = (self.end - self.start).total_seconds()
        return max(0, elapsed)

    def stop(self, wall=None, *, now=None):
        if self.running:
            self.end = wall if wall is not None else datetime.now()
            self._stopped_at = now
        self.running = False
        self.current = (0, 0, 0)

    def export_data(self, wall=None, threshold=0.5, bucket_seconds=60):
        if self.start is None:
            raise ValueError('请先开始一次监测。')
        end = self.end or wall or datetime.now()
        bucket_size = timedelta(seconds=bucket_seconds)
        if bucket_size <= timedelta(0):
            raise ValueError('统计时间段长度必须大于零。')
        duration = end - self.start
        full_buckets, remainder = divmod(duration, bucket_size)
        bucket_count = max(1, full_buckets + bool(remainder))
        buckets = [[0, 0] for _ in range(bucket_count)]
        for elapsed_seconds, up, valid in self._report_samples:
            elapsed = timedelta(seconds=elapsed_seconds)
            if timedelta(0) <= elapsed <= duration:
                # Interior boundaries start a new bucket. The final bucket includes the session end.
                index = min(elapsed // bucket_size, bucket_count - 1)
                buckets[index][0] += up
                buckets[index][1] += valid

        rows = []
        for index, (up, valid) in enumerate(buckets):
            bucket_start = self.start + index * bucket_size
            bucket_end = min(bucket_start + bucket_size, end)
            status = '数据不足'
            if valid:
                status = '低于预警线' if up / valid <= threshold else '正常'
            rows.append([_format_period(bucket_start, bucket_end), percent(up, valid), status])
        rows.append([f'本节课汇总（{_format_period(self.start, end)}）',
                     percent(self.total_up, self.total_valid), '-'])
        return rows


class RequestGate:
    def __init__(self, cooldown=60):
        self.cooldown = cooldown
        self.last_auto = None
        self.busy = False

    def cooldown_remaining(self, now):
        if self.last_auto is None:
            return 0
        return max(0, ceil(self.cooldown - (now - self.last_auto)))

    def acquire(self, now, automatic=False):
        if self.busy or (automatic and self.cooldown_remaining(now)):
            return False
        self.busy = True
        if automatic:
            self.last_auto = now
        return True

    def release(self):
        self.busy = False

    def reset_session(self):
        self.last_auto = None


def export_csv(path, rows):
    with open(path, 'w', encoding='utf-8-sig', newline='') as target:
        writer = csv.writer(target)
        writer.writerow(REPORT_COLUMNS)
        writer.writerows(rows)
