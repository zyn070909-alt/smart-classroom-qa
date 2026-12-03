"""Local camera acquisition and geometric pose classification."""
import math
import threading
import time
from dataclasses import replace
from numbers import Real

from .platform_support import camera_help, open_camera
from .stats import DOWN, UNKNOWN, UP

DETECTION_INTERVAL = 1.02
FRESH_SECONDS = 2


def pose_ratio(points):
    try:
        left, right, nose, mouth_left, mouth_right = (
            tuple(points[name])
            for name in ('left_eye', 'right_eye', 'nose', 'mouth_left', 'mouth_right')
        )
        if not all(len(p) == 2 and all(isinstance(value, Real) and not isinstance(value, bool)
                                       and math.isfinite(value) for value in p)
                   for p in (left, right, nose, mouth_left, mouth_right)):
            return None
        left, right, nose, mouth_left, mouth_right = (
            tuple(map(float, point)) for point in (left, right, nose, mouth_left, mouth_right)
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if math.dist(left, right) < 5:
        return None
    ex, ey = ((a + b) / 2 for a, b in zip(left, right))
    mx, my = ((a + b) / 2 for a, b in zip(mouth_left, mouth_right))
    vx, vy = mx - ex, my - ey
    ax, ay = nose[0] - ex, nose[1] - ey
    length_squared = vx * vx + vy * vy
    if vy <= 0 or length_squared < 25 or not math.isfinite(length_squared):
        return None
    ratio = (ax * vx + ay * vy) / length_squared
    lateral = abs(ax * vy - ay * vx) / length_squared
    return ratio if 0 <= ratio <= 1.1 and lateral <= 0.6 else None


def _confidence(face):
    try:
        confidence = float(face.get('confidence', 0))
    except (TypeError, ValueError, OverflowError):
        return 0
    return confidence if math.isfinite(confidence) else 0


def classify(face, cfg):
    if _confidence(face) < cfg.min_confidence:
        return UNKNOWN, None
    try:
        x, y, width, height = map(float, face['box'])
    except (KeyError, TypeError, ValueError, OverflowError):
        return UNKNOWN, None
    if not all(map(math.isfinite, (x, y, width, height))) or min(width, height) < cfg.min_face_size:
        return UNKNOWN, None
    ratio = pose_ratio(face.get('keypoints'))
    if ratio is None or cfg.pose_threshold - cfg.pose_margin <= ratio <= cfg.pose_threshold + cfg.pose_margin:
        return UNKNOWN, ratio
    down = (ratio > cfg.pose_threshold) == cfg.down_is_larger
    return (DOWN if down else UP), ratio


class CameraWorker:
    def __init__(self, cfg, session, events, demo=False):
        self.cfg = replace(cfg)
        self.session, self.events, self.demo = session, events, demo
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.latest = self.detect_latest = None
        self.capture_stamp = 0.0
        self.demo_state = UP
        self.thread = threading.Thread(target=self._run, name='pose-detection', daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.cancel.set()

    def frame(self):
        with self.lock:
            return self.latest.copy() if self.latest is not None else None

    def take_detection(self):
        with self.lock:
            detection, self.detect_latest = self.detect_latest, None
            return detection

    def set_demo_state(self, state):
        if state not in (UP, DOWN):
            raise ValueError('模拟状态须为抬头或低头。')
        with self.lock:
            self.demo_state = state

    def _emit(self, kind, value=None):
        self.events.put((self.session, kind, value))

    def _publish(self, faces, capped):
        if not self.cancel.is_set():
            with self.lock:
                self.detect_latest = (time.monotonic(), faces, capped)

    def _run(self):
        try:
            if self.demo:
                self._simulate()
            else:
                self._camera()
        finally:
            with self.lock:
                self.latest = self.detect_latest = None
                self.capture_stamp = 0.0
            self._emit('ended')

    def _simulate(self):
        self._emit('ready')
        while not self.cancel.is_set():
            with self.lock:
                state = self.demo_state
            faces = [{'status': state, 'box': None, 'keypoints': {},
                      'confidence': 1.0, 'ratio': None} for _ in range(3)]
            self._publish(faces, False)
            self.cancel.wait(DETECTION_INTERVAL)

    def _read_frames(self, camera):
        try:
            while not self.cancel.is_set():
                ok, frame = camera.read()
                if not ok or frame is None:
                    raise RuntimeError('empty camera frame')
                with self.lock:
                    self.latest, self.capture_stamp = frame, time.monotonic()
        except Exception:
            if not self.cancel.is_set():
                self._emit('error', '摄像头读取失败。' + camera_help())
                self.cancel.set()
        finally:
            camera.release()

    def _camera(self):
        self._emit('status', '正在加载人脸识别模型…')
        try:
            import cv2
            import tensorflow as tf
            from mtcnn import MTCNN

            tf.config.set_visible_devices([], 'GPU')
            detector = MTCNN(device='CPU:0')
        except Exception:
            if not self.cancel.is_set():
                self._emit('error', '无法加载人脸识别模型，请运行安装依赖入口并检查环境。')
            return
        if self.cancel.is_set():
            return
        self._emit('status', '正在打开摄像头…')
        camera = None
        reader = None
        try:
            camera = open_camera(cv2, self.cfg.camera_index)
            if camera is None:
                if not self.cancel.is_set():
                    self._emit('error', '无法打开摄像头。' + camera_help())
                return
            if self.cancel.is_set():
                return
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, 960)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 540)
            capture = threading.Thread(target=self._read_frames, args=(camera,),
                                       name='camera-capture', daemon=True)
            capture.start()
            reader = capture
            while not self.cancel.is_set():
                with self.lock:
                    if self.latest is not None:
                        break
                self.cancel.wait(.03)
            if not self.cancel.is_set():
                self._emit('ready')
            self._detect(cv2, detector)
        except Exception:
            if not self.cancel.is_set():
                self._emit('error', '视频采集或姿态检测失败。' + camera_help())
        finally:
            self.cancel.set()
            if reader is not None:
                reader.join()
            elif camera is not None:
                camera.release()

    def _detect(self, cv2, detector):
        while not self.cancel.is_set():
            started = time.monotonic()
            with self.lock:
                frame = (self.latest.copy() if self.latest is not None
                         and started - self.capture_stamp <= FRESH_SECONDS else None)
            if frame is not None:
                results = detector.detect_faces(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                ranked = sorted(results, key=_confidence, reverse=True)
                faces = []
                for face in ranked[:self.cfg.max_faces]:
                    status, ratio = classify(face, self.cfg)
                    faces.append(dict(face, status=status, ratio=ratio))
                self._publish(faces, len(ranked) > self.cfg.max_faces)
            self.cancel.wait(max(0, DETECTION_INTERVAL - (time.monotonic() - started)))
