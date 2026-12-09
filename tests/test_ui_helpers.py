import csv
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from classroom.config import Config
from classroom.courseware import Courseware
from classroom.courseware_preview import PreviewPage
from classroom.gui import App, calibration_values, format_duration, split_answer, trend_segments
from classroom.stats import DOWN, UP, RequestGate, Statistics


class CoursewarePreviewWindowTests(unittest.TestCase):
    def open_preview(self, kind='pptx'):
        path = Path('课件.' + kind)
        app = App.__new__(App)
        app.courseware = Courseware(path.name, path, kind, '提取内容', 4, False, 2)
        app.courseware_dialog = app.courseware_preview_result = None
        app.courseware_renderer = Mock()
        app._dialog = Mock()
        buttons, callbacks = {}, {}

        def button(_parent, text, callback, *args, **kwargs):
            callbacks[text] = callback
            buttons[text] = Mock()
            return buttons[text]

        app._button = button
        app._label = Mock()
        app.preview_status = Mock()
        app._label.side_effect = lambda *args, **kwargs: (
            app.preview_status if kwargs.get('wraplength') == 460 else Mock())
        app._courseware_text_view = Mock()
        app._request_courseware_page = Mock()
        with patch('classroom.gui.tk.Frame', side_effect=lambda *args, **kwargs: Mock()), \
                patch('classroom.gui.CoursewarePageCanvas') as canvas:
            app._preview_courseware()
        return app, buttons, callbacks, canvas.return_value

    def test_default_original_view_and_navigation_boundaries(self):
        app, buttons, callbacks, canvas = self.open_preview()
        request = app._request_courseware_page
        first, receive = request.call_args.args
        self.assertEqual(first, 1)
        buttons['原版画面'].set_enabled.assert_called_with(False)
        receive(1, PreviewPage(b'first', 2))
        canvas.set_page.assert_called_once_with(b'first')
        buttons['上一页'].set_enabled.assert_called_with(False)
        callbacks['上一页']()
        request.assert_called_once()

        bindings = dict((event, callback) for (event, callback), _ in app.courseware_dialog.bind.call_args_list)
        bindings['<Right>'](None)
        request.assert_called_with(2, receive)
        receive(2, PreviewPage(b'second', 2))
        buttons['下一页'].set_enabled.assert_called_with(False)
        bindings['<Next>'](None)
        self.assertEqual(request.call_count, 2)
        bindings['<Prior>'](None)
        request.assert_called_with(1, receive)

    def test_failure_switches_to_text_with_notice_and_system_open(self):
        app, buttons, callbacks, canvas = self.open_preview()
        _, receive = app._request_courseware_page.call_args.args
        receive(1, None)
        app._courseware_text_view.return_value.pack.assert_called_with(fill='both', expand=True)
        buttons['原版画面'].set_enabled.assert_called_with(False)
        self.assertIn('用系统应用打开', callbacks)
        self.assertIn('复制提取文本', callbacks)
        self.assertIn('已切换为提取文本', app.preview_status.configure.call_args.kwargs['text'])
        canvas.set_page.assert_not_called()

    def test_plain_text_skips_original_view(self):
        app, buttons, _, _ = self.open_preview('txt')
        app._courseware_text_view.return_value.pack.assert_called_once()
        app._request_courseware_page.assert_not_called()
        self.assertNotIn('原版画面', buttons)

    def test_destroy_ignores_late_render_completion(self):
        app, _, _, _ = self.open_preview()
        dialog = app.courseware_dialog
        callback = Mock()
        token = object()
        app.courseware_preview_result = token, 1, callback
        destroy = next(args[1] for args, _ in dialog.bind.call_args_list if args[0] == '<Destroy>')
        destroy(SimpleNamespace(widget=dialog))
        app.handle(token, 'courseware-preview', PreviewPage(b'late', 1))
        callback.assert_not_called()
        self.assertIsNone(app.courseware_dialog)
        renderer = app.courseware_renderer
        app._reset_courseware_preview()
        renderer.close.assert_called_once()


class MonitoringDurationTests(unittest.TestCase):
    def test_format_duration(self):
        for seconds, expected in ((0, '00:00'), (23, '00:23'), (60, '01:00'),
                                  (3599, '59:59'), (3600, '01:00:00'),
                                  (3661, '01:01:01'), (-23, '00:00')):
            with self.subTest(seconds=seconds):
                self.assertEqual(format_duration(seconds), expected)

    def test_stats_bar_duration_updates_freezes_and_resets(self):
        stats = Statistics()
        app = SimpleNamespace(stats=stats, cfg=Config(), window_caption=Mock(),
                              rate_labels=[Mock(), Mock()], count_labels=[Mock() for _ in range(4)],
                              trend_ended=None, _draw_chart=Mock())
        start = datetime(2026, 12, 8, 14)

        def check_display(now, expected):
            App._draw_stats(app, stats.snapshot(now), now)
            app.count_labels[3].configure.assert_called_with(text=expected)

        check_display(100, '00:00')
        stats.begin(100, start)
        check_display(123.9, '00:23')
        stats.stop(start + timedelta(hours=1), now=160)
        check_display(160, '01:00')
        check_display(200, '01:00')
        stats.begin(200, start)
        check_display(200, '00:00')


