"""Session statistics, request gating, and aggregate CSV export."""
import csv
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime
from math import ceil

UP, DOWN, UNKNOWN = '抬头', '低头', '无法判定'
REPORT_COLUMNS = ('开始时间', '结束时间', '有效观测数（人次样本）', '抬头观测数（人次样本）', '累计抬头率')


def percent(up, valid):
    return f'{up / valid:.2%}' if valid else '数据不足'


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
        self.total_up = self.total_valid = 0
        self.running = False
        self.window = deque()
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

    def stop(self, wall=None):
        if self.running:
            self.end = wall if wall is not None else datetime.now()
        self.running = False
        self.current = (0, 0, 0)

    def export_data(self, wall=None):
        if self.start is None:
            raise ValueError('请先开始一次监测。')
        end = self.end or wall or datetime.now()
        return [self.start.strftime('%Y-%m-%d %H:%M:%S'), end.strftime('%Y-%m-%d %H:%M:%S'),
                self.total_valid, self.total_up, percent(self.total_up, self.total_valid)]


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


def export_csv(path, values):
    with open(path, 'w', encoding='utf-8-sig', newline='') as target:
        csv.writer(target).writerows([REPORT_COLUMNS, values])
