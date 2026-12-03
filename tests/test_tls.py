import os
import ssl
import subprocess
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from classroom.llm import _ssl_context, request_question


class TLSTests(unittest.TestCase):
    def test_explicit_bundle_is_respected(self):
        with patch.dict(os.environ, {'SSL_CERT_FILE': '/trusted/company.pem'}), \
                patch('ssl.create_default_context') as factory:
            _ssl_context()
            factory.assert_called_once_with(cafile='/trusted/company.pem')

    def test_certifi_selected_without_environment_override(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.dict('sys.modules', {'certifi': SimpleNamespace(where=lambda: '/trusted/mozilla.pem')}), \
                patch('ssl.create_default_context') as factory:
            _ssl_context()
            factory.assert_called_once_with(cafile='/trusted/mozilla.pem')

    def test_missing_optional_bundle_keeps_verified_system_context(self):
        with patch.dict(os.environ, {}, clear=True), patch.dict('sys.modules', {'certifi': None}):
            context = _ssl_context()
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)

    def error_message(self, error):
        with patch('classroom.llm._ssl_context', return_value=ssl.create_default_context()), \
                patch('urllib.request.build_opener') as factory:
            factory.return_value.open.side_effect = error
            ok, message = request_question('https://example.com', 'm', 'private-key', 'PN结')
            self.assertFalse(ok)
            self.assertNotIn('private-key', message)
            return message

    def test_wrapped_certificate_error_is_not_called_timeout(self):
        message = self.error_message(urllib.error.URLError(
            ssl.SSLCertVerificationError(1, 'private-key CERTIFICATE_VERIFY_FAILED')))
        self.assertIn('证书校验失败', message)
        self.assertNotIn('超时', message)

    def test_direct_certificate_error_is_recognised(self):
        self.assertIn('证书校验失败', self.error_message(ssl.SSLCertVerificationError(1, 'verify failed')))

    def test_timeout_is_distinct_from_connection_failure(self):
        for error in (TimeoutError(), urllib.error.URLError(TimeoutError())):
            with self.subTest(error=type(error).__name__):
                self.assertIn('请求超时', self.error_message(error))
        self.assertIn('无法连接', self.error_message(urllib.error.URLError('private-key DNS error')))

    def test_bad_bundle_path_has_actionable_message(self):
        with patch('classroom.llm._ssl_context', side_effect=FileNotFoundError()):
            ok, message = request_question('https://example.com', 'm', 'private-key', 'PN结')
        self.assertFalse(ok)
        self.assertIn('证书文件不存在', message)

    @unittest.skipUnless(shutil.which('bash'), 'bash unavailable')
    def test_launcher_selects_bundle_and_keeps_user_override(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / '中文 folder with spaces'
            project.mkdir()
            for name in ('mac_launcher.sh', 'Mac_启动.command'):
                shutil.copy(root / name, project / name)
            bundle = project / 'test ca.pem'
            bundle.write_text('test only')
            python = project / '.venv/bin/python'
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/bash\n'
                              'if [ "${1:-}" = "-m" ]; then\n'
                              '  printf "%s/test ca.pem\\n" "$PWD"\n'
                              'else\n'
                              '  printf "CA:%s\\nARG:%s\\n" "${SSL_CERT_FILE:-}" "$*"\n'
                              'fi\n')
            python.chmod(0o755)
            for override in (None, '/trusted/custom ca.pem'):
                env = dict(os.environ)
                env.pop('SSL_CERT_FILE', None)
                if override:
                    env['SSL_CERT_FILE'] = override
                result = subprocess.run(['bash', str(project / 'Mac_启动.command')],
                                        input='\n', text=True, capture_output=True,
                                        env=env, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('CA:' + (override or str(bundle)), result.stdout)
                self.assertIn('ARG:main.py', result.stdout)


if __name__ == '__main__':
    unittest.main()
