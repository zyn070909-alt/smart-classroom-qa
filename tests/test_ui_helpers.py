import unittest

from classroom.gui import calibration_values, split_answer, trend_segments
from classroom.stats import RequestGate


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
