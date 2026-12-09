"""Render one page of a local courseware file, with a temporary Office PDF cache."""
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

VISUAL_KINDS = ('pptx', 'docx', 'pdf')
_OFFICE_LOCATIONS = {
    'darwin': ('/Applications/LibreOffice.app/Contents/MacOS/soffice',),
    'win32': (r'C:\Program Files\LibreOffice\program\soffice.exe',
              r'C:\Program Files (x86)\LibreOffice\program\soffice.exe'),
}
_TIMEOUT = 30
_MAX_EDGE = 2400
_PNG_HEADER = b'\x89PNG\r\n\x1a\n'
_NO_PYMUPDF = 10
_PROCESS_OPTIONS = {'timeout': _TIMEOUT, 'stderr': subprocess.DEVNULL,
                    'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}


class PreviewError(Exception):
    """The original page could not be prepared or rendered."""


@dataclass(frozen=True)
class PreviewPage:
    png: bytes
    count: int


def find_libreoffice():
    for name in ('soffice', 'libreoffice', *_OFFICE_LOCATIONS.get(sys.platform, ())):
        executable = shutil.which(name)
        if executable:
            return executable
    return None


def _check_page(page, count):
    if not 1 <= page <= count:
        raise PreviewError('课件页码超出范围。')


def _render_with_pymupdf(pdf, page):
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            return None
    if not callable(getattr(pymupdf, 'open', None)):
        return None

    with pymupdf.open(str(pdf)) as document:
        if document.needs_pass and not document.authenticate(''):
            raise PreviewError('PDF 已加密。')
        count = document.page_count
        _check_page(page, count)
        selected = document.load_page(page - 1)
        scale = min(2, _MAX_EDGE / max(selected.rect.width, selected.rect.height))
        image = selected.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return PreviewPage(image.tobytes('png'), count)


def _poppler_page_info(pdf, page):
    pdfinfo = shutil.which('pdfinfo')
    if pdfinfo:
        result = subprocess.run([pdfinfo, '-f', str(page), '-l', str(page), str(pdf)],
                                stdout=subprocess.PIPE, **_PROCESS_OPTIONS)
        match = re.search(rb'^Pages:\s*(\d+)', result.stdout, re.MULTILINE)
        if match:
            size = re.search(rb'^Page\s+\d+\s+size:\s+([\d.]+) x ([\d.]+) pts',
                             result.stdout, re.MULTILINE)
            return int(match[1]), max(map(float, size.groups())) if size else None
    from pypdf import PdfReader
    with pdf.open('rb') as source:
        pages = PdfReader(source).pages
        count = len(pages)
        _check_page(page, count)
        box = pages[page - 1].cropbox
        return count, max(float(box.width), float(box.height))


def _render_pdf(pdf, page):
    # PyMuPDF runs in its own process so a native rendering failure stays outside Tk.
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(pdf), str(page)],
                            stdout=subprocess.PIPE, **_PROCESS_OPTIONS)
    if result.returncode == 0:
        count, _, png = result.stdout.partition(b'\n')
        return PreviewPage(png, int(count))
    if result.returncode != _NO_PYMUPDF:
        raise PreviewError('无法渲染 PDF 页面。')

    pdftoppm = shutil.which('pdftoppm')
    if not pdftoppm:
        raise PreviewError('未检测到 PyMuPDF 或 Poppler。')
    count, edge = _poppler_page_info(pdf, page)
    _check_page(page, count)
    scale_limit = ['-scale-to', str(_MAX_EDGE)] if edge is None or 2 * edge > _MAX_EDGE else []
    result = subprocess.run(
        [pdftoppm, '-png', '-r', '144', *scale_limit, '-cropbox',
         '-f', str(page), '-l', str(page), '-singlefile', str(pdf)],
        stdout=subprocess.PIPE, check=True, **_PROCESS_OPTIONS)
    return PreviewPage(result.stdout, count)


class CoursewarePreview:
    """Keep at most one converted PDF until the selected courseware changes."""

    def __init__(self, path):
        self.path = Path(path)
        self._cache = None
        self._cache_key = None
        self._pdf = None
        self._lock = threading.Lock()
        self._closed = threading.Event()

    def _clear_cache(self):
        if self._cache is not None:
            self._cache.cleanup()
            self._cache = self._cache_key = self._pdf = None

    def close(self):
        """Clear temporary files, deferring removal while a worker uses the cache."""
        self._closed.set()
        if self._lock.acquire(blocking=False):
            try:
                self._clear_cache()
            finally:
                self._lock.release()

    def _courseware_pdf(self):
        path = self.path.resolve()
        kind = path.suffix.lower()[1:]
        if kind not in VISUAL_KINDS:
            raise PreviewError('此课件格式仅支持提取文本。')
        if kind == 'pdf':
            return path

        info = path.stat()
        key = path, info.st_mtime_ns, info.st_size
        if key == self._cache_key and self._pdf.is_file():
            return self._pdf
        self._clear_cache()
        soffice = find_libreoffice()
        if not soffice:
            raise PreviewError('未检测到 LibreOffice。')

        cache = tempfile.TemporaryDirectory(prefix='classroom-preview-')
        folder = Path(cache.name)
        pdf = folder / (path.stem + '.pdf')
        try:
            with tempfile.TemporaryDirectory(prefix='profile-', dir=folder) as profile:
                subprocess.run(
                    [soffice, '--headless', '--nologo', '--nodefault', '--norestore',
                     '-env:UserInstallation=' + Path(profile).as_uri(),
                     '--convert-to', 'pdf', '--outdir', str(folder), str(path)],
                    stdout=subprocess.DEVNULL, check=True, **_PROCESS_OPTIONS)
            if not pdf.is_file() or not pdf.stat().st_size:
                raise PreviewError('LibreOffice 未能转换课件。')
        except Exception:
            cache.cleanup()
            raise
        self._cache, self._cache_key, self._pdf = cache, key, pdf
        return pdf

    def render_page(self, page):
        """Render one 1-based page. Call from a worker, outside the Tk event loop."""
        try:
            with self._lock:
                if self._closed.is_set():
                    raise PreviewError('课件预览已关闭。')
                pdf = self._courseware_pdf()
                if self._closed.is_set():
                    raise PreviewError('课件预览已关闭。')
                result = _render_pdf(pdf, page)
                _check_page(page, result.count)
                if not result.png.startswith(_PNG_HEADER):
                    raise PreviewError('无法读取渲染后的页面。')
                return result
        except subprocess.TimeoutExpired as exc:
            raise PreviewError('原版课件渲染超时。') from exc
        except (OSError, subprocess.CalledProcessError, ValueError, ImportError) as exc:
            raise PreviewError('无法渲染原版课件。') from exc
        finally:
            if self._closed.is_set():
                self.close()


if __name__ == '__main__':
    # Worker protocol to avoid transferring native PDF objects across threads.
    result = _render_with_pymupdf(sys.argv[1], int(sys.argv[2]))
    if result is None:
        sys.exit(_NO_PYMUPDF)
    sys.stdout.buffer.write(f'{result.count}\n'.encode('ascii') + result.png)
