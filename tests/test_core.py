import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from classroom.config import Config, load_config
from classroom.stats import Statistics, RequestGate, UP, DOWN, UNKNOWN, export_csv
from classroom.vision import classify, pose_ratio, CameraWorker
from classroom.llm import payload, request_question, generate_with_deadline, validate_knowledge


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.stats = Statistics()
        self.stats.begin(0, datetime(2026, 10, 20, 8, 0, 0))

    def test_unknown_excluded_and_weighted_window(self):
        self.stats.add(0, [UP, UNKNOWN])
        self.stats.add(1, [DOWN, DOWN, DOWN])
        s = self.stats.snapshot(1)
        self.assertEqual((s.window_up, s.window_valid), (1, 4))
        self.assertEqual(self.stats.total_valid, 4)

    def test_duplicate_subsecond_sample_not_counted(self):
        self.assertTrue(self.stats.add(0, [UP]))
        self.assertFalse(self.stats.add(.5, [DOWN]))
        self.assertEqual(self.stats.total_valid, 1)

    def test_expiry_uses_timestamps(self):
        self.stats.add(0, [UP])
        self.stats.add(5, [DOWN])
        self.assertEqual(self.stats.snapshot(10).window_valid, 1)
        self.assertEqual(self.stats.snapshot(15).window_valid, 0)

    def test_no_observation_no_trigger(self):
        for t in range(11):self.stats.add(t, [UNKNOWN])
        self.assertFalse(self.stats.should_trigger(10, .5))

    def test_warmup_and_threshold_inclusive(self):
        for t in range(11):
            self.stats.add(t,[UP, DOWN])
            if t<10:self.assertFalse(self.stats.should_trigger(t,.5))
        self.assertTrue(self.stats.should_trigger(10,.5))
        self.assertFalse(self.stats.should_trigger(10,.49))

    def test_last_empty_prevents_trigger(self):
        for t in range(10):self.stats.add(t,[DOWN])
        self.stats.add(10,[])
        self.assertFalse(self.stats.should_trigger(10,.5))

    def test_three_valid_samples_required(self):
        self.stats.add(8,[DOWN]);self.stats.add(10,[DOWN])
        self.assertFalse(self.stats.should_trigger(10,.5))

    def test_stale_current_cleared(self):
        self.stats.add(0,[UP])
        self.assertEqual(self.stats.snapshot(2).valid,0)

    def test_stop_rejects_late_results_and_preserves_totals(self):
        self.stats.add(0, [UP])
        self.stats.add(60, [DOWN])
        self.stats.stop(self.stats.start + timedelta(seconds=65))
        self.assertFalse(self.stats.add(66, [UP]))
        self.assertEqual((self.stats.total_up, self.stats.total_valid), (1, 2))
        self.assertEqual(self.stats.export_data(wall=self.stats.start + timedelta(minutes=10)), [
            ['2026-10-20 08:00:00 - 08:01:00', '100.00%', '正常'],
            ['2026-10-20 08:01:00 - 08:01:05', '0.00%', '低于预警线'],
            ['本节课汇总（2026-10-20 08:00:00 - 08:01:05）', '50.00%', '-'],
        ])

    def test_begin_resets_session(self):
        self.stats.add(0, [UP])
        self.stats.begin(100, self.stats.start)
        self.assertEqual(self.stats.total_valid, 0)
        self.assertFalse(self.stats.window)
        self.assertEqual(self.stats.export_data(wall=self.stats.start)[0][1:], ['数据不足', '数据不足'])

    def test_export_minutes_keeps_empty_intervals_and_weighted_summary(self):
        self.stats.add(0, [UP, DOWN, UNKNOWN])
        self.stats.add(119, [UNKNOWN])
        self.stats.add(120, [UP, UP, UP, DOWN])
        end = self.stats.start + timedelta(seconds=135)
        self.assertEqual(self.stats.export_data(wall=end), [
            ['2026-10-20 08:00:00 - 08:01:00', '50.00%', '低于预警线'],
            ['2026-10-20 08:01:00 - 08:02:00', '数据不足', '数据不足'],
            ['2026-10-20 08:02:00 - 08:02:15', '75.00%', '正常'],
            ['本节课汇总（2026-10-20 08:00:00 - 08:02:15）', '66.67%', '-'],
        ])
        self.assertEqual(self.stats.export_data(wall=end, threshold=0.75)[2][2], '低于预警线')

    def test_export_custom_buckets_cross_midnight_and_include_exact_end(self):
        start = datetime(2026, 10, 20, 23, 59, 55)
        self.stats.begin(100, start)
        self.stats.add(100, [DOWN])
        self.stats.add(105, [UP])
        self.stats.add(110, [DOWN])
        self.assertEqual(self.stats.export_data(wall=start + timedelta(seconds=10), bucket_seconds=5), [
            ['2026-10-20 23:59:55 - 2026-10-21 00:00:00', '0.00%', '低于预警线'],
            ['2026-10-21 00:00:00 - 00:00:05', '50.00%', '低于预警线'],
            ['本节课汇总（2026-10-20 23:59:55 - 2026-10-21 00:00:05）', '33.33%', '-'],
        ])

    def test_csv_unicode_and_no_faces_or_key(self):
        self.stats.add(0, [UP, DOWN])
        end = self.stats.start + timedelta(seconds=12)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'report.csv'
            export_csv(path, self.stats.export_data(wall=end))
            contents = path.read_bytes()
        self.assertTrue(contents.startswith(b'\xef\xbb\xbf'))
        # The complete file is limited to the three public fields and aggregate values.
        self.assertEqual(contents.decode('utf-8-sig'),
                         '时间段,抬头率,状态\r\n'
                         '2026-10-20 08:00:00 - 08:00:12,50.00%,低于预警线\r\n'
                         '本节课汇总（2026-10-20 08:00:00 - 08:00:12）,50.00%,-\r\n')

    def test_export_empty(self):
        self.assertEqual(self.stats.export_data(wall=self.stats.start), [
            ['2026-10-20 08:00:00 - 08:00:00', '数据不足', '数据不足'],
            ['本节课汇总（2026-10-20 08:00:00 - 08:00:00）', '数据不足', '-'],
        ])

    def test_running_export_defaults_to_current_wall_time(self):
        end = self.stats.start + timedelta(seconds=20)
        with patch('classroom.stats.datetime') as clock:
            clock.now.return_value = end
            rows = self.stats.export_data()
        self.assertEqual(rows[0], ['2026-10-20 08:00:00 - 08:00:20', '数据不足', '数据不足'])

    def test_export_before_begin(self):
        with self.assertRaisesRegex(ValueError, '^请先开始一次监测。$'):
            Statistics().export_data()


