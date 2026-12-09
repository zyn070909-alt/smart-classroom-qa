"""Tkinter desktop UI for camera monitoring and teacher-reviewed questions."""
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from collections import deque
from dataclasses import dataclass, fields, replace
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

from .config import Config, load_config, load_key, save_config
from .courseware import SUPPORTED_EXTENSIONS, format_courseware_summary, load_courseware
from .courseware_preview import VISUAL_KINDS, CoursewarePreview
from .llm import generate_with_deadline, validate_material
from .stats import DOWN, UNKNOWN, UP, RequestGate, Statistics, export_csv, percent
from .vision import FRESH_SECONDS, CameraWorker

BG, WHITE, BORDER, SHADOW = '#F5F5F7', '#FFFFFF', '#E5E5EA', '#DFDFE6'
BENTO, BENTO_BORDER, TEXT_SURFACE = '#F8F8FA', '#ECECF0', '#F9F9FB'
INK, MUTED, FADED = '#1D1D1F', '#6E6E73', '#8E8E93'
BLUE, TEAL, AMBER, RED = '#007AFF', '#34C759', '#FF9500', '#FF3B30'
VIDEO, VIDEO_NOTE = '#1C1C1E', '#AEAEB2'
TINT, HAIRLINE = '#E8F3FF', '#EFEFF4'
WARM, WARM_INK, WARM_BORDER = '#FFF6E5', '#9A5B00', '#F7E6C7'
ERROR, ERROR_INK, ERROR_BORDER = '#FFF0EF', '#C92A2A', '#FADBD8'
FACE_COLORS = {UP: TEAL, DOWN: RED, UNKNOWN: AMBER}
TREND_SECONDS = 60
COURSEWARE_BAR_HEIGHT = 26
ANSWER_HEADER = re.compile(r'^\s*(?:#{1,6}\s*)?\*{0,2}参考答案\*{0,2}\s*[：:]\s*\*{0,2}\s*', re.MULTILINE)


