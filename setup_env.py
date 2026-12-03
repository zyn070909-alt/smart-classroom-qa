"""Cross-platform installer using the selected Python 3.11 interpreter."""
import argparse
import platform
import subprocess
import sys
import venv
from pathlib import Path
from classroom.platform_support import environment_errors

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description='安装项目独立环境，不修改系统Python包')
    parser.add_argument('--demo-only', action='store_true', help='只准备模拟模式，不下载识别依赖')
    args = parser.parse_args()
    errors = environment_errors()
    try:
        import tkinter
        print('Tcl/Tk：', tkinter.TkVersion)
    except ImportError:
        errors.append('此Python缺少Tkinter。Mac建议使用python.org的universal2安装器；Windows请补装Tcl/Tk组件。')
    print('系统：', platform.system(), platform.machine())
    print('Python：', sys.version.split()[0], sys.executable)
    if errors:
        for error in errors:print('检查未通过：'+error)
        return 1
    env = ROOT / '.venv'
    python = env / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    if python.exists():
        check = subprocess.run([str(python), '-c',
            'import sys,platform; print(platform.machine()); raise SystemExit(sys.version_info[:2] != (3,11))'],
            capture_output=True, text=True)
        if check.returncode or (sys.platform == 'darwin' and check.stdout.strip().lower() not in ('arm64','aarch64')):
            print('已有.venv与当前目标不兼容。请将项目中的.venv目录改名保留后，再重新安装。')
            return 1
    else:
        print('正在创建项目独立环境…')
        venv.EnvBuilder(with_pip=True).create(env)
    if args.demo_only:
        print('模拟环境准备完成；模拟模式无需TensorFlow或OpenCV。')
        return 0
    req = 'requirements-macos-arm64.txt' if sys.platform == 'darwin' else 'requirements-windows.txt' if sys.platform == 'win32' else 'requirements.txt'
    subprocess.run([str(python), '-m', 'pip', 'install', '--upgrade', 'pip'], check=True)
    subprocess.run([str(python), '-m', 'pip', 'install', '--only-binary=:all:', '-r', str(ROOT/req)], check=True)
    subprocess.run([str(python), '-m', 'pip', 'check'], check=True)
    print('正在检查模型能否加载（此步骤不启用摄像头）…')
    subprocess.run([str(python), '-c',
        'import os; os.environ["TF_CPP_MIN_LOG_LEVEL"]="2"; '
        'import cv2; import tkinter; from PIL import Image; from mtcnn import MTCNN; '
        'MTCNN(device="CPU:0"); print("依赖和模型加载检查通过。")'], check=True)
    print('安装完成，请打开本系统对应的启动文件。')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, subprocess.CalledProcessError) as exc:
        print('安装未完成。请保留上方错误提示，检查网络、磁盘空间和Python安装。')
        raise SystemExit(1)
