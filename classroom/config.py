"""Public configuration and private API key loading."""
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    camera_index: int = 0
    api_url: str = 'https://api.deepseek.com/chat/completions'
    model: str = 'deepseek-flash'
    window_seconds: int = 10
    trigger_threshold: float = 0.5
    cooldown_seconds: int = 60
    pose_threshold: float = 0.60
    pose_margin: float = 0.04
    down_is_larger: bool = True
    min_confidence: float = 0.95
    min_face_size: int = 45
    max_faces: int = 8


LIMITS = {
    'camera_index': (0, 20),
    'window_seconds': (3, 60),
    'trigger_threshold': (0, 1),
    'cooldown_seconds': (10, 600),
    'pose_threshold': (0.05, 0.95),
    'pose_margin': (0.001, 0.2),
    'min_confidence': (0.5, 1),
    'min_face_size': (20, 300),
    'max_faces': (1, 8),
}


def is_https_url(value):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
        return False
    try:
        url = urlsplit(value)
        port = url.port
        return (url.scheme == 'https' and bool(url.hostname) and url.username is None
                and url.password is None and (port is None or port > 0))
    except ValueError:
        return False


def _valid(field, value, default):
    if field == 'api_url':
        return is_https_url(value)
    if field == 'model':
        return isinstance(value, str) and 1 <= len(value.strip()) <= 100
    if type(default) is bool:
        return type(value) is bool
    low, high = LIMITS[field]
    types = (int,) if type(default) is int else (int, float)
    return type(value) in types and low <= value <= high and math.isfinite(value)


def load_config(path=None):
    path = Path(path) if path is not None else ROOT / 'config.json'
    defaults = asdict(Config())
    try:
        raw = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return Config(), []
    except (ValueError, OSError, RecursionError):
        return Config(), ['无法读取公共配置，已使用默认设置。']
    if not isinstance(raw, dict):
        return Config(), ['公共配置须为 JSON 对象，已使用默认设置。']
    warnings = []
    for field, default in defaults.items():
        if field not in raw:
            continue
        value = raw[field]
        if _valid(field, value, default):
            defaults[field] = value.strip() if isinstance(value, str) else value
        else:
            warnings.append(f'{field} 参数无效，已使用默认值。')
    return Config(**defaults), warnings


def save_config(cfg, path=None):
    path = Path(path) if path is not None else ROOT / 'config.json'
    path.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                    encoding='utf-8')


def load_key():
    import os

    key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
    if key:
        return key
    try:
        raw = json.loads((ROOT / 'config.private.json').read_text(encoding='utf-8-sig'))
    except (ValueError, OSError, RecursionError):
        return ''
    key = raw.get('api_key') if isinstance(raw, dict) else None
    return key.strip() if isinstance(key, str) else ''