def format_duration(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    duration = f'{minutes:02d}:{seconds:02d}'
    return f'{hours:02d}:{duration}' if hours else duration


def draw_rounded_rect(canvas, x1, y1, x2, y2, r, **kwargs):
    """Draw a rounded rectangle with cubic corners on a Tk Canvas."""
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    k = r * .55228475
    return canvas.create_polygon(
        x1 + r, y1, x1 + r, y1, x2 - r, y1, x2 - r, y1,
        x2 - r + k, y1, x2, y1 + r - k, x2, y1 + r,
        x2, y1 + r, x2, y2 - r, x2, y2 - r,
        x2, y2 - r + k, x2 - r + k, y2, x2 - r, y2,
        x2 - r, y2, x1 + r, y2, x1 + r, y2,
        x1 + r - k, y2, x1, y2 - r + k, x1, y2 - r,
        x1, y2 - r, x1, y1 + r, x1, y1 + r,
        x1, y1 + r - k, x1 + r - k, y1, x1 + r, y1,
        smooth='raw', splinesteps=12, **kwargs)


class RoundedCard(tk.Canvas):
    def __init__(self, parent, *, radius=14, surface=WHITE, border=BORDER, shadow=True, **kwargs):
        super().__init__(parent, bg=parent.cget('bg'), bd=0, highlightthickness=0, **kwargs)
        self.radius, self.surface, self.border, self.shadow = radius, surface, border, shadow
        self.inner = tk.Frame(self, bg=surface, bd=0, highlightthickness=0)
        self.window = self.create_window(0, 0, window=self.inner, anchor='nw')
        self.bind('<Configure>', self._layout)

    def _layout(self, event):
        width, height = event.width, event.height
        self.delete('surface')
        if self.shadow:
            draw_rounded_rect(self, 1, 2, width - 1, height - 1, self.radius,
                              fill=SHADOW, outline='', tags='surface')
        draw_rounded_rect(self, 1, 1, width - 1, height - 1 - self.shadow, self.radius,
                          fill=self.surface, outline=self.border, tags='surface')
        self.tag_lower('surface', self.window)
        inset = (self.radius + 1) // 2
        self.coords(self.window, inset, inset)
        self.itemconfigure(self.window, width=max(1, width - 2 * inset),
                           height=max(1, height - 2 * inset - self.shadow))


BUTTON_COLORS = {
    'primary': (BLUE, WHITE, BLUE, '#0066D6', '#0058BA'),
    'danger': (RED, WHITE, RED, '#E33228', '#C72C23'),
    'secondary': (WHITE, INK, BORDER, '#F5F5F7', '#EBEBF0'),
    'ghost': (None, INK, None, '#EBEBF0', '#E2E2E9'),
    'soft_blue': ('#E8F3FF', BLUE, None, '#D9EBFF', '#CCE4FF'),
}


class PillButton(tk.Canvas):
    def __init__(self, parent, text, command, *, label_font, appearance='secondary',
                 radius=8, height=32, min_width=0, padding=10):
        super().__init__(parent, bg=parent.cget('bg'), bd=0, highlightthickness=0,
                         height=height, takefocus=1, cursor='hand2')
        self.label_font = font.Font(root=self, font=label_font)
        self.text, self.command, self.appearance = text, command, appearance
        self.radius, self.min_width, self.padding = radius, min_width, padding
        self.enabled, self.hovered, self.pressed = True, False, False
        self._size_to_text()
        self.bind('<Configure>', self._paint)
        self.bind('<Enter>', lambda _event: self._hover(True))
        self.bind('<Leave>', lambda _event: self._hover(False))
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<ButtonRelease-1>', self._release)
        self.bind('<FocusIn>', self._paint)
        self.bind('<FocusOut>', self._paint)
        self.bind('<space>', self._activate)
        self.bind('<Return>', self._activate)

    def _size_to_text(self):
        self.configure(width=max(self.min_width, self.label_font.measure(self.text) + 2 * self.padding))

    def set_action(self, text, command, appearance):
        if self.text != text:
            self.text = text
            self._size_to_text()
        self.command, self.appearance = command, appearance
        self._paint()

    def set_enabled(self, enabled):
        self.enabled = enabled
        if not enabled:
            self.pressed = False
        self.configure(takefocus=int(enabled), cursor='hand2' if enabled else '')
        self._paint()

    def _hover(self, hovered):
        self.hovered = hovered
        self._paint()

    def _press(self, _event):
        if self.enabled:
            self.focus_set()
            self.hovered = self.pressed = True
            self._paint()

    def _release(self, event):
        inside = 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        activate = self.pressed and inside
        self.pressed, self.hovered = False, inside
        self._paint()
        if activate:
            self._activate()

    def _activate(self, _event=None):
        if self.enabled:
            self.command()
        return 'break'

    def _paint(self, _event=None):
        self.delete('all')
        fill, fg, border, hover, press = BUTTON_COLORS[self.appearance]
        if not self.enabled:
            fill, fg, border = ('#EFEFF4' if fill else None), FADED, None
        elif self.hovered:
            fill = press if self.pressed else hover
        focused = self.enabled and self.focus_get() is self
        if focused:
            border = '#78B7FF' if self.appearance in ('primary', 'danger') else BLUE
        width, height = self.winfo_width(), self.winfo_height()
        if width > 2 and height > 2:
            draw_rounded_rect(self, 1, 1, width - 1, height - 1, self.radius,
                              fill=fill or '', outline=border or '', width=2 if focused else 1)
            self.create_text(width / 2, height / 2, text=self.text, fill=fg, font=self.label_font)


class ToggleSwitch(tk.Canvas):
    def __init__(self, parent, variable):
        super().__init__(parent, width=40, height=22, bg=parent.cget('bg'), bd=0,
                         highlightthickness=0, cursor='hand2', takefocus=1)
        self.variable = variable
        self.trace = variable.trace_add('write', self._paint)
        self.bind('<Destroy>', lambda _event: variable.trace_remove('write', self.trace))
        self.bind('<FocusIn>', self._paint)
        self.bind('<FocusOut>', self._paint)
        self.bind('<Button-1>', self._toggle)
        self.bind('<space>', self._toggle)
        self.bind('<Return>', self._toggle)
        self._paint()

    def _toggle(self, _event):
        self.focus_set()
        self.variable.set(not self.variable.get())
        return 'break'

    def _paint(self, *_args):
        self.delete('all')
        on = self.variable.get()
        focused = self.focus_get() is self
        draw_rounded_rect(self, 0, 0, 40, 22, 11, fill=TEAL if on else '#D1D1D6',
                          outline=BLUE if focused else '', width=2 if focused else 1)
        left = 20 if on else 2
        self.create_oval(left, 2, left + 18, 20, fill=WHITE, outline='')


class RoundedTextBox(RoundedCard):
    def __init__(self, parent, *, text_font, lines=2, **kwargs):
        super().__init__(parent, radius=10, surface=TEXT_SURFACE, shadow=False, width=1)
        self.inner.columnconfigure(0, weight=1)
        self.inner.rowconfigure(0, weight=1)
        self.text = tk.Text(self.inner, width=1, height=lines, wrap='word', bg=TEXT_SURFACE,
                            fg=INK, font=text_font, insertbackground=INK, relief='flat', bd=0,
                            highlightthickness=0, padx=10, pady=8, spacing2=5, **kwargs)
        self.text.grid(row=0, column=0, sticky='nsew')
        self.configure(height=self.text.winfo_reqheight() + 10)
        self.text.bind('<FocusIn>', lambda _event: self._focus(True))
        self.text.bind('<FocusOut>', lambda _event: self._focus(False))

    def _focus(self, focused):
        self.itemconfigure('surface', outline=BLUE if focused else BORDER, width=1.5 if focused else 1)
        self.border = BLUE if focused else BORDER

    def _layout(self, event):
        super()._layout(event)
        self._focus(self.text.focus_get() is self.text)


class StatusBadge(tk.Canvas):
    def __init__(self, parent, *, label_font, text='', bg=WHITE, fg=MUTED, border=BORDER,
                 height=26, fill_width=False):
        super().__init__(parent, bg=parent.cget('bg'), bd=0, highlightthickness=0, height=height)
        self.label_font = font.Font(root=self, font=label_font)
        self.fill_width, self.min_height = fill_width, height
        self.bind('<Configure>', self._paint)
        self.set_message(text, bg, fg, border)

    def set_message(self, text, bg, fg, border):
        self.text, self.surface, self.fg, self.border = text, bg, fg, border
        if not self.fill_width:
            self.configure(width=self.label_font.measure(text) + 24)
        self._paint()

    def _paint(self, _event=None):
        self.delete('all')
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 2 or height <= 2:
            return
        draw_rounded_rect(self, 1, 1, width - 1, height - 1, 12,
                          fill=self.surface, outline=self.border)
        if self.fill_width:
            label = self.create_text(13, height / 2, text=self.text, anchor='w', width=max(1, width - 26),
                                     fill=self.fg, font=self.label_font)
            box = self.bbox(label)
            if box:
                required = max(self.min_height, box[3] - box[1] + 12)
                if required != self.winfo_reqheight():
                    self.configure(height=required)
        else:
            self.create_text(width / 2, height / 2, text=self.text, fill=self.fg, font=self.label_font)


def trend_segments(points, series, now):
    """Return contiguous (seconds relative to now, percentage) segments."""
    segments, current = [], []
    for point in points:
        stamp, value = point[0], point[series]
        if not now - TREND_SECONDS <= stamp <= now or value is None:
            if current:
                segments.append(current)
                current = []
        else:
            current.append((stamp - now, value * 100))
    if current:
        segments.append(current)
    return segments


def split_answer(text):
    match = ANSWER_HEADER.search(text)
    if match is None:
        return text.strip(), ''
    return text[:match.start()].strip(), text[match.end():].strip()


def calibration_values(forward, lowered):
    if forward is None or lowered is None:
        raise ValueError('请先采集正视与低头两个样本。')
    difference = abs(lowered - forward)
    threshold = (forward + lowered) / 2
    if difference + 1e-12 < .08:
        raise ValueError('两个样本的差值至少为 0.08，请重新采样。')
    if not .05 <= threshold <= .95:
        raise ValueError('计算阈值超出 0.05 至 0.95，请重新采样。')
    return threshold, min(.04, difference / 5), lowered > forward


@dataclass(frozen=True)
class Question:
    text: str
    automatic: bool
    created: datetime


class CoursewarePageCanvas(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, bg=SHADOW, highlightthickness=0)
        self._item = self.create_image(0, 0)
        self._page = self._photo = self._image_tk = None
        self.bind('<Configure>', self._fit_page)

    def set_page(self, png):
        try:
            from PIL import Image, ImageTk
        except ImportError:
            self._page = tk.PhotoImage(master=self, data=png, format='png')
        else:
            with Image.open(BytesIO(png)) as image:
                self._page = image.copy()
            self._image_tk = ImageTk
            self._resample = Image.Resampling.LANCZOS
        self._fit_page()

    def _fit_page(self, event=None):
        width, height = (event.width, event.height) if event else (self.winfo_width(), self.winfo_height())
        if self._page is None or min(width, height) < 2:
            return
        if self._image_tk is not None:
            image = self._page.copy()
            image.thumbnail((width, height), self._resample)
            self._photo = self._image_tk.PhotoImage(image, master=self)
        else:
            step = max(1, math.ceil(max(self._page.width() / width, self._page.height() / height)))
            self._photo = self._page if step == 1 else self._page.subsample(step, step)
        self.coords(self._item, width / 2, height / 2)
        self.itemconfigure(self._item, image=self._photo)


SETTINGS = {
    'camera_index': '摄像头编号',
    'window_seconds': '统计窗口（秒）',
    'trigger_threshold': '自动提问阈值（0–1）',
    'cooldown_seconds': '自动提问冷却（秒）',
    'pose_threshold': '姿态阈值',
    'pose_margin': '姿态临界区半宽',
    'down_is_larger': '低头比值较大',
    'min_confidence': '最低人脸置信度',
    'min_face_size': '最小人脸尺寸（像素）',
    'max_faces': '单轮人脸上限',
    'api_url': 'HTTPS 接口地址',
    'model': '模型名称',
}


class App:
    def __init__(self, demo=False):
        self.demo = demo
        self.cfg, warnings = load_config()
        self.key = load_key()
        self.worker = None
        self.session = 0
        self.ready = self.closed = self.exported = self.failed = self.stopping = False
        self.faces, self.detect_stamp, self.capped = [], 0.0, False
        self.events = queue.Queue()
        self.stats = Statistics(self.cfg.window_seconds)
        self.gate = RequestGate(self.cfg.cooldown_seconds)
        self.last_draw = 0.0
        self.trend, self.markers = deque(), deque()
        self.trend_ended = None
        self.history = []
        self.courseware = None
        self.courseware_renderer = None
        self.courseware_dialog = None
        self.courseware_preview_result = None
        self.courseware_sequence = 0
        self.parsing_courseware = False
        self.pending_question = None
        self.question_index = -1
        self.answer_visible = False
        self.calibration = None
        self.photo = None

        self.root = tk.Tk()
        self.root.title('智能课堂督导问答系统')
        width = min(1366, max(1080, self.root.winfo_screenwidth() - 60))
        height = min(768, max(640, self.root.winfo_screenheight() - 100))
        self.root.geometry(f'{width}x{height}')
        self.root.minsize(1080, 640)
        self.root.configure(bg=BG)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.auto = tk.BooleanVar(self.root, True)
        self.status = tk.StringVar(self.root, '待机')
        self.feedback = tk.StringVar(self.root, '  '.join(warnings) or '就绪')
        self._style()
        self._build()
        self._update_buttons()
        self._update_question()
        self.root.after(100, self.tick)

    def _style(self):
        system = self.root.tk.call('tk', 'windowingsystem')
        self.font_offset = 2 if system == 'win32' else 0
        self.kpi_size = 24 if system == 'win32' else 26
        mac_fonts = ('SF Pro Text', 'PingFang SC')
        windows_fonts = ('Microsoft YaHei UI', 'Microsoft YaHei')
        choices = (windows_fonts + mac_fonts if system == 'win32' else mac_fonts + windows_fonts)
        if system not in ('win32', 'aqua'):
            choices = ('Noto Sans CJK SC',) + choices
        else:
            choices += ('Noto Sans CJK SC',)
        available = set(font.families(self.root))
        self.family = next((name for name in choices if name in available),
                           font.nametofont('TkDefaultFont', root=self.root).actual('family'))
        self.tick_font = font.Font(root=self.root, font=self._font(10))
        self.badge_font = font.Font(root=self.root, font=self._font(12, bold=True))
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('TEntry', foreground=INK, fieldbackground=WHITE, bordercolor=BORDER,
                        lightcolor=WHITE, darkcolor=WHITE, padding=(6, 3))
        style.map('TEntry', bordercolor=[('focus', BLUE)])
        style.layout('Question.Vertical.TScrollbar', [
            ('Vertical.Scrollbar.trough', {'sticky': 'ns', 'children': [
                ('Vertical.Scrollbar.thumb', {'sticky': 'nswe'}),
            ]}),
        ])
        style.configure('Question.Vertical.TScrollbar', background='#D1D1D6', troughcolor=TEXT_SURFACE,
                        bordercolor=TEXT_SURFACE, lightcolor='#D1D1D6', darkcolor='#D1D1D6',
                        borderwidth=0, arrowsize=6, gripcount=0)

    def _font(self, size, bold=False):
        return self.family, size - self.font_offset, 'bold' if bold else 'normal'

    def _label(self, parent, text='', size=13, color=INK, bg=WHITE, bold=False, **kwargs):
        return tk.Label(parent, text=text, fg=color, bg=bg, font=self._font(size, bold), **kwargs)

    def _button(self, parent, text, command, appearance='secondary', **kwargs):
        bold = appearance in ('primary', 'danger')
        return PillButton(parent, text, command, appearance=appearance, label_font=self._font(13, bold), **kwargs)

    def _build(self):
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill='x', padx=18, pady=(8, 7))
        mode = '● 模拟模式' if self.demo else '● 本地摄像头'
        bg, fg, border = (WARM, WARM_INK, WARM_BORDER) if self.demo else (TINT, BLUE, '#D7E9FF')
        StatusBadge(header, label_font=self._font(12, True), text=mode, bg=bg, fg=fg, border=border).pack(side='left')
        self.calibration_button = self._button(header, '◎  识别校准', self.calibrate, 'ghost')
        self.settings_button = self._button(header, '⚙  设置', self.settings, 'ghost')
        self.export_button = self._button(header, '↗  导出报表', self.export, 'ghost')
        help_button = self._button(header, '?  说明', self._help, 'ghost')
        for button in (help_button, self.export_button, self.settings_button, self.calibration_button):
            button.pack(side='right', padx=(3, 0))
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill='x')
        self.footer = StatusBadge(self.root, label_font=self._font(12), height=34, fill_width=True,
                                  text=self.feedback.get(), border=HAIRLINE)
        self.footer.pack(side='bottom', fill='x', padx=18, pady=(7, 8))
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill='both', expand=True, padx=18, pady=(9, 0))
        body.columnconfigure(0, weight=52, uniform='panel')
        body.columnconfigure(1, weight=48, uniform='panel')
        body.rowconfigure(0, weight=1)
        video = RoundedCard(body, width=1, height=1)
        video.grid(row=0, column=0, sticky='nsew', padx=(0, 6))
        right = tk.Frame(body, bg=BG)
        right.grid(row=0, column=1, sticky='nsew', padx=(6, 0))
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        right.rowconfigure(1, weight=2)
        self._build_video(video.inner)
        self._build_stats(right)
        self._build_questions(right)

    def _build_video(self, card):
        self.canvas = tk.Canvas(card, bg=VIDEO, width=1, height=1, highlightthickness=0)
        controls = tk.Frame(card, bg=WHITE)
        controls.pack(side='bottom', pady=(9, 4))
        self.monitor_button = self._button(controls, '▶  启动监测', self.start, 'primary',
                                           radius=18, height=38, min_width=132)
        self.monitor_button.pack()
        if self.demo:
            self.demo_bar = tk.Frame(card, bg=WHITE)
            self.demo_buttons = []
            for state in (UP, DOWN):
                button = self._button(self.demo_bar, f'模拟全部{state}', lambda value=state: self._demo_state(value),
                                      'soft_blue', radius=15, height=29)
                button.pack(side='left', padx=3)
                self.demo_buttons.append(button)
        self.canvas.pack(fill='both', expand=True, padx=4, pady=(4, 0))
        self.canvas.bind('<Configure>', lambda _event: self.draw())

    def _build_stats(self, panel):
        wrapper = RoundedCard(panel, width=1, height=1)
        wrapper.grid(row=0, column=0, sticky='nsew', pady=(0, 5))
        card = wrapper.inner
        kpis = tk.Frame(card, bg=WHITE)
        kpis.pack(fill='x', padx=6, pady=(5, 6))
        kpis.columnconfigure((0, 1), weight=1, uniform='kpi')
        self.rate_labels = []
        for column, title in enumerate(('当前抬头率', f'{self.cfg.window_seconds} 秒窗口抬头率')):
            tile = RoundedCard(kpis, radius=12, surface=BENTO, border=BENTO_BORDER, shadow=False,
                               width=1, height=76)
            tile.grid(row=0, column=column, sticky='ew', padx=(0, 4) if column == 0 else (4, 0))
            caption = self._label(tile.inner, title, 12, color=MUTED, bg=BENTO, anchor='w')
            caption.pack(fill='x', padx=7)
            if column:
                self.window_caption = caption
            value = self._label(tile.inner, '数据不足', self.kpi_size, FADED, bg=BENTO,
                                bold=True, width=8, anchor='w')
            value.pack(fill='x', padx=7)
            self.rate_labels.append(value)
        counts = tk.Frame(card, bg=WHITE)
        counts.pack(fill='x', padx=6, pady=(0, 4))
        self.count_labels = []
        for title, color, initial in ((UP, '#248A3D', '0'), (DOWN, ERROR_INK, '0'),
                                      (UNKNOWN, WARM_INK, '0'), ('已监测时长', INK, '00:00')):
            group = tk.Frame(counts, bg=WHITE)
            group.pack(side='left', expand=True)
            self._label(group, title, 12, color=MUTED).pack(side='left')
            total = self._label(group, initial, 12, color=color, bold=True)
            total.pack(side='left', padx=(3, 0))
            self.count_labels.append(total)
        legends = tk.Frame(card, bg=WHITE)
        legends.pack(fill='x', padx=6)
        self._label(legends, '近 60 秒', 12, bold=True).pack(side='left')
        for label, color in (('━ 当前', BLUE), ('━ 窗口', '#248A3D'), ('● 自动提问', WARM_INK)):
            self._label(legends, label, size=11, color=color).pack(side='left', padx=(9, 0))
        self.chart = tk.Canvas(card, bg=WHITE, highlightthickness=0, width=1, height=1)
        self.chart.pack(fill='both', expand=True, padx=6, pady=(2, 2))

    def _build_questions(self, panel):
        self.question_panel = panel
        wrapper = RoundedCard(panel, width=1, height=1)
        wrapper.grid(row=1, column=0, sticky='nsew', pady=(5, 0))
        card = wrapper.inner
        title = tk.Frame(card, bg=WHITE)
        title.pack(fill='x', padx=6, pady=(4, 4))
        self._label(title, '课堂问答', 15, bold=True).pack(side='left')
        self.upload_button = self._button(title, '上传课件', self._upload_courseware, 'soft_blue', height=24)
        self.upload_button.pack(side='right')
        self.counter = self._label(title, '知识点 0/500', 12, color=MUTED)
        self.counter.pack(side='right', padx=(0, 8))
        knowledge = RoundedTextBox(card, text_font=self._font(13), undo=True)
        self.knowledge = knowledge.text
        knowledge.pack(fill='x', padx=6)
        self.knowledge.bind('<<Modified>>', self._count_knowledge)

        self.courseware_bar = tk.Frame(card, bg=BENTO, height=COURSEWARE_BAR_HEIGHT,
                                      highlightbackground=BENTO_BORDER, highlightthickness=1)
        self.courseware_bar.pack_propagate(False)
        for label, action in (('移除', self._remove_courseware), ('预览', self._preview_courseware)):
            self._button(self.courseware_bar, label, action, 'ghost', height=22, padding=7).pack(side='right')
        self.courseware_label = self._label(self.courseware_bar, size=11, bg=BENTO, anchor='w')
        self.courseware_label.pack(side='left', fill='x', expand=True, padx=(7, 0))

        self.question_actions = actions = tk.Frame(card, bg=WHITE)
        actions.pack(fill='x', padx=6, pady=6)
        self.generate_button = self._button(actions, '生成问题', self.generate, 'primary', min_width=88)
        self.generate_button.pack(side='left')
        auto_label = self._label(actions, '自动提问', 12)
        auto_label.pack(side='left', padx=(11, 5))
        toggle = ToggleSwitch(actions, self.auto)
        toggle.pack(side='left')
        auto_label.bind('<Button-1>', toggle._toggle)
        self.cooldown = StatusBadge(actions, label_font=self._font(12), bg=WARM, fg=WARM_INK, border=WARM_BORDER)

        area = tk.Frame(card, bg=WHITE)
        area.pack(fill='both', expand=True, padx=6, pady=(0, 4))
        area.rowconfigure(0, weight=1)
        area.columnconfigure(0, weight=1)
        self.empty_question = RoundedCard(area, radius=10, surface=TEXT_SURFACE, shadow=False,
                                          width=1, height=1)
        empty_content = tk.Frame(self.empty_question.inner, bg=TEXT_SURFACE)
        empty_content.place(relx=.5, rely=.5, anchor='center', relwidth=.96)
        glyph = tk.Canvas(empty_content, bg=TEXT_SURFACE, highlightthickness=0, width=24, height=20)
        glyph.create_oval(3, 4, 14, 15, outline=FADED, width=1.5)
        glyph.create_line(9, 10, 21, 10, 21, 14, fill=FADED, width=1.5)
        glyph.create_line(17, 10, 17, 13, fill=FADED, width=1.5)
        self.empty_glyph = glyph
        self.empty_prompt = self._label(empty_content, bg=TEXT_SURFACE, size=12, color=MUTED,
                                         justify='center')
        self.open_settings = self._button(empty_content, '前往设置', self.settings, 'soft_blue', height=25)
        self.empty_prompt.pack()

        self.question_history = tk.Frame(area, bg=WHITE)
        information = tk.Frame(self.question_history, bg=WHITE)
        information.pack(fill='x')
        self.question_meta = self._label(information, size=11, color=MUTED)
        self.question_meta.pack(side='left')
        self._label(information, '使用前请教师审核', 11, color=WARM_INK).pack(side='right')
        output = RoundedTextBox(self.question_history, text_font=self._font(13), lines=1, state='disabled')
        self.question_text = output.text
        scroll = ttk.Scrollbar(output.inner, orient='vertical', command=self.question_text.yview,
                               style='Question.Vertical.TScrollbar')
        def update_scroll(first, last):
            scroll.set(first, last)
            if float(first) > 0 or float(last) < 1:
                scroll.place(relx=1, rely=0, relheight=1, width=6, anchor='ne')
            else:
                scroll.place_forget()

        self.question_text.configure(yscrollcommand=update_scroll)
        history = tk.Frame(self.question_history, bg=WHITE)
        history.pack(side='bottom', fill='x', pady=(5, 0))
        self.prev_button = self._button(history, '上一题', lambda: self._move_question(-1), height=28)
        self.next_button = self._button(history, '下一题', lambda: self._move_question(1), height=28)
        self.question_position = self._label(history, '0 / 0', 12, color=MUTED, padx=5)
        self.prev_button.pack(side='left')
        self.question_position.pack(side='left')
        self.next_button.pack(side='left')
        self.copy_button = self._button(history, '一键复制', self._copy_question, height=28)
        self.answer_button = self._button(history, '显示参考答案', self._toggle_answer, height=28)
        self.copy_button.pack(side='right')
        self.answer_button.pack(side='right', padx=4)
        output.pack(fill='both', expand=True, pady=(3, 0))
        self._update_courseware()

    def _update_courseware(self):
        courseware = self.courseware
        space = COURSEWARE_BAR_HEIGHT + 3 if courseware else 0
        self.question_panel.rowconfigure(0, minsize=222 - space)
        self.question_panel.rowconfigure(1, minsize=265 + space)
        if courseware:
            self.courseware_label.configure(text=format_courseware_summary(courseware, max_name_chars=14),
                                            fg=WARM_INK if courseware.truncated else MUTED)
            self.courseware_bar.pack(fill='x', before=self.question_actions, padx=6, pady=(3, 0))
        else:
            self.courseware_bar.pack_forget()

    def _upload_courseware(self):
        if self.parsing_courseware:
            return
        patterns = tuple(f'*{ext}' for ext in SUPPORTED_EXTENSIONS)
        path = filedialog.askopenfilename(parent=self.root, title='选择课件文件',
                                         filetypes=[('支持的课件', patterns), ('所有文件', '*')])
        if not path:
            return
        self.courseware_sequence += 1
        sequence = self.courseware_sequence
        self.parsing_courseware = True
        self._set_feedback('正在解析课件…')
        self._update_buttons()

        def parse():
            try:
                result = load_courseware(path, allow_image_only=True), ''
            except ValueError as exc:
                result = None, str(exc)
            except Exception:
                result = None, '无法解析课件，请更换文件后重试。'
            self.events.put((sequence, 'courseware', result))

        try:
            threading.Thread(target=parse, name='courseware-parser', daemon=True).start()
        except RuntimeError:
            self.handle(sequence, 'courseware', (None, '无法启动课件解析，请稍后重试。'))

    def _remove_courseware(self):
        self.courseware_sequence += 1
        self.parsing_courseware = False
        self._reset_courseware_preview()
        self.courseware = None
        self._update_courseware()
        self._update_question()
        self._update_buttons()
        self._set_feedback('已移除课件。')

    def _open_courseware_file(self, path):
        try:
            if sys.platform == 'darwin':
                subprocess.Popen(['open', str(path)])
            elif os.name == 'nt':
                os.startfile(str(path))
            else:
                subprocess.Popen(['xdg-open', str(path)])
        except Exception as exc:
            self._set_feedback(f'无法打开原文件：{exc}', 'warning')

    def _split_courseware_pages(self, text):
        parts = re.split(r'(?=【第 \d+ 页】\n)', text)
        pages = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            first_line, _, rest = part.partition('\n')
            if first_line.startswith('【第 ') and first_line.endswith(' 页】'):
                pages.append((first_line, rest.strip()))
            else:
                pages.append(('全文内容', part))
        return pages

    def _preview_courseware(self):
        courseware = self.courseware
        if courseware is None:
            return
        if self.courseware_dialog is not None:
            self.courseware_dialog.lift()
            return
        dialog = self._dialog('课件预览')
        self.courseware_dialog = dialog
        dialog.resizable(True, True)
        dialog.geometry('740x540')
        dialog.minsize(520, 380)

        def on_destroy(event):
            if event.widget is dialog:
                self.courseware_dialog = self.courseware_preview_result = None

        dialog.bind('<Destroy>', on_destroy)
        dialog.bind('<Escape>', lambda _event: dialog.destroy())

        header = tk.Frame(dialog, bg=BG)
        header.pack(fill='x', padx=16, pady=(14, 4))
        self._label(header, format_courseware_summary(courseware), 14, bold=True,
                    bg=BG, anchor='w', justify='left', wraplength=470).pack(fill='x')
        sub = (f'共 {courseware.total_chars} 字 · 已节选前 {len(courseware.text)} 字发送给模型'
               if courseware.truncated else f'已完整解析 · 共 {len(courseware.text)} 字将用于智能出题')
        if not courseware.text:
            sub = '未提取到文字，可填写本节知识点后出题。'
        detail = self._label(header, sub, 11, color=MUTED, bg=BG, anchor='w')
        detail.pack(fill='x', pady=(2, 0))

        def copy_text():
            self.root.clipboard_clear()
            self.root.clipboard_append(courseware.text)
            detail.configure(text='已复制提取文本。')

        bottom = tk.Frame(dialog, bg=BG)
        bottom.pack(side='bottom', fill='x', padx=16, pady=12)
        self._button(bottom, '关闭', dialog.destroy, height=28).pack(side='right')
        copy = self._button(bottom, '复制提取文本', copy_text, height=28)
        copy.pack(side='left', padx=(0, 8))
        copy.set_enabled(bool(courseware.text))
        self._button(bottom, '用系统应用打开', lambda: self._open_courseware_file(courseware.path),
                     'soft_blue', height=28).pack(side='left')

        visual = courseware.kind in VISUAL_KINDS
        if visual:
            tabs = tk.Frame(dialog, bg=BG)
            tabs.pack(fill='x', padx=16, pady=(2, 0))
        body = tk.Frame(dialog, bg=BG)
        body.pack(fill='both', expand=True, padx=16, pady=(6, 0))
        text_view = self._courseware_text_view(body, courseware.text)
        if not visual:
            text_view.pack(fill='both', expand=True)
            return

        if self.courseware_renderer is None:
            self.courseware_renderer = CoursewarePreview(courseware.path)
        status = self._label(tabs, size=11, color=MUTED, bg=BG, anchor='w',
                             justify='left', wraplength=460)
        original_view = tk.Frame(body, bg=BG)
        nav = tk.Frame(original_view, bg=BG)
        nav.pack(side='bottom', pady=(5, 0))
        canvas = CoursewarePageCanvas(original_view)
        canvas.pack(fill='both', expand=True)
        page, count, pending, showing_original = 1, 0, False, False

        def show_view(original):
            nonlocal showing_original
            showing_original = original
            hidden, shown = (text_view, original_view) if original else (original_view, text_view)
            hidden.pack_forget()
            shown.pack(fill='both', expand=True)
            dialog.focus_set()
            original_button.set_enabled(not original)
            text_button.set_enabled(original)

        def show_status(text):
            status.configure(text=text)
            if text:
                status.pack(side='bottom', fill='x', pady=(4, 0))
            else:
                status.pack_forget()

        def update_navigation():
            position.configure(text=f'第 {page} / {count} 页' if count else '正在获取页数…')
            previous.set_enabled(not pending and page > 1)
            following.set_enabled(not pending and page < count)

        def receive_preview(requested_page, result):
            nonlocal pending, page, count
            pending = False
            if result is not None:
                try:
                    canvas.set_page(result.png)
                except (OSError, ValueError, tk.TclError):
                    result = None
            if result is None:
                show_view(False)
                original_button.set_enabled(False)
                show_status('原版画面暂无法显示，已切换为提取文本。可点击「用系统应用打开」查看原文件。')
            else:
                page, count = requested_page, result.count
                show_status('')
            update_navigation()

        def request_page(requested_page):
            nonlocal pending
            pending = True
            update_navigation()
            show_status('正在渲染原版课件预览…')
            self._request_courseware_page(requested_page, receive_preview)

        def turn(delta):
            if showing_original and not pending and 1 <= page + delta <= count:
                request_page(page + delta)
            if showing_original:
                return 'break'

        original_button = self._button(tabs, '原版画面', lambda: show_view(True), 'soft_blue', height=28)
        original_button.pack(side='left', padx=(0, 6))
        text_button = self._button(tabs, '提取文本', lambda: show_view(False), height=28)
        text_button.pack(side='left')
        previous = self._button(nav, '上一页', lambda: turn(-1), height=26)
        previous.pack(side='left')
        position = self._label(nav, size=11, color=MUTED, bg=BG)
        position.pack(side='left', padx=12)
        following = self._button(nav, '下一页', lambda: turn(1), height=26)
        following.pack(side='left')
        for key, delta in (('Left', -1), ('Prior', -1), ('Right', 1), ('Next', 1)):
            dialog.bind(f'<{key}>', lambda _event, step=delta: turn(step))
        show_view(True)
        request_page(1)

    def _request_courseware_page(self, page, callback):
        token = object()
        self.courseware_preview_result = token, page, callback
        renderer, events = self.courseware_renderer, self.events

        def render():
            try:
                result = renderer.render_page(page)
            except Exception:
                result = None
            events.put((token, 'courseware-preview', result))

        try:
            # Let the worker remove its temporary files if the app closes mid-conversion.
            threading.Thread(target=render, name='courseware-preview', daemon=False).start()
        except RuntimeError:
            self.handle(token, 'courseware-preview', None)

    def _reset_courseware_preview(self):
        if self.courseware_dialog is not None:
            self.courseware_dialog.destroy()
        if self.courseware_renderer is not None:
            self.courseware_renderer.close()
            self.courseware_renderer = None

    def _courseware_text_view(self, parent, text):
        view = tk.Frame(parent, bg=BG)
        pages = self._split_courseware_pages(text) or [('全文内容', '（未提取到文字）')]
        has_pages = len(pages) > 1 and pages[0][0].startswith('【第 ')
        excerpt = RoundedTextBox(view, text_font=self._font(13))
        excerpt.text.configure(spacing1=3, spacing2=5, spacing3=4, padx=12, pady=10)
        excerpt.text.tag_configure(
            'page_header',
            font=self._font(13, bold=True),
            foreground=BLUE,
            background='#EFF6FF',
            spacing1=12,
            spacing3=6,
            lmargin1=8,
            lmargin2=8,
        )
        excerpt.text.tag_configure(
            'page_body',
            font=self._font(13),
            foreground=INK,
            lmargin1=10,
            lmargin2=10,
        )

        def render_view(selected='全部页面'):
            excerpt.text.configure(state='normal')
            excerpt.text.delete('1.0', 'end')
            items = pages if selected == '全部页面' else [p for p in pages if p[0] == selected]
            for idx, (title_line, body) in enumerate(items):
                if idx > 0:
                    excerpt.text.insert('end', '\n')
                if has_pages:
                    excerpt.text.insert('end', f'  {title_line}  \n', 'page_header')
                excerpt.text.insert('end', (body or '（本页无文本内容）') + '\n', 'page_body')
            excerpt.text.yview_moveto(0.0)
            excerpt.text.configure(state='disabled')

        if has_pages:
            nav = tk.Frame(view, bg=BG)
            nav.pack(fill='x', pady=(2, 4))
            self._label(nav, '页面筛选：', 11, color=MUTED, bg=BG).pack(side='left')
            choices = ['全部页面'] + [p[0] for p in pages]
            selected_var = tk.StringVar(value='全部页面')
            combo = ttk.Combobox(nav, textvariable=selected_var, values=choices, state='readonly', width=14)
            combo.pack(side='left', padx=(2, 8))

            def step(delta):
                cur = choices.index(selected_var.get()) if selected_var.get() in choices else 0
                nxt = max(0, min(len(choices) - 1, cur + delta))
                selected_var.set(choices[nxt])
                render_view(choices[nxt])

            combo.bind('<<ComboboxSelected>>', lambda _e: render_view(selected_var.get()))
            self._button(nav, '上一页', lambda: step(-1), 'ghost', height=24, padding=8).pack(side='left', padx=2)
            self._button(nav, '下一页', lambda: step(1), 'ghost', height=24, padding=8).pack(side='left', padx=2)

        excerpt.pack(fill='both', expand=True)
        scroll = ttk.Scrollbar(excerpt.inner, orient='vertical', command=excerpt.text.yview,
                               style='Question.Vertical.TScrollbar')
        scroll.grid(row=0, column=1, sticky='ns')
        excerpt.text.configure(yscrollcommand=scroll.set)
        render_view('全部页面')
        return view

    def _set_feedback(self, text, tone='normal'):
        if self.parsing_courseware:
            text, tone = '正在解析课件…', 'normal'
        self.feedback.set(text)
        surface, ink, border = {
            'normal': (WHITE, MUTED, HAIRLINE),
            'warning': (WARM, WARM_INK, WARM_BORDER),
            'error': (ERROR, ERROR_INK, ERROR_BORDER),
        }[tone]
        self.footer.set_message(text, surface, ink, border)

    def run(self):
        self.root.mainloop()

    def _set_status(self, state):
        self.status.set(state)

    @staticmethod
    def _enable(button, allowed):
        button.set_enabled(allowed)

    def _update_buttons(self):
        active = self.worker is not None
        if active:
            self.monitor_button.set_action('■  停止监测', self.stop, 'danger')
        else:
            self.monitor_button.set_action('▶  启动监测', self.start, 'primary')
        self._enable(self.monitor_button, not self.stopping)
        self._enable(self.calibration_button, self.ready and not self.demo)
        can_configure = not active and not self.gate.busy
        self._enable(self.settings_button, can_configure)
        self._enable(self.open_settings, can_configure)
        self._enable(self.export_button, self.stats.start is not None)
        self._enable(self.upload_button, not self.parsing_courseware)
        self._enable(self.generate_button, not self.gate.busy and not self.parsing_courseware)
        if self.demo:
            if self.ready and not self.demo_bar.winfo_manager():
                self.demo_bar.pack(side='bottom', before=self.canvas, pady=(7, 0))
            elif not self.ready:
                self.demo_bar.pack_forget()

    def _confirm_unexported(self, action):
        if not self.stats.total_valid or self.exported:
            return True
        return messagebox.askyesno('会话尚未导出', f'当前会话有有效观测，尚未完成最终导出。仍要{action}吗？',
                                   parent=self.root)

    def start(self):
        if self.worker is not None or not self._confirm_unexported('启动新监测'):
            return
        self.session += 1
        self.stats = Statistics(self.cfg.window_seconds)
        self.gate.reset_session()
        self.ready = self.exported = self.failed = self.stopping = False
        self.faces, self.detect_stamp, self.capped = [], 0.0, False
        self.trend.clear()
        self.markers.clear()
        self.trend_ended = None
        self.history.clear()
        self.question_index = -1
        self.answer_visible = False
        self._update_question()
        self._set_status('待机')
        self._set_feedback('正在启动模拟监测…' if self.demo else '正在准备摄像头和识别模型…')
        self.worker = CameraWorker(self.cfg, self.session, self.events, self.demo)
        self.worker.start()
        self._update_buttons()

    def stop(self):
        if self.worker is None or self.stopping:
            return
        self.stopping, self.ready = True, False
        self.worker.stop()
        self.trend_ended = time.monotonic()
        self.stats.stop(now=self.trend_ended)
        self.faces, self.detect_stamp, self.capped = [], 0.0, False
        if self.calibration is not None:
            self.calibration[0].destroy()
            self.calibration = None
        if not self.failed:
            self._set_status('已停止')
            self._set_feedback('监测已停止，可以导出报表。' if self.stats.start else '采集已停止。')
        self._update_buttons()

    def close(self):
        if not self._confirm_unexported('关闭窗口'):
            return
        self.closed = True
        self._reset_courseware_preview()
        if self.worker is not None:
            self.worker.stop()
        self.root.destroy()

    def handle(self, session, kind, value):
        if kind == 'courseware-preview':
            pending = self.courseware_preview_result
            if pending is not None and pending[0] is session:
                self.courseware_preview_result = None
                _, page, deliver = pending
                deliver(page, value)
            return
        if kind == 'courseware':
            if not self.parsing_courseware or session != self.courseware_sequence:
                return
            self.parsing_courseware = False
            courseware, error = value
            if courseware is not None:
                self._reset_courseware_preview()
                self.courseware = courseware
                self._update_courseware()
                self._update_question()
                if courseware.text:
                    self._set_feedback('课件已载入，可以直接生成问题或填写本节重点。')
                else:
                    self._set_feedback('课件已载入，可预览原版画面。请填写本节知识点后出题。')
            else:
                self._set_feedback(error, 'error')
            self._update_buttons()
            if error:
                messagebox.showerror('课件解析失败', error, parent=self.root)
            return
        if kind == 'question':
            if session is not None or self.pending_question is None:
                return
            origin, automatic = self.pending_question
            self.pending_question = None
            ok, text = value
            self.gate.release()
            if origin == self.session:
                if ok:
                    self.history.append(Question(text, automatic, datetime.now()))
                    self.question_index = len(self.history) - 1
                    self.answer_visible = False
                    self._update_question()
                    self._set_feedback('问题已生成，请教师审核。')
                else:
                    self._update_question()
                    self._question_error(text)
            else:
                self._update_question()
            self._update_buttons()
            return
        if session != self.session or self.worker is None:
            return
        if kind == 'ended':
            if not self.stopping:
                self.stop()
            self.worker = None
            self.stopping = False
        elif not self.stopping:
            if kind == 'status':
                self._set_feedback(value)
            elif kind == 'ready' and not self.ready:
                self.ready = True
                self.stats.begin(time.monotonic())
                self._set_status('监测中')
                self._set_feedback('模拟数据 · 3 张模拟人脸' if self.demo else '监测已就绪，画面与姿态在本机处理。')
            elif kind == 'error':
                self.failed = True
                self.stop()
                self._set_status('采集失败')
                self._set_feedback(value, 'error')
        self._update_buttons()

    def tick(self):
        if self.closed:
            return
        for _ in range(30):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self.handle(*event)
        now = time.monotonic()
        if self.worker is not None and self.ready:
            detection = self.worker.take_detection()
            if detection and now - detection[0] <= FRESH_SECONDS:
                self.detect_stamp, self.faces, self.capped = detection
                self.stats.add(max(self.detect_stamp, self.stats.started_at),
                               [face['status'] for face in self.faces])
        if now - self.detect_stamp >= FRESH_SECONDS:
            self.faces, self.capped = [], False
        snap = self.stats.snapshot(now)
        if self.stats.running:
            self._record_trend(now, snap)
            if self.auto.get() and self.stats.should_trigger(now, self.cfg.trigger_threshold):
                self.generate(automatic=True, now=now)
        remaining = self.gate.cooldown_remaining(now)
        if remaining:
            message = f'冷却中 {remaining}s'
            if self.cooldown.text != message:
                self.cooldown.set_message(message, WARM, WARM_INK, WARM_BORDER)
            if not self.cooldown.winfo_manager():
                self.cooldown.pack(side='right')
        elif self.cooldown.winfo_manager():
            self.cooldown.pack_forget()
        if now - self.last_draw >= .12:
            self.last_draw = now
            self.draw()
            self._draw_stats(snap, now)
            if self.calibration is not None:
                self.calibration[1]()
        self.root.after(100, self.tick)

    def _record_trend(self, now, snap):
        current = snap.up / snap.valid if snap.valid else None
        window = snap.window_up / snap.window_valid if snap.window_valid else None
        if (not self.trend or now - self.trend[-1][0] >= 1
                or (current is None) != (self.trend[-1][1] is None)
                or (window is None) != (self.trend[-1][2] is None)):
            self.trend.append((now, current, window))
        for series in (self.trend, self.markers):
            while series and series[0][0] < now - TREND_SECONDS:
                series.popleft()

    def _draw_stats(self, snap, now):
        self.window_caption.configure(text=f'{self.cfg.window_seconds} 秒窗口抬头率')
        self.rate_labels[0].configure(text=percent(snap.up, snap.valid), fg=INK if snap.valid else FADED)
        window_rate = snap.window_up / snap.window_valid if snap.window_valid else None
        tone = FADED
        if window_rate is not None:
            tone = (RED if window_rate < self.cfg.trigger_threshold else AMBER
                    if window_rate == self.cfg.trigger_threshold else TEAL)
        self.rate_labels[1].configure(text=percent(snap.window_up, snap.window_valid), fg=tone)
        for label, total in zip(self.count_labels, (snap.up, snap.down, snap.unknown)):
            label.configure(text=f'{total:,}')
        self.count_labels[3].configure(text=format_duration(self.stats.elapsed_seconds(now)))
        self._draw_chart(now if self.trend_ended is None else self.trend_ended)

    def _draw_chart(self, now):
        canvas = self.chart
        canvas.delete('all')
        width, height = canvas.winfo_width(), canvas.winfo_height()
        small = self.tick_font
        line_height = small.metrics('linespace')
        threshold = f'{self.cfg.trigger_threshold * 100:.1f}'.removesuffix('.0') + '%'
        badge_width = small.measure(threshold) + 13
        left = small.measure('100%') + 8
        top, right, bottom = (line_height + 5) // 2, width - badge_width - 5, height - line_height - 4
        if right <= left or bottom <= top:
            return

        def xy(seconds, rate):
            return (right + seconds * (right - left) / TREND_SECONDS,
                    bottom - rate * (bottom - top) / 100)

        series = []
        for index, color in ((1, BLUE), (2, TEAL)):
            for segment in trend_segments(self.trend, index, now):
                points = [xy(seconds, rate) for seconds, rate in segment]
                curve = [*points[0]]
                # Bézier control points stay between successive readings on both axes.
                # This keeps the spline inside 0–100% and aligned with its area fill.
                for (x1, y1), (x2, y2) in zip(points, points[1:]):
                    step = (x2 - x1) / 3
                    curve.extend((x1 + step, y1, x2 - step, y2, x2, y2))
                if index == 1 and len(points) > 1:
                    x1, y1 = points[0]
                    x2, y2 = points[-1]
                    canvas.create_polygon(*curve, x2, y2, x2, bottom, x2, bottom,
                                          x2, bottom, x1, bottom, x1, bottom,
                                          x1, bottom, x1, y1, x1, y1,
                                          smooth='raw', splinesteps=8, fill='#EAF3FF', outline='')
                series.append((curve, color))

        for rate in (0, 50, 100):
            _, y = xy(0, rate)
            canvas.create_line(left, y, right, y, fill=HAIRLINE)
            canvas.create_text(left - 5, y, text=f'{rate}%', anchor='e', fill=MUTED, font=small)
        for offset in (-60, -30, 0):
            x, _ = xy(offset, 0)
            canvas.create_text(x, bottom + 3, text=f'{offset}s' if offset else '现在',
                               anchor='n', fill=MUTED, font=small)
        _, y = xy(0, self.cfg.trigger_threshold * 100)
        canvas.create_line(left, y, right, y, fill='#FFB8B4')
        for curve, color in series:
            if len(curve) > 2:
                canvas.create_line(*curve, fill=color, width=2, smooth='raw', splinesteps=8, capstyle='round')
            else:
                x, py = curve
                canvas.create_oval(x - 2, py - 2, x + 2, py + 2, fill=color, outline='')
        badge_height = line_height + 2
        draw_rounded_rect(canvas, right + 4, y - badge_height / 2, width - 1, y + badge_height / 2,
                          8, fill=ERROR, outline='')
        canvas.create_text(right + 4 + badge_width / 2, y, text=threshold, fill=ERROR_INK, font=small)
        for stamp, rate in self.markers:
            if now - TREND_SECONDS <= stamp <= now:
                x, y = xy(stamp - now, rate * 100)
                canvas.create_oval(x - 4, y - 4, x + 4, y + 4, fill=AMBER, outline=WHITE, width=1)
        if not series:
            canvas.create_text((left + right) / 2, (top + bottom) / 2, text='等待有效观测',
                               fill=MUTED, font=self._font(12))

    def _draw_face(self, left, top, right, bottom, state):
        canvas = self.canvas
        color = FACE_COLORS[state]
        draw_rounded_rect(canvas, left, top, right, bottom, 10, fill='', outline=color, width=2)
        label_width = self.badge_font.measure(state) + 16
        label_height = self.badge_font.metrics('linespace') + 4
        x = min(left + 4, canvas.winfo_width() - label_width - 4)
        y = min(top + 4, canvas.winfo_height() - label_height - 4)
        draw_rounded_rect(canvas, x, y, x + label_width, y + label_height, 9, fill=color, outline='')
        canvas.create_text(x + label_width / 2, y + label_height / 2,
                           text=state, fill=WHITE, font=self.badge_font)

    def _draw_camera_frame(self, frame, width, height):
        from PIL import Image, ImageTk

        h, w = frame.shape[:2]
        scale = max(width / w, height / h)
        crop_width, crop_height = min(w, width / scale), min(h, height / scale)
        crop_x, crop_y = (w - crop_width) / 2, (h - crop_height) / 2
        box = (crop_x, crop_y, crop_x + crop_width, crop_y + crop_height)
        # Resize directly from the centered source crop to avoid an oversized intermediate image.
        pic = Image.fromarray(frame[:, :, ::-1]).resize((width, height), Image.Resampling.BILINEAR, box=box)
        self.photo = ImageTk.PhotoImage(pic, master=self.root)
        self.canvas.create_image(0, 0, anchor='nw', image=self.photo)
        for face in self.faces:
            try:
                x, y, fw, fh = map(float, face['box'])
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(map(math.isfinite, (x, y, fw, fh))) or fw <= 0 or fh <= 0:
                continue
            left, top = max(1, (x - crop_x) * scale), max(1, (y - crop_y) * scale)
            right = min(width - 1, (x + fw - crop_x) * scale)
            bottom = min(height - 1, (y + fh - crop_y) * scale)
            if right > left and bottom > top:
                self._draw_face(left, top, right, bottom, face['status'])

    def _draw_video_overlay(self, width, height):
        canvas = self.canvas
        radius = min(12, width / 2, height / 2)
        corner = [(radius - radius * math.cos(i * math.pi / 24),
                   radius - radius * math.sin(i * math.pi / 24)) for i in range(13)]
        for x, y, sx, sy in ((0, 0, 1, 1), (width, 0, -1, 1),
                             (0, height, 1, -1), (width, height, -1, -1)):
            points = [x, y]
            for dx, dy in corner:
                points.extend((x + sx * dx, y + sy * dy))
            canvas.create_polygon(*points, fill=WHITE, outline='')

        status = self.status.get()
        if status == '监测中':
            status += f' · 检测到 {len(self.faces)} 张人脸'
            if self.capped:
                status += f' · 超出上限，仅取 {self.cfg.max_faces} 张'
            pulse = (math.sin(time.monotonic() * math.tau / 2.4) + 1) / 2
            dot = f'#{round(33 + 19 * pulse):02x}{round(142 + 57 * pulse):02x}{round(67 + 22 * pulse):02x}'
        else:
            dot = RED if self.failed else FADED
        label_width = min(width - 55, self.badge_font.measure(status) + 4)
        if label_width > 0 and height > 45:
            label = canvas.create_text(35, 17, text=status, anchor='nw', width=label_width,
                                       fill='#F5F5F7', font=self.badge_font)
            _, _, _, text_bottom = canvas.bbox(label)
            pill = draw_rounded_rect(canvas, 12, 11, 45 + label_width, text_bottom + 6, 13,
                                     fill='#242426', outline='#3A3A3E')
            canvas.tag_lower(pill, label)
            canvas.create_oval(22, 22, 29, 29, fill=dot, outline='')

    def draw(self):
        canvas = self.canvas
        canvas.delete('all')
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if min(width, height) <= 1:
            return
        self.photo = None
        frame = self.worker.frame() if self.ready and self.worker is not None and not self.demo else None
        if self.demo and self.ready:
            for n, face in enumerate(self.faces, 1):
                x, y = width * n / 4, height / 2
                radius = min(36, width / 10, height / 7)
                self._draw_face(x - radius, y - radius, x + radius, y + radius, face['status'])
        elif frame is not None:
            try:
                self._draw_camera_frame(frame, width, height)
            except Exception:
                self.photo = None
                canvas.delete('all')
                canvas.create_text(width / 2, height / 2, text='无法显示画面，请检查 Pillow 依赖。',
                                   fill=WHITE, font=self._font(13))
        else:
            title = '模拟画面' if self.demo else '摄像头预览'
            subtitle = ('采集失败，请查看底部提示。' if self.failed else '监测已停止' if self.status.get() == '已停止'
                        else '正在等待画面…' if self.worker is not None else '点击「启动监测」开始')
            canvas.create_text(width / 2, height / 2 - 15, text=title, fill=WHITE, font=self._font(18, True))
            canvas.create_text(width / 2, height / 2 + 19, text=subtitle, fill=VIDEO_NOTE, font=self._font(13))
        self._draw_video_overlay(width, height)

    def _demo_state(self, value):
        if self.demo and self.ready and self.worker is not None:
            self.worker.set_demo_state(value)
            self._set_feedback(f'模拟状态已切换为全部{value}。')

    def _count_knowledge(self, _event=None):
        if self.knowledge.edit_modified():
            count = len(self.knowledge.get('1.0', 'end-1c').strip())
            self.counter.configure(text=f'知识点 {count}/500', fg=RED if count > 500 else MUTED)
            self.knowledge.edit_modified(False)

    def _question_error(self, text):
        self._set_feedback(text, 'error')
        if self.question_index < 0:
            self._update_question(message=text)

    def generate(self, automatic=False, now=None):
        if self.gate.busy or self.parsing_courseware:
            return
        courseware = self.courseware if self.courseware and self.courseware.text else None
        try:
            text = validate_material(self.knowledge.get('1.0', 'end-1c'), courseware)
        except ValueError as exc:
            if automatic:
                self._set_feedback(f'抬头率偏低，未自动生成问题。{exc}', 'warning')
            else:
                self._question_error(str(exc))
            return
        if not self.key:
            if automatic:
                self._set_feedback('抬头率偏低，建议提问（未配置 API 密钥，未自动生成）。', 'warning')
            else:
                self._question_error('请在设置中填写 API 密钥，再生成问题。')
            return
        now = time.monotonic() if now is None else now
        if not self.gate.acquire(now, automatic=automatic):
            return
        if automatic:
            snap = self.stats.snapshot(now)
            if snap.window_valid:
                self.markers.append((now, snap.window_up / snap.window_valid))
        self.pending_question = self.session, automatic
        request = (self.cfg.api_url, self.cfg.model, self.key, text)

        def await_result():
            try:
                ok, result = generate_with_deadline(*request, courseware=courseware)
            except Exception:
                ok, result = False, '模型请求失败，请稍后重试。'
            self.events.put((None, 'question', (ok, result)))

        self._set_feedback('正在生成问题…')
        self._update_question()
        self._update_buttons()
        try:
            threading.Thread(target=await_result, name='question-request', daemon=True).start()
        except RuntimeError:
            self.handle(None, 'question', (False, '无法启动问答任务，请稍后重试。'))

    def _update_question(self, message=''):
        index, size = self.question_index, len(self.history)
        has_question = 0 <= index < size
        if has_question:
            self.empty_question.grid_remove()
            self.question_history.grid(row=0, column=0, sticky='nsew')
            question = self.history[index]
            source = '自动触发' if question.automatic else '手动生成'
            generating = ' · 生成中…' if self.gate.busy else ''
            self.question_meta.configure(text=f'{source}  ·  {question.created:%H:%M:%S}{generating}')
            prompt, answer = split_answer(question.text)
            text = f'{prompt}\n\n参考答案：{answer}' if self.answer_visible and answer else prompt
        else:
            self.question_history.grid_remove()
            self.empty_question.grid(row=0, column=0, sticky='nsew')
            if self.gate.busy:
                prompt = '正在生成课堂提问与参考答案…'
            elif not self.key:
                prompt = '尚未配置 API 密钥，配置后即可生成课堂提问'
            elif self.courseware and self.courseware.text:
                prompt = message or '课件已就绪，可直接点击「生成问题」，也可填写本节重点'
            elif self.courseware:
                prompt = message or '课件未提取到文字，请填写本节知识点后生成问题'
            else:
                prompt = message or '上传课件或输入本节知识点后，点击「生成问题」'
            self.empty_prompt.configure(text=prompt, wraplength=370)
            if not self.key and not self.gate.busy:
                self.empty_glyph.pack(before=self.empty_prompt, pady=(0, 3))
                self.open_settings.pack(pady=(6, 0))
            else:
                self.empty_glyph.pack_forget()
                self.open_settings.pack_forget()
            answer = ''
            text = ''
        self.question_text.configure(state='normal')
        self.question_text.delete('1.0', 'end')
        self.question_text.insert('1.0', text)
        self.question_text.configure(state='disabled')
        self.question_position.configure(text=f'{index + 1 if has_question else 0} / {size}')
        self.answer_button.set_action('隐藏参考答案' if self.answer_visible else '显示参考答案',
                                      self._toggle_answer, 'secondary')
        self._enable(self.answer_button, bool(answer))
        self._enable(self.copy_button, has_question)
        self._enable(self.prev_button, index > 0)
        self._enable(self.next_button, 0 <= index < size - 1)

    def _move_question(self, delta):
        index = self.question_index + delta
        if 0 <= index < len(self.history):
            self.question_index, self.answer_visible = index, False
            self._update_question()

    def _toggle_answer(self):
        self.answer_visible = not self.answer_visible
        self._update_question()

    def _copy_question(self):
        if 0 <= self.question_index < len(self.history):
            text = self.question_text.get('1.0', 'end-1c')
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self._set_feedback('已复制当前显示的内容。')

    def export(self):
        try:
            data = self.stats.export_data(threshold=self.cfg.trigger_threshold)
        except ValueError as exc:
            self._set_feedback(str(exc), 'error')
            return
        session, stopped = self.session, not self.stats.running
        filename = '模拟演示_课堂监测汇总.csv' if self.demo else '课堂监测汇总.csv'
        path = filedialog.asksaveasfilename(parent=self.root, title='导出课堂监测汇总',
                                            initialfile=filename, defaultextension='.csv',
                                            filetypes=[('CSV', '*.csv')])
        if not path:
            return
        try:
            export_csv(path, data)
        except OSError:
            self._set_feedback('无法写入报表，请检查文件占用和目录权限。', 'error')
            messagebox.showerror('导出失败', '无法写入报表，请检查文件占用和目录权限。', parent=self.root)
            return
        if stopped and session == self.session:
            self.exported = True
        self._set_feedback(f'已导出 {Path(path).name}')

    def _dialog(self, title):
        dialog = tk.Toplevel(self.root, bg=WHITE)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        return dialog

    def settings(self):
        if self.worker is not None or self.gate.busy:
            return
        dialog = self._dialog('监测与接口设置')
        form = tk.Frame(dialog, bg=WHITE, padx=15, pady=10)
        form.pack(fill='both', expand=True)
        variables = {}
        for row, name in enumerate(SETTINGS):
            value = getattr(self.cfg, name)
            self._label(form, SETTINGS[name]).grid(row=row, column=0, sticky='w', pady=3)
            if isinstance(value, bool):
                variable = tk.BooleanVar(dialog, value)
                ToggleSwitch(form, variable).grid(row=row, column=1, sticky='w', padx=(12, 0))
            else:
                variable = tk.StringVar(dialog, str(value))
                ttk.Entry(form, textvariable=variable, font=self._font(13), width=43).grid(row=row, column=1, sticky='ew', padx=(12, 0))
            variables[name] = variable
        row = len(SETTINGS)
        key = tk.StringVar(dialog, self.key)
        self._label(form, 'API 密钥（仅本次运行）').grid(row=row, column=0, sticky='w', pady=3)
        ttk.Entry(form, textvariable=key, font=self._font(13), show='•', width=43).grid(row=row, column=1, sticky='ew', padx=(12, 0))
        warning = self._label(form, '', color=RED, wraplength=470, justify='left')
        warning.grid(row=row + 1, columnspan=2, sticky='w', pady=3)
        buttons = tk.Frame(form, bg=WHITE)
        buttons.grid(row=row + 2, columnspan=2, sticky='e', pady=(2, 0))

        def save():
            if self.worker is not None or self.gate.busy:
                warning.configure(text='请在停止监测且请求结束后保存设置。')
                return
            values = {}
            for field in fields(Config):
                try:
                    values[field.name] = type(getattr(self.cfg, field.name))(variables[field.name].get())
                except ValueError:
                    warning.configure(text=f'请输入有效的{SETTINGS[field.name]}。')
                    return
            try:
                with tempfile.TemporaryDirectory() as directory:
                    candidate = Path(directory) / 'candidate.json'
                    save_config(Config(**values), candidate)
                    cfg, warnings = load_config(candidate)
                if warnings:
                    warning.configure(text='未保存。' + ' '.join(warnings))
                    return
                save_config(cfg)
            except ValueError:
                warning.configure(text='未保存。数值须为有限数字。')
                return
            except OSError:
                warning.configure(text='无法写入配置，请检查项目目录权限。')
                return
            self.cfg, self.key = cfg, key.get().strip()
            self.gate.cooldown = self.cfg.cooldown_seconds
            self._set_feedback('设置已保存。')
            self._update_question()
            dialog.destroy()

        self._button(buttons, '取消', dialog.destroy).pack(side='left', padx=5)
        self._button(buttons, '保存设置', save, 'primary').pack(side='left')

    def _fresh_ratio(self):
        if not self.ready or self.capped or len(self.faces) != 1 or time.monotonic() - self.detect_stamp > FRESH_SECONDS:
            return None
        ratio = self.faces[0]['ratio']
        return ratio if ratio is not None and math.isfinite(ratio) and 0 <= ratio <= 1.1 else None

    def calibrate(self):
        if self.demo or not self.ready or self.calibration is not None:
            return
        dialog = self._dialog('单人姿态校准')
        values = {'正视': None, '低头': None}
        self._label(dialog, '让一张人脸进入画面，保持正视或低头，再分别采集。', anchor='w').pack(
            fill='x', padx=15, pady=(12, 4))
        ruler_card = RoundedCard(dialog, width=507, height=140, radius=12, surface=BENTO,
                                 border=BENTO_BORDER, shadow=False)
        ruler_card.pack(padx=15)
        ruler = tk.Canvas(ruler_card.inner, bg=BENTO, highlightthickness=0)
        ruler.pack(fill='both', expand=True)
        live = self._label(dialog, '', 12, color=MUTED, anchor='w')
        live.pack(fill='x', padx=15, pady=4)
        note = self._label(dialog, '', 12, color=WARM_INK, anchor='w', wraplength=490, justify='left')
        note.pack(fill='x', padx=15)
        buttons = tk.Frame(dialog, bg=WHITE)
        buttons.pack(fill='x', padx=15, pady=(6, 12))

        def update_ruler():
            ratio = self._fresh_ratio()
            current = f'{ratio:.3f}' if ratio is not None else '不可用'
            first, second = values['正视'], values['低头']
            ruler.delete('all')
            left, right, axis = 32, max(460, ruler.winfo_width() - 32), 62

            def x(value):
                return left + (right - left) * max(0, min(1.1, value)) / 1.1

            try:
                threshold, margin, _ = calibration_values(first, second)
            except ValueError:
                summary = ''
            else:
                draw_rounded_rect(ruler, x(threshold - margin), 31, x(threshold + margin), 85, 5,
                                  fill=WARM, outline='')
                ruler.create_line(x(threshold), 31, x(threshold), 85, fill=RED)
                ruler.create_text(x(threshold), 23, text=f'T {threshold:.3f}',
                                  fill=RED, font=self.tick_font)
                summary = f'  ·  T {threshold:.3f} ± {margin:.3f}'
            ruler.create_line(left, axis, right, axis, fill=MUTED, width=1)
            for tick in (0, .2, .4, .6, .8, 1.0, 1.1):
                ruler.create_line(x(tick), axis - 3, x(tick), axis + 4, fill=MUTED)
                ruler.create_text(x(tick), axis + 14, text=f'{tick:g}', fill=MUTED, font=self.tick_font)
            for sample, tag, color in ((first, 'q₁', BLUE), (second, 'q₂', TEAL)):
                if sample is not None:
                    pos = x(sample)
                    ruler.create_line(pos, axis + 5, pos, 94, fill=color, width=2)
                    label_y = 101 if tag == 'q₁' else 116
                    ruler.create_text(pos, label_y, text=f'{tag} {sample:.3f}', fill=color, font=self.tick_font)
            if ratio is not None:
                pos = x(ratio)
                ruler.create_polygon(pos - 5, axis - 14, pos + 5, axis - 14, pos, axis - 4, fill=INK)
            live.configure(text=f'当前 q {current}{summary}')

        def capture(pose):
            ratio = self._fresh_ratio()
            if ratio is None:
                note.configure(text='需要恰好一张人脸，且最近 2 秒内有可用的姿态比值。')
                return
            values[pose] = ratio
            note.configure(text=f'已采集{pose}样本 {ratio:.3f}。')
            update_ruler()

        def close_dialog():
            self.calibration = None
            dialog.destroy()

        def save():
            try:
                threshold, margin, down_larger = calibration_values(values['正视'], values['低头'])
            except ValueError as exc:
                note.configure(text=str(exc))
                return
            cfg = replace(self.cfg, pose_threshold=threshold, pose_margin=margin, down_is_larger=down_larger)
            try:
                save_config(cfg)
            except OSError:
                note.configure(text='无法写入校准参数，请检查项目目录权限。')
                return
            self.cfg = cfg
            close_dialog()
            self.stop()
            self._set_feedback('校准已保存。重新启动监测后应用新阈值。')

        dialog.protocol('WM_DELETE_WINDOW', close_dialog)
        self._button(buttons, '采集正视样本', lambda: capture('正视')).pack(side='left', padx=(0, 5))
        self._button(buttons, '采集低头样本', lambda: capture('低头')).pack(side='left')
        self._button(buttons, '保存校准', save, 'primary').pack(side='right')
        self.calibration = dialog, update_ruler
        update_ruler()

    def _help(self):
        messagebox.showinfo(
            '使用说明',
            '启动监测后，可查看当前抬头率及滑动窗口。抬头率表示可判定姿态中的抬头比例。\n\n'
            '真实模式下，可在恰好一张人脸的画面中采集正视和低头样本进行校准。课堂拍摄前请告知参与者用途。\n\n'
            '上传课件或填写知识点后，配置 API 密钥即可手动或自动生成问题。两者同时提供时，知识点作为本节提问重点。使用前请教师审核。\n\n'
            '程序在本机提取课件文字。模型服务只接收课件的文字节选、填写的知识点和生成指令。原始文件和摄像头画面均留在本机。\n\n'
            '停止监测后可导出 CSV 报表，查看每分钟的抬头率、预警状态及全节课汇总。模拟模式下可切换三张模拟人脸的姿态。',
            parent=self.root,
        )