class ReportExportTests(unittest.TestCase):
    def test_export_uses_current_warning_threshold(self):
        stats = Statistics()
        start = datetime(2026, 12, 8, 14)
        stats.begin(0, start)
        stats.add(0, [UP, UP, UP, DOWN])
        stats.stop(start + timedelta(seconds=20))
        app = SimpleNamespace(stats=stats, cfg=Config(trigger_threshold=0.8),
                              session=1, demo=False, root=None, exported=False, _set_feedback=Mock())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'report.csv'
            with patch('classroom.gui.filedialog.asksaveasfilename', return_value=str(path)) as save_dialog:
                App.export(app)
            save_dialog.assert_called_once()
            with path.open(encoding='utf-8-sig', newline='') as report:
                header, period, summary = csv.reader(report)
            self.assertEqual(header, ['时间段', '抬头率', '状态'])
            self.assertEqual(period[1:], ['75.00%', '低于预警线'])
            self.assertEqual(summary[1:], ['75.00%', '-'])
        self.assertTrue(app.exported)


class CooldownDisplayTests(unittest.TestCase):
    def test_countdown_rounds_up_until_gate_reopens(self):
        gate = RequestGate(60)
        self.assertEqual(gate.cooldown_remaining(0), 0)
        gate.acquire(100, automatic=True)
        gate.release()
        self.assertEqual(gate.cooldown_remaining(112.2), 48)
        self.assertEqual(gate.cooldown_remaining(159.9), 1)
        self.assertFalse(gate.acquire(159.9, automatic=True))
        self.assertEqual(gate.cooldown_remaining(160), 0)
        self.assertTrue(gate.acquire(160, automatic=True))

    def test_session_reset_clears_countdown_but_preserves_busy(self):
        gate = RequestGate()
        gate.acquire(20, automatic=True)
        gate.reset_session()
        self.assertEqual(gate.cooldown_remaining(21), 0)
        self.assertTrue(gate.busy)


class TrendTests(unittest.TestCase):
    def test_missing_values_break_a_series_but_zero_is_a_data_point(self):
        samples = [(42, 0, .5), (43, None, .5), (44, .75, .6)]
        self.assertEqual(trend_segments(samples, 1, 44), [[(-2, 0)], [(0, 75)]])
        self.assertEqual(trend_segments(samples, 2, 44), [[(-2, 50), (-1, 50), (0, 60)]])

    def test_chart_clips_points_outside_rolling_minute(self):
        samples = [(39, 0, .6), (40, .5, .5), (100, 1, .6), (101, .5, .6)]
        self.assertEqual(trend_segments(samples, 1, 100), [[(-60, 50), (0, 100)]])
        self.assertEqual(trend_segments([(100, None, None)], 1, 100), [])


class AnswerTests(unittest.TestCase):
    def test_label_and_markdown_variants_keep_multiline_answer(self):
        for heading in ('参考答案：', '参考答案:', '**参考答案**：', '### **参考答案：**'):
            with self.subTest(heading=heading):
                self.assertEqual(split_answer(f'课堂提问：何谓 PN 结？\n\n{heading} 连接区域\n说明'),
                                 ('课堂提问：何谓 PN 结？', '连接区域\n说明'))

    def test_question_without_answer_heading_remains_intact(self):
        self.assertEqual(split_answer('讨论“参考答案：开放作答”的用法。 '),
                         ('讨论“参考答案：开放作答”的用法。', ''))


class CalibrationTests(unittest.TestCase):
    def test_calculates_threshold_deadzone_and_direction(self):
        threshold, margin, down_larger = calibration_values(.7, .5)
        self.assertAlmostEqual(threshold, .6)
        self.assertAlmostEqual(margin, .04)
        self.assertFalse(down_larger)
        self.assertTrue(calibration_values(.5, .58)[2])

    def test_rejects_missing_close_and_out_of_range_samples(self):
        for pair in ((None, .6), (.5, .57), (.95, 1.05)):
            with self.subTest(pair=pair):
                with self.assertRaises(ValueError):
                    calibration_values(*pair)
