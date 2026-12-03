import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from classroom.platform_support import environment_errors, camera_backends, open_camera, camera_help


class PlatformTests(unittest.TestCase):
    def test_native_mac_environment(self):
        self.assertEqual(environment_errors('Darwin','arm64',(3,11),'14.0',64),[])

    def test_mac_rosetta_is_rejected(self):
        self.assertTrue(environment_errors('Darwin','x86_64',(3,11),'14.0',64))

    def test_old_macos_is_rejected_before_package_install(self):
        self.assertTrue(environment_errors('Darwin','arm64',(3,11),'12.7',64))

    def test_windows_64bit_environment(self):
        self.assertEqual(environment_errors('Windows','AMD64',(3,11),'',64),[])
        self.assertTrue(environment_errors('Windows','AMD64',(3,11),'',32))

    def test_wrong_python_version(self):
        self.assertTrue(environment_errors('Darwin','arm64',(3,13),'15.0',64))

    @staticmethod
    def cv():
        cv=Mock();cv.CAP_AVFOUNDATION=1200;cv.CAP_ANY=0;cv.CAP_DSHOW=700;cv.CAP_MSMF=1400
        return cv

    def test_mac_camera_prefers_avfoundation(self):
        cv=self.cv();camera=Mock();camera.isOpened.return_value=True
        cv.VideoCapture.return_value=camera
        self.assertIs(open_camera(cv,1,'Darwin'),camera)
        cv.VideoCapture.assert_called_once_with(1,1200)

    def test_windows_backend_fallback_releases_failed_device(self):
        cv=self.cv();failed=Mock();failed.isOpened.return_value=False
        success=Mock();success.isOpened.return_value=True
        cv.VideoCapture.side_effect=[failed,success]
        self.assertIs(open_camera(cv,0,'Windows'),success)
        failed.release.assert_called_once()
        self.assertEqual(cv.VideoCapture.call_args.args,(0,1400))

    def test_failed_camera_returns_none(self):
        cv=self.cv();camera=Mock();camera.isOpened.return_value=False
        cv.VideoCapture.return_value=camera
        self.assertIsNone(open_camera(cv,0,'Darwin'))
        self.assertEqual(camera.release.call_count,2)
        self.assertIn('隐私与安全性',camera_help('Darwin'))

    @unittest.skipUnless(shutil.which('bash'),'bash unavailable')
    def test_mac_entrypoints_shell_syntax(self):
        root=Path(__file__).resolve().parent.parent
        for p in list(root.glob('*.command'))+[root/'mac_launcher.sh']:
            result=subprocess.run(['bash','-n',str(p)],capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr.decode())

    @unittest.skipUnless(shutil.which('bash'),'bash unavailable')
    def test_mac_launcher_handles_chinese_paths_and_spaces(self):
        root=Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            project=Path(tmp)/'project with spaces 中文';project.mkdir()
            for name in ['mac_launcher.sh','Mac_启动.command']:
                shutil.copy(root/name,project/name)
            executable=project/'.venv/bin/python';executable.parent.mkdir(parents=True)
            executable.write_text('#!/bin/bash\nprintf "LAUNCHED:%s\\n" "$PWD"\nprintf "ARG:%s\\n" "$@"\n')
            executable.chmod(0o755)
            result=subprocess.run(['bash',str(project/'Mac_启动.command')],input='\n',capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('LAUNCHED:'+str(project),result.stdout)
            self.assertIn('ARG:main.py',result.stdout)


if __name__=='__main__':
    unittest.main()