class GateTests(unittest.TestCase):
    def test_busy_and_failure_cooldown(self):
        gate=RequestGate(60)
        self.assertTrue(gate.acquire(0,True))
        self.assertFalse(gate.acquire(1))
        gate.release()
        self.assertFalse(gate.acquire(59,True))
        self.assertTrue(gate.acquire(60,True))

    def test_manual_bypasses_only_cooldown(self):
        gate=RequestGate();gate.acquire(0,True);gate.release()
        self.assertTrue(gate.acquire(1,False))
        self.assertFalse(gate.acquire(2,False))

    def test_reset_preserves_inflight_request(self):
        gate=RequestGate();gate.acquire(0,True);gate.reset_session()
        self.assertTrue(gate.busy)
        self.assertIsNone(gate.last_auto)


class VisionTests(unittest.TestCase):
    @staticmethod
    def face(y=40):
        return {'confidence':.99,'box':[0,0,100,100], 'keypoints':{
            'left_eye':(20,20),'right_eye':(80,20),'nose':(50,y),
            'mouth_left':(30,80),'mouth_right':(70,80)}}

    def test_up_down_and_margin(self):
        cfg=Config()
        self.assertEqual(classify(self.face(40),cfg)[0],UP)
        self.assertEqual(classify(self.face(70),cfg)[0],DOWN)
        self.assertEqual(classify(self.face(56),cfg)[0],UNKNOWN)

    def test_inverted_direction(self):
        self.assertEqual(classify(self.face(40),Config(down_is_larger=False))[0],DOWN)

    def test_bad_geometry_and_small_face(self):
        self.assertIsNone(pose_ratio({}))
        f=self.face();f['box'][2]=10
        self.assertEqual(classify(f,Config())[0],UNKNOWN)
        f=self.face();f['keypoints']['nose']=(float('nan'),30)
        self.assertEqual(classify(f,Config())[0],UNKNOWN)

    def test_low_confidence(self):
        f=self.face();f['confidence']=.8
        self.assertEqual(classify(f,Config())[0],UNKNOWN)

    def test_ratio_is_scale_invariant(self):
        points=self.face()['keypoints']
        scaled={k:(2*x+20,2*y-10) for k,(x,y) in points.items()}
        self.assertAlmostEqual(pose_ratio(points),pose_ratio(scaled))


