"""Read-only diagnostic; no camera access, network request or key output."""
import importlib.util
import platform
import sys
from classroom.platform_support import environment_errors
from classroom.config import load_config, load_key


def main():
    print('系统：', platform.system(), platform.machine(), platform.mac_ver()[0])
    print('Python：', sys.version.split()[0])
    issues = environment_errors()
    for name in ('tkinter', 'cv2', 'PIL', 'numpy', 'mtcnn', 'tensorflow'):
        found = importlib.util.find_spec(name) is not None
        print(name+'：'+('已安装' if found else '未安装'))
        if not found:issues.append(name+' 尚未安装')
    pdf_backend = next((name for name in ('pypdf', 'pymupdf', 'fitz')
                        if importlib.util.find_spec(name) is not None), None)
    print('PDF 课件解析：' + (f'已支持（{pdf_backend}）' if pdf_backend else
                        '未安装 pypdf 或 PyMuPDF，可使用其他课件格式'))
    cfg,warnings = load_config()
    print('摄像头编号：',cfg.camera_index)
    print('API密钥：', '已配置（不展示内容）' if load_key() else '未配置，可稍后在软件设置中填写')
    print('说明：本检查不打开摄像头，不调用API，不验证密钥有效性。')
    for message in issues+warnings:print('提示：'+message)
    return 1 if issues else 0


if __name__ == '__main__':
    raise SystemExit(main())
