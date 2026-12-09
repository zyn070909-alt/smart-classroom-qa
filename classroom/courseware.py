"""Extract a bounded text excerpt from a local classroom document."""
import re
import stat
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

SUPPORTED_EXTENSIONS = ('.pptx', '.docx', '.pdf', '.txt', '.md')
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ARCHIVE_XML_BYTES = 20 * 1024 * 1024
MAX_COURSEWARE_CHARS = 24000

_SLIDE = re.compile(r'ppt/slides/slide([0-9]+)\.xml')
_PAGE_LABEL = re.compile(r'【第 \d+ 页】\n')
_PRIVATE_USE = re.compile(r'[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]')
_DRAWING_NS = ('{http://schemas.openxmlformats.org/drawingml/2006/main}',
               '{http://purl.oclc.org/ooxml/drawingml/main}')
_XML_LIMIT_ERROR = '课件 XML 解压后超过 20 MiB，请拆分或精简课件。'
_FILE_LIMIT_ERROR = '课件文件超过 20 MiB，请拆分或精简后上传。'
_PDF_ENCRYPTED = 'PDF 已加密，无法读取。请先另存为无需密码的 PDF 后上传。'


@dataclass(frozen=True)
class Courseware:
    name: str
    path: Path
    kind: str
    text: str
    total_chars: int
    truncated: bool
    sections: int | None = None


def _normalize(text):
    text = _PRIVATE_USE.sub('', text)
    text = '\n'.join(re.sub(r'\s+', ' ', line).strip() for line in text.splitlines())
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def _decode_text(data):
    for encoding in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError('无法识别文本编码，请另存为 UTF-8 后上传。')


class _OfficeTreeBuilder(ET.TreeBuilder):
    def doctype(self, _name, _pubid, _system):
        raise ValueError('课件 XML 含有不受支持的文档类型声明。')


def _read_xml(archive, parts):
    remaining = MAX_ARCHIVE_XML_BYTES
    if sum(part.file_size for part in parts) > remaining:
        raise ValueError(_XML_LIMIT_ERROR)
    for part in parts:
        with archive.open(part) as source:
            data = source.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError(_XML_LIMIT_ERROR)
        yield ET.fromstring(data, parser=ET.XMLParser(target=_OfficeTreeBuilder()))


def _paragraph_text(root, ns, breaks):
    lines = []
    text_tag = ns + 't'
    for paragraph in root.iter(ns + 'p'):
        lines.append(''.join((node.text or '') if node.tag == text_tag else breaks.get(node.tag, '')
                             for node in paragraph.iter()))
    return '\n'.join(lines)


def _join_pages(pages):
    sections, count = [], 0
    for count, page in enumerate(pages, 1):
        text = _normalize(page or '')
        if text:
            sections.append(f'【第 {count} 页】\n{text}')
    return '\n\n'.join(sections), count


def _read_office(source, kind):
    try:
        with zipfile.ZipFile(source) as archive:
            if kind == 'docx':
                root, = _read_xml(archive, [archive.getinfo('word/document.xml')])
                ns = root.tag.partition('}')[0] + '}'
                text = _paragraph_text(root, ns, {ns + 'tab': ' ', ns + 'br': '\n', ns + 'cr': '\n'})
                return _normalize(text), None
            slides = []
            for part in archive.infolist():
                match = _SLIDE.fullmatch(part.filename)
                if match:
                    slides.append((int(match[1]), part))
            slides.sort(key=lambda slide: slide[0])
            return _join_pages(
                '\n'.join(_paragraph_text(root, ns, {ns + 'br': '\n'}) for ns in _DRAWING_NS)
                for root in _read_xml(archive, [part for _, part in slides]))
    except (ET.ParseError, zipfile.BadZipFile, zlib.error, OSError, EOFError, KeyError, RuntimeError) as exc:
        raise ValueError(f'无法解析 .{kind} 课件，请检查文件是否损坏或已加密。') from exc


def _read_pdf(source):
    try:
        from pypdf import PdfReader
        from pypdf.errors import DependencyError
    except ImportError:
        return _read_pdf_with_pymupdf(source)

    try:
        pdf = PdfReader(source)
    except DependencyError as exc:
        raise ValueError(_PDF_ENCRYPTED) from exc
    except Exception as exc:
        raise ValueError('无法打开 PDF，请检查文件是否损坏。') from exc
    if pdf.is_encrypted:
        try:
            unlocked = pdf.decrypt('')
        except Exception as exc:
            raise ValueError(_PDF_ENCRYPTED) from exc
        if not unlocked:
            raise ValueError(_PDF_ENCRYPTED)
    try:
        return _join_pages(page.extract_text() for page in pdf.pages)
    except Exception as exc:
        raise ValueError('无法提取 PDF 文字，请检查文件是否损坏。') from exc