class ConfigTests(unittest.TestCase):
    def test_invalid_values_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'config.json'
            p.write_text(json.dumps({'window_seconds':0,'api_url':'http://example.com','camera_index':True,
                                     'pose_threshold':float('nan'),'max_faces':9}),encoding='utf-8')
            cfg,warnings=load_config(p)
            self.assertEqual(len(warnings),5)
            self.assertEqual(cfg,Config())

    def test_missing_configuration_uses_defaults(self):
        cfg,warnings=load_config('/not/a/real/path')
        self.assertEqual(cfg,Config());self.assertEqual(warnings,[])


class LLMTests(unittest.TestCase):
    def test_knowledge_bounds(self):
        self.assertEqual(validate_knowledge('  二极管  '),'二极管')
        for text in ['  ','a'*501]:self.assertRaises(ValueError,validate_knowledge,text)

    def test_payload_only_text(self):
        body=payload('PN结','demo-model')
        self.assertEqual(set(body),{'model','stream','max_tokens','thinking','messages'})
        self.assertEqual(body['thinking']['type'],'disabled')
        self.assertEqual(body['messages'][1]['content'],'PN结')

    def test_missing_key_and_https(self):
        self.assertFalse(request_question('https://example.com','m','','PN结')[0])
        self.assertFalse(request_question('http://example.com','m','secret','PN结')[0])

    def test_success_and_bad_response(self):
        class Response:
            def __init__(self,data):self.data=data
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,n):return self.data
        with patch('urllib.request.build_opener') as factory:
            factory.return_value.open.return_value=Response(json.dumps({'choices':[{'message':{'content':'课堂提问：什么是PN结？'}}]}).encode())
            ok,text=request_question('https://example.com','m','secret','PN结')
            self.assertTrue(ok);self.assertIn('PN结',text)
            factory.return_value.open.return_value=Response(b'{bad')
            self.assertFalse(request_question('https://example.com','m','secret','PN结')[0])

    def test_http_errors_do_not_expose_secret(self):
        with patch('urllib.request.build_opener') as factory:
            factory.return_value.open.side_effect=urllib.error.HTTPError('https://example.com',401,'secret',{},None)
            ok,text=request_question('https://example.com','m','secret','PN结')
            self.assertFalse(ok);self.assertNotIn('secret',text)

    def test_hard_deadline_process_is_cleaned_up(self):
        # A deadline shorter than spawn startup verifies cancellation without internet.
        ok,text=generate_with_deadline('https://example.invalid','m','x','PN结',seconds=.001)
        self.assertFalse(ok);self.assertIn('20秒',text)


if __name__=='__main__':
    unittest.main()
