"""Platform requirements and camera backend selection."""
import platform
import struct
import sys


def environment_errors(system=None, machine=None, python_version=None, mac_version=None, bits=None):
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    python_version = python_version if python_version is not None else sys.version_info
    mac_version = mac_version if mac_version is not None else platform.mac_ver()[0]
    bits = bits if bits is not None else struct.calcsize('P') * 8
    errors = []
    if tuple(python_version[:2]) != (3, 11):
        errors.append('请使用 Python 3.11。')
    if bits != 64:
        errors.append('请使用 64 位 Python。')
    if system == 'Darwin':
        if machine != 'arm64':
            errors.append('Mac 需要 Apple Silicon 原生 arm64 Python。')
        major = mac_version.split('.')[0]
        if not major.isdecimal() or int(major) < 13:
            errors.append('Mac 需要 macOS 13 或更高版本。')
    elif system == 'Windows':
        if machine not in {'amd64', 'x86_64'}:
            errors.append('Windows 需要 x86-64 Python。')
    else:
        errors.append('识别依赖的部署目标为 Windows x86-64 和 Apple Silicon Mac。')
    return errors


def camera_backends(cv2, system=None):
    preferred = {
        'Darwin': ('CAP_AVFOUNDATION',),
        'Windows': ('CAP_DSHOW', 'CAP_MSMF'),
    }.get(system or platform.system(), ())
    return [getattr(cv2, name) for name in preferred + ('CAP_ANY',) if hasattr(cv2, name)]


def open_camera(cv2, index, system=None):
    camera_error = getattr(cv2, 'error', None)
    recoverable = (OSError, RuntimeError)
    if isinstance(camera_error, type) and issubclass(camera_error, Exception):
        recoverable += (camera_error,)
    for backend in camera_backends(cv2, system):
        camera = None
        opened = False
        try:
            camera = cv2.VideoCapture(index, backend)
            opened = camera is not None and camera.isOpened()
            if opened:
                return camera
        except recoverable:
            pass
        finally:
            if camera is not None and not opened:
                try:
                    camera.release()
                except recoverable:
                    pass
    return None


def camera_help(system=None):
    return {
        'Darwin': '请检查相机连接及编号，并在「系统设置 → 隐私与安全性 → 摄像头」授权实际启动程序。',
        'Windows': '请检查相机连接及编号，并在设置的摄像头隐私页允许桌面应用访问。',
    }.get(system or platform.system(), '请检查相机连接、设备编号和访问权限。')
