import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from classroom import courseware_preview as preview

PNG = b'\x89PNG\r\n\x1a\nmock page'


class CoursewarePreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def make_preview(self, name):
        path = self.folder / name
        path.write_bytes(b'courseware')
        renderer = preview.CoursewarePreview(path)
        self.addCleanup(renderer.close)
        return path.resolve(), renderer

    @patch.object(preview.shutil, 'which')
    def test_libreoffice_discovery(self, which):
        soffice = '/path with spaces/libreoffice'
        which.side_effect = [None, soffice]
        self.assertEqual(preview.find_libreoffice(), soffice)
        self.assertEqual(which.call_args_list, [call('soffice'), call('libreoffice')])

        paths = (
            ('darwin', '/Applications/LibreOffice.app/Contents/MacOS/soffice'),
            ('win32', r'C:\Program Files\LibreOffice\program\soffice.exe'),
            ('win32', r'C:\Program Files (x86)\LibreOffice\program\soffice.exe'),
        )
        for system, path in paths:
            with self.subTest(path=path), patch.object(preview.sys, 'platform', system):
                which.side_effect = lambda name: name if name == path else None
                self.assertEqual(preview.find_libreoffice(), path)

    def test_pptx_and_docx_conversion_uses_a_private_profile_and_validates_cache(self):
        for extension in ('pptx', 'docx'):
            with self.subTest(extension=extension):
                source, renderer = self.make_preview(f'课件 名.{extension}')

                def convert(command, **options):
                    folder = Path(command[command.index('--outdir') + 1])
                    self.assertEqual(command[-1], str(source))
                    self.assertIn('--headless', command)
                    self.assertIn('--convert-to', command)
                    self.assertEqual(options['timeout'], 30)
                    self.assertTrue(options['check'])
                    self.assertTrue(any(arg.startswith('-env:UserInstallation=' + folder.as_uri() + '/')
                                        for arg in command))
                    (folder / '课件 名.pdf').write_bytes(b'%PDF-mock')

                with patch.object(preview, 'find_libreoffice', return_value='/soffice'), \
                        patch.object(preview.subprocess, 'run', side_effect=convert) as command, \
                        patch.object(preview, '_render_pdf', return_value=preview.PreviewPage(PNG, 5)) as render:
                    self.assertEqual(renderer.render_page(1).png, PNG)
                    cached = render.call_args.args[0]
                    self.assertTrue(cached.is_file())
                    self.assertEqual(list(cached.parent.iterdir()), [cached])
                    self.assertEqual(renderer.render_page(4).count, 5)
                    render.assert_called_with(cached, 4)
                    command.assert_called_once()

                    source.write_bytes(b'modified courseware')
                    renderer.render_page(1)
                    self.assertEqual(command.call_count, 2)
                    self.assertFalse(cached.parent.exists())
                    cached = render.call_args.args[0]
                    renderer.close()
                    self.assertFalse(cached.parent.exists())

    def test_pdf_renders_only_the_requested_page_without_libreoffice(self):
        source, renderer = self.make_preview('课堂.pdf')
        process = subprocess.CompletedProcess([], 0, stdout=b'5\n' + PNG)
        with patch.object(preview.subprocess, 'run', return_value=process) as command, \
                patch.object(preview, 'find_libreoffice') as office:
            self.assertEqual(renderer.render_page(3), preview.PreviewPage(PNG, 5))
        self.assertEqual(command.call_args.args[0][-2:], [str(source), '3'])
        office.assert_not_called()
        renderer.close()
        self.assertTrue(source.is_file())

    def test_pymupdf_legacy_import_renders_only_one_page(self):
        document = MagicMock()
        document.__enter__.return_value = document
        document.needs_pass = False
        document.page_count = 7
        page = document.load_page.return_value
        page.rect = SimpleNamespace(width=720, height=405)
        page.get_pixmap.return_value.tobytes.return_value = PNG
        with patch.dict('sys.modules', {'pymupdf': None, 'fitz': SimpleNamespace(
                open=lambda path: document, Matrix=lambda x, y: (x, y))}):
            self.assertEqual(preview._render_with_pymupdf('test.pdf', 2), preview.PreviewPage(PNG, 7))
        document.load_page.assert_called_once_with(1)
        page.get_pixmap.assert_called_once_with(matrix=(2, 2), alpha=False)

    def test_poppler_fallback_and_page_bounds(self):
        source, renderer = self.make_preview('课堂.pdf')
        missing = subprocess.CompletedProcess([], preview._NO_PYMUPDF)
        outputs = [missing, subprocess.CompletedProcess([], 0, stdout=b'Pages: 4\nPage    4 size:  612 x 792 pts\n'),
                   subprocess.CompletedProcess([], 0, stdout=PNG)]
        with patch.object(preview.subprocess, 'run', side_effect=outputs) as command, \
                patch.object(preview.shutil, 'which', side_effect=lambda name: name):
            self.assertEqual(renderer.render_page(4), preview.PreviewPage(PNG, 4))
            poppler = command.call_args.args[0]
            self.assertEqual(poppler[:4], ['pdftoppm', '-png', '-r', '144'])
            self.assertNotIn('-scale-to', poppler)
            self.assertEqual(poppler[-6:], ['-f', '4', '-l', '4', '-singlefile', str(source)])

        with patch.object(preview.subprocess, 'run', return_value=missing) as command, \
                patch.object(preview.shutil, 'which', return_value='pdftoppm'), \
                patch.object(preview, '_poppler_page_info', return_value=(4, 792)):
            for page in (0, 5):
                with self.assertRaisesRegex(preview.PreviewError, '页码超出'):
                    renderer.render_page(page)
            self.assertEqual(command.call_count, 2)

    def test_missing_backends_and_conversion_timeout(self):
        _, office = self.make_preview('课堂.pptx')
        with patch.object(preview, 'find_libreoffice', return_value=None):
            with self.assertRaisesRegex(preview.PreviewError, 'LibreOffice'):
                office.render_page(1)
        with patch.object(preview, 'find_libreoffice', return_value='soffice'), \
                patch.object(preview.subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 30)) as run:
            with self.assertRaisesRegex(preview.PreviewError, '超时'):
                office.render_page(1)
            command = run.call_args.args[0]
            self.assertFalse(Path(command[command.index('--outdir') + 1]).exists())

        _, pdf = self.make_preview('课堂.pdf')
        process = subprocess.CompletedProcess([], preview._NO_PYMUPDF)
        with patch.object(preview.subprocess, 'run', return_value=process), \
                patch.object(preview.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(preview.PreviewError, 'PyMuPDF 或 Poppler'):
                pdf.render_page(1)

    def test_close_defers_cleanup_until_running_render_finishes(self):
        _, renderer = self.make_preview('课堂.pptx')
        entered, finish = threading.Event(), threading.Event()

        def convert(command, **_options):
            folder = Path(command[command.index('--outdir') + 1])
            (folder / '课堂.pdf').write_bytes(b'%PDF-mock')

        def render(path, _page):
            entered.set()
            finish.wait(3)
            return preview.PreviewPage(PNG, 1)

        results = []
        with patch.object(preview, 'find_libreoffice', return_value='soffice'), \
                patch.object(preview.subprocess, 'run', side_effect=convert), \
                patch.object(preview, '_render_pdf', side_effect=render) as render_mock:
            worker = threading.Thread(target=lambda: results.append(renderer.render_page(1)))
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                pdf = render_mock.call_args.args[0]
                renderer.close()
                self.assertTrue(pdf.is_file())
            finally:
                finish.set()
                worker.join(3)
        self.assertEqual(results, [preview.PreviewPage(PNG, 1)])
        self.assertFalse(pdf.parent.exists())