def _read_pdf_with_pymupdf(source):
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            pymupdf = None
    open_pdf = getattr(pymupdf, 'open', None)
    if not callable(open_pdf):
        raise ValueError('PDF 解析需要安装 pypdf 或 PyMuPDF，也可转为 .pptx、.docx 或 .txt 后上传。')
    try:
        with open_pdf(stream=source.read(), filetype='pdf') as pdf:
            locked = pdf.needs_pass
            if not locked:
                return _join_pages(page.get_text() for page in pdf)
    except Exception as exc:
        raise ValueError('无法提取 PDF 文字，请检查文件是否损坏。') from exc
    raise ValueError(_PDF_ENCRYPTED)


def _excerpt(text, limit):
    first_page = _PAGE_LABEL.match(text)
    if first_page and first_page.end() >= limit:
        return text[first_page.end():first_page.end() + limit].rstrip()
    prefix = text[:limit]
    start = max(int(limit * .85), first_page.end() if first_page else 0)
    # Prefer a paragraph, sentence or word boundary close to the limit.
    for separators in (r'\n', r'[。！？；.!?;]', r' '):
        boundaries = list(re.finditer(separators, prefix[start:]))
        if boundaries:
            prefix = prefix[:start + boundaries[-1].end()].rstrip()
            break
    # Avoid leaving a full or partial final page label without any content.
    if first_page:
        last_break = text.rfind('\n\n', 0, len(prefix) + 1)
        label = _PAGE_LABEL.match(text, last_break + 2) if last_break != -1 else None
        if label and label.end() >= len(prefix):
            prefix = prefix[:last_break]
    return prefix.rstrip()


def load_courseware(path, max_chars=MAX_COURSEWARE_CHARS, *, allow_image_only=False) -> Courseware:
    if type(max_chars) is not int or max_chars < 1:
        raise ValueError('课件节选字数上限必须为正整数。')
    path = Path(path)
    extension = path.suffix.lower()
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('请选择一个普通课件文件。')
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError(_FILE_LIMIT_ERROR)
        if extension in ('.ppt', '.doc'):
            raise ValueError('暂不支持旧版 .ppt 或 .doc，请先另存为 .pptx、.docx 或 PDF 后上传。')
        if extension not in SUPPORTED_EXTENSIONS:
            raise ValueError('不支持该课件格式，请上传 ' + '、'.join(SUPPORTED_EXTENSIONS) + ' 文件。')

        with path.open('rb') as source:
            data = source.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError as exc:
        raise ValueError('课件文件不存在，请重新选择。') from exc
    except OSError as exc:
        raise ValueError('无法读取课件文件，请检查文件权限。') from exc

    if len(data) > MAX_FILE_BYTES:
        raise ValueError(_FILE_LIMIT_ERROR)
    if not data:
        raise ValueError('课件文件为空，请选择包含文字的课件。')
    kind = extension[1:]
    if kind in ('txt', 'md'):
        text, sections = _normalize(_decode_text(data)), None
    elif kind == 'pdf':
        text, sections = _read_pdf(BytesIO(data))
    else:
        text, sections = _read_office(BytesIO(data), kind)

    if not text and (not allow_image_only or kind in ('txt', 'md')):
        raise ValueError('未提取到文字。纯图片或扫描版课件请先进行文字识别，或换用含文字的文件。')
    total_chars = len(text)
    truncated = total_chars > max_chars
    if truncated:
        text = _excerpt(text, max_chars)
    return Courseware(path.name, path, kind, text, total_chars, truncated, sections)


def format_courseware_summary(courseware, max_name_chars=None):
    name = ' '.join(courseware.name.split())
    if max_name_chars is not None and len(name) > max_name_chars:
        name = name[:max_name_chars - 1] + '…'
    details = [name]
    if courseware.sections is not None:
        details.append(f'{courseware.sections} 页')
    details.append(f'{courseware.total_chars} 字')
    if courseware.truncated:
        details.append('已截断')
    return ' · '.join(details)
