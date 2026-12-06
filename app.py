# -*- coding: utf-8 -*-
# Copyright (c) 2026 SquadQueueWatcher Contributors
# SPDX-License-Identifier: MIT
"""
app.py —— 《战术小队》排队监控 · 图形界面

用法：
    双击 启动界面.bat
    或 python app.py

界面分四块：
    顶部 状态区   —— 监控中 / 已停止、当前排队人数、下次检查倒计时
    中部 控制区   —— 开始监控 / 停止监控 / 框选排队区域 / 框选继续按钮
    配置面板      —— 直接改 config.json 的内容，点保存写回文件
    底部 日志区   —— 实时滚动显示后台线程的日志

线程模型：
    监控循环跑在后台 threading.Thread 里，所有事件（日志 / 状态）通过
    queue.Queue 送回主线程，由 after() 定时取出刷新界面 —— 主线程绝不阻塞。
"""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox

# 必须在导入 customtkinter 之前设置 DPI 感知，否则打包后窗口缩放与控件缩放会不一致
import ctypes as _ctypes
try:
    _ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        _ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
import customtkinter as ctk

BASE_DIR = (os.path.dirname(os.path.abspath(sys.executable))
            if getattr(sys, "frozen", False)
            else os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import squad_queue_watcher as core

if getattr(sys, "frozen", False):
    # 打包成 exe 后，配置和日志要落在 exe 所在目录，而不是临时解包目录
    core.BASE_DIR = BASE_DIR
    core.CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
    try:
        _cfg, _created = core.load_config()
        core.apply_config(_cfg)
    except Exception:
        core.apply_config(core.DEFAULT_CONFIG)

# ------------------------------ 配色 ------------------------------
COLOR_BG = "#0B0E14"
COLOR_CARD = "#141821"
COLOR_CARD_2 = "#1A1F2B"
COLOR_BORDER = "#252B38"
COLOR_TEXT = "#E8ECF4"
COLOR_MUTED = "#8A93A6"
COLOR_ACCENT = "#3B82F6"
COLOR_GREEN = "#22C55E"
COLOR_RED = "#EF4444"
COLOR_AMBER = "#F59E0B"

FONT_FAMILY = "Microsoft YaHei UI"

AGREEMENT_FILE = ".agreed"

DISCLAIMER_TEXT = (
    "本工具纯本地截屏识别，绝不读取/修改游戏内存，不注入游戏。\n\n"
    "本工具与游戏官方及服务器运营方无关，仅供个人学习与辅助。\n\n"
    "若因使用本工具违反服务器规则导致账号受罚，或造成其他损失，由使用者自行承担。\n\n"
    "点击『同意』即表示您接受本声明。"
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")



def _font(size, weight="normal"):
    return ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()


        self.title("战术小队 · 排队监控")
        self.configure(fg_color=COLOR_BG)
        self.geometry("1180x790")
        self.minsize(980, 840)
        self.resizable(True, True)
        # 触发 CTk 计算本窗口的 DPI 缩放（打包后不主动问一次，窗口会按 1.0 缩放）
        try:
            ctk.ScalingTracker.get_window_scaling(self)
        except Exception:
            pass

        # ---- 运行时状态 ----
        self.events = queue.Queue()          # 后台线程 -> 主线程
        self.monitor = None
        self.worker = None
        self.next_at = None
        self.running = False
        self.picking = False
        self.vars = {}

        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_header()
        self._build_status()
        self._build_controls()
        self._build_config()
        self._build_log()

        self._load_config_into_form()

        # 主线程定时器：收事件 + 刷倒计时
        self.after(80, self._drain_events)
        self.after(250, self._tick_countdown)

        self._append_log("[界面] 就绪。配置来自 config.json")

        # 首次运行先要求同意免责声明，同意了才继续
        if self._has_agreed():
            self.after(250, self._fit_window)
        else:
            self.withdraw()
            self.after(150, self._ask_disclaimer)

    # ============================================================
    # 免责声明（首次运行强制同意）
    # ============================================================
    def _agreement_path(self):
        return os.path.join(BASE_DIR, AGREEMENT_FILE)

    def _has_agreed(self):
        return os.path.isfile(self._agreement_path())

    def _write_agreement(self):
        try:
            with open(self._agreement_path(), "w", encoding="utf-8") as fp:
                fp.write("agreed at %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
            return True
        except Exception:
            return False

    def _ask_disclaimer(self):
        """首次运行弹出免责声明（用系统原生对话框，任何 DPI 下都不会被裁）。"""
        from tkinter import messagebox as _mb

        text = (DISCLAIMER_TEXT +
                "\n\n点击『是』表示您同意并继续使用；点击『否』将直接退出程序。")
        agreed = _mb.askyesno("⚠️ 免责声明 · 首次使用", text,
                              icon="warning", default="no")
        self._disclaimer_shown = True
        if agreed:
            ok = self._write_agreement()
            self._append_log("[免责声明] 已同意" + ("" if ok else "（标记文件写入失败）"))
            self.deiconify()
            self.lift()
            self._fit_window()
        else:
            self._append_log("[免责声明] 拒绝，程序退出")
            try:
                self.destroy()
            except Exception:
                pass
            os._exit(0)
    # ============================================================
    # 界面搭建
    # ============================================================
    def _fit_window(self):
        """按 CTk 的窗口缩放算出像素尺寸，再按屏幕留出边距并居中。"""
        # 打包后系统对窗口的缩放与 Tk 记录的比例不一致，exe 用更贴近实际像素的尺寸
        if getattr(sys, "frozen", False):
            want_w, want_h = 1500, 1040
        else:
            want_w, want_h = 1180, 820
        try:
            self.geometry("%dx%d" % (want_w, want_h))
            self.update_idletasks()
            scale = float(ctk.ScalingTracker.get_window_scaling(self) or 1.0)
        except Exception:
            scale = 1.0
        if scale <= 0:
            scale = 1.0

        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        max_w = int((screen_w - 40) / scale)
        max_h = int((screen_h - 100) / scale)
        width = max(760, min(want_w, max_w))
        height = max(560, min(want_h, max_h))

        try:
            self.geometry("%dx%d" % (width, height))
            self.update_idletasks()
            x = max(0, (screen_w - int(width * scale)) // 2)
            y = max(0, (screen_h - int(height * scale)) // 2 - 12)
            self.geometry("+%d+%d" % (x, y))
            if getattr(sys, "frozen", False):
                # exe 的 DPI 换算不一致，直接最大化，保证内容完整可见
                self.after(300, lambda: self.state("zoomed"))
        except Exception:
            pass
    def _build_header(self):
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(20, 8))

        self.title_label = ctk.CTkLabel(
            header, text="SQUAD QUEUE WATCHER",
            font=_font(20, "bold"), text_color=COLOR_TEXT,
        )
        self.title_label.pack(side="left")
        # 🥚 彩蛋：双击标题
        self.title_label.bind("<Double-Button-1>",
                              lambda _event: self._show_easter_egg())

        ctk.CTkLabel(
            header, text="本地 OCR · 不读内存 · 不注入游戏 · v%s" % core.VERSION,
            font=_font(12), text_color=COLOR_MUTED,
        ).pack(side="left", padx=(14, 0), pady=(6, 0))

    def _show_easter_egg(self):
        messagebox.showinfo(
            "关于",
            "✨ 感谢使用！本工具由 李二牛 开发，祝你把把秒进！",
        )

    def _build_status(self):
        card = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=18,
                            border_width=1, border_color=COLOR_BORDER)
        card.pack(fill="x", padx=16, pady=(4, 12))
        card.grid_columnconfigure(0, weight=0)
        card.grid_columnconfigure(1, weight=1)
        card.grid_columnconfigure(2, weight=0)

        # 左：状态灯 + 文字
        left = ctk.CTkFrame(card, fg_color="transparent")
        left.grid(row=0, column=0, padx=(16, 10), pady=14, sticky="w")

        dot_row = ctk.CTkFrame(left, fg_color="transparent")
        dot_row.pack(anchor="w")
        self.dot = ctk.CTkFrame(dot_row, width=12, height=12,
                                corner_radius=6, fg_color=COLOR_MUTED)
        self.dot.pack(side="left", pady=(6, 0))
        self.state_label = ctk.CTkLabel(
            dot_row, text="已停止", font=_font(26, "bold"), text_color=COLOR_MUTED,
        )
        self.state_label.pack(side="left", padx=(10, 0))

        self.state_hint = ctk.CTkLabel(
            left, text="点击「开始监控」进入排队监控", font=_font(12),
            text_color=COLOR_MUTED,
        )
        self.state_hint.pack(anchor="w", pady=(4, 0))

        # 中：当前人数
        middle = ctk.CTkFrame(card, fg_color="transparent")
        middle.grid(row=0, column=1, padx=20, pady=14)
        ctk.CTkLabel(middle, text="当前排队人数", font=_font(12),
                     text_color=COLOR_MUTED).pack(anchor="center")
        self.count_label = ctk.CTkLabel(
            middle, text="--", font=_font(34, "bold"), text_color=COLOR_TEXT,
        )
        self.count_label.pack(anchor="center")

        # 右：倒计时
        right = ctk.CTkFrame(card, fg_color="transparent")
        right.grid(row=0, column=2, padx=(10, 16), pady=14, sticky="e")
        ctk.CTkLabel(right, text="下次检查倒计时", font=_font(12),
                     text_color=COLOR_MUTED).pack(anchor="e")
        self.countdown_label = ctk.CTkLabel(
            right, text="--:--", font=_font(28, "bold"), text_color=COLOR_MUTED,
        )
        self.countdown_label.pack(anchor="e")

    def _build_controls(self):
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(0, 12))

        self.start_btn = ctk.CTkButton(
            bar, text="▶  开始监控", width=170, height=46, corner_radius=12,
            font=_font(15, "bold"), fg_color=COLOR_GREEN, hover_color="#16A34A",
            text_color="#04140A", command=self.start_monitor,
        )
        self.start_btn.pack(side="left")

        self.stop_btn = ctk.CTkButton(
            bar, text="⏸  停止监控", width=150, height=46, corner_radius=12,
            font=_font(15, "bold"), fg_color=COLOR_CARD_2, hover_color="#2A3242",
            text_color=COLOR_TEXT, border_width=1, border_color=COLOR_BORDER,
            command=self.stop_monitor, state="disabled",
        )
        self.stop_btn.pack(side="left", padx=(12, 0))

        self.pick_btn = ctk.CTkButton(
            bar, text="🔲  框选排队区域", width=170, height=46, corner_radius=12,
            font=_font(15, "bold"), fg_color=COLOR_ACCENT, hover_color="#2563EB",
            text_color="#FFFFFF", command=lambda: self.pick_area("area"),
        )
        self.pick_btn.pack(side="left", padx=(12, 0))

        self.pick_btn2 = ctk.CTkButton(
            bar, text="🔲  框选继续按钮", width=170, height=46, corner_radius=12,
            font=_font(15, "bold"), fg_color=COLOR_CARD_2, hover_color="#2A3242",
            text_color=COLOR_TEXT, border_width=1, border_color=COLOR_BORDER,
            command=lambda: self.pick_area("continue"),
        )
        self.pick_btn2.pack(side="left", padx=(12, 0))

        self.save_btn = ctk.CTkButton(
            bar, text="💾  保存配置", width=140, height=46, corner_radius=12,
            font=_font(15, "bold"), fg_color=COLOR_AMBER, hover_color="#D97706",
            text_color="#1A1200", command=self.save_config,
        )
        self.save_btn.pack(side="right")

    def _section(self, parent, title):
        card = ctk.CTkFrame(parent, fg_color=COLOR_CARD, corner_radius=16,
                            border_width=1, border_color=COLOR_BORDER)
        ctk.CTkLabel(card, text=title, font=_font(13, "bold"),
                     text_color=COLOR_TEXT).pack(anchor="w", padx=14, pady=(14, 6))
        return card

    def _field(self, parent, label, key, width=180, placeholder=""):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=5)
        ctk.CTkLabel(row, text=label, width=96, anchor="w",
                     font=_font(12), text_color=COLOR_MUTED).pack(side="left")
        var = ctk.StringVar()
        entry = ctk.CTkEntry(row, textvariable=var, width=width, height=32,
                             corner_radius=8, fg_color=COLOR_CARD_2,
                             border_color=COLOR_BORDER, border_width=1,
                             font=_font(12), placeholder_text=placeholder)
        entry.pack(side="left", fill="x", expand=True)
        self.vars[key] = var
        return entry

    def _build_config(self):
        wrap = ctk.CTkFrame(self, fg_color="transparent")
        wrap.pack(fill="x", padx=16, pady=(0, 12))

        # 配置项变多了，用可滚动区域装，窗口小的时候也能看全
        holder = ctk.CTkFrame(wrap, fg_color="transparent", height=350)
        holder.pack(fill="x")
        holder.pack_propagate(False)

        self.cfg_scroll = ctk.CTkScrollableFrame(
            holder, height=350, fg_color="transparent",
            scrollbar_button_color=COLOR_BORDER,
            scrollbar_button_hover_color=COLOR_ACCENT,
        )
        self.cfg_scroll.pack(fill="both", expand=True)

        wrap = ctk.CTkFrame(self.cfg_scroll, fg_color="transparent")
        wrap.pack(fill="x", expand=True)
        wrap.grid_columnconfigure(0, weight=1, uniform="cfg")
        wrap.grid_columnconfigure(1, weight=1, uniform="cfg")

        # ---- 左：推送设置 ----
        push = self._section(wrap, "📱 推送设置")
        push.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        row = ctk.CTkFrame(push, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=5)
        ctk.CTkLabel(row, text="推送方式", width=96, anchor="w",
                     font=_font(12), text_color=COLOR_MUTED).pack(side="left")
        self.method_var = ctk.StringVar(value="meow")
        ctk.CTkOptionMenu(
            row, values=["meow", "bark", "serverchan", "custom"],
            variable=self.method_var,
            width=150, height=32, corner_radius=8, font=_font(12),
            fg_color=COLOR_CARD_2, button_color=COLOR_ACCENT,
            button_hover_color="#2563EB", dropdown_fg_color=COLOR_CARD_2,
        ).pack(side="left")

        self._field(push, "MeoW 昵称", "meow_nickname")
        self._field(push, "Bark 地址", "bark_url")
        self._field(push, "Server酱 Key", "serverchan_key")
        self._field(push, "自定义 Webhook", "custom_webhook_url")

        self.test_btn = ctk.CTkButton(
            push, text="🧪  测试推送", height=34, corner_radius=8,
            font=_font(12, "bold"), fg_color=COLOR_CARD_2,
            hover_color="#2A3242", text_color=COLOR_TEXT,
            border_width=1, border_color=COLOR_BORDER,
            command=self.test_push, width=130,
        )
        self.test_btn.pack(anchor="w", padx=14, pady=(4, 2))

        ctk.CTkLabel(
            push, text="鸿蒙填昵称 / iOS 填 Bark / 微信填 SendKey / 机器人填 Webhook",
            font=_font(11), text_color=COLOR_MUTED,
        ).pack(anchor="w", padx=14, pady=(2, 12))

        # ---- 右：推送文案（上） + 识别区域 + 间隔 ----
        area_card = self._section(wrap, "✍️ 推送文案 与 🎯 识别区域")
        area_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

        self._field(area_card, "推送标题", "notify_title")

        content_row = ctk.CTkFrame(area_card, fg_color="transparent")
        content_row.pack(fill="x", padx=14, pady=(2, 8))
        ctk.CTkLabel(content_row, text="推送内容", width=96, anchor="nw",
                     font=_font(12), text_color=COLOR_MUTED).pack(
            side="left", pady=(6, 0))
        self.content_box = ctk.CTkTextbox(
            content_row, height=58, corner_radius=8, fg_color=COLOR_CARD_2,
            border_color=COLOR_BORDER, border_width=1, font=_font(12),
            wrap="word",
        )
        self.content_box.pack(side="left", fill="x", expand=True)

        ctk.CTkFrame(area_card, fg_color=COLOR_BORDER, height=1).pack(
            fill="x", padx=14, pady=8)

        self._xy_row(area_card, "排队区域", "area")
        self._xy_row(area_card, "继续按钮", "continue")

        relative_row = ctk.CTkFrame(area_card, fg_color="transparent")
        relative_row.pack(fill="x", padx=14, pady=(2, 4))
        self.relative_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            relative_row, text="坐标相对游戏窗口（窗口移动后自动跟随）",
            variable=self.relative_var, font=_font(11), checkbox_width=18,
            checkbox_height=18, corner_radius=4, border_width=2,
            fg_color=COLOR_ACCENT, hover_color="#2563EB",
            text_color=COLOR_MUTED,
        ).pack(side="left")
        ctk.CTkButton(
            relative_row, text="按当前窗口换算", width=110, height=26,
            corner_radius=8, font=_font(11), fg_color=COLOR_CARD_2,
            hover_color="#2A3242", text_color=COLOR_TEXT, border_width=1,
            border_color=COLOR_BORDER, command=self.convert_to_relative,
        ).pack(side="left", padx=(10, 0))

        ctk.CTkFrame(area_card, fg_color=COLOR_BORDER, height=1).pack(
            fill="x", padx=14, pady=8)

        intervals = ctk.CTkFrame(area_card, fg_color="transparent")
        intervals.pack(fill="x", padx=14, pady=(0, 12))

        def small(label, key, hint):
            box = ctk.CTkFrame(intervals, fg_color="transparent")
            box.pack(side="left", padx=(0, 10))
            ctk.CTkLabel(box, text=label, font=_font(11),
                         text_color=COLOR_MUTED).pack(anchor="w")
            var = ctk.StringVar()
            ctk.CTkEntry(box, textvariable=var, width=62, height=30,
                         corner_radius=8, fg_color=COLOR_CARD_2,
                         border_color=COLOR_BORDER, border_width=1,
                         font=_font(12)).pack()
            ctk.CTkLabel(box, text=hint, font=_font(10),
                         text_color="#5C6478").pack(anchor="w")
            self.vars[key] = var

        small("人多 >15", "interval_many", "秒")
        small("中 11-15", "interval_mid", "秒")
        small("少 5-10", "interval_few", "秒")
        small("临界 1-4", "interval_critical", "秒")
        small("失败重试", "interval_retry", "秒")

    def _xy_row(self, parent, label, prefix):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=5)
        ctk.CTkLabel(row, text=label, width=96, anchor="w",
                     font=_font(12), text_color=COLOR_MUTED).pack(side="left")
        for name in ("x1", "y1", "x2", "y2"):
            var = ctk.StringVar()
            ctk.CTkEntry(row, textvariable=var, width=58, height=30,
                         corner_radius=8, fg_color=COLOR_CARD_2,
                         border_color=COLOR_BORDER, border_width=1,
                         font=_font(12)).pack(side="left", padx=(0, 6))
            self.vars["%s_%s" % (prefix, name)] = var

    def _build_log(self):
        card = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=16,
                            border_width=1, border_color=COLOR_BORDER)
        card.pack(fill="both", expand=True, padx=16, pady=(0, 20))

        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(head, text="运行日志", font=_font(13, "bold"),
                     text_color=COLOR_TEXT).pack(side="left")
        ctk.CTkButton(head, text="清空", width=64, height=26, corner_radius=8,
                      font=_font(11), fg_color=COLOR_CARD_2,
                      hover_color="#2A3242", text_color=COLOR_MUTED,
                      command=self._clear_log).pack(side="right")

        self.log_box = ctk.CTkTextbox(
            card, height=120, fg_color="#0D1017", corner_radius=10, border_width=0,
            font=ctk.CTkFont(family="Consolas", size=12),
            text_color="#C9D3E3", wrap="word",
        )
        self.log_box.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.log_box.configure(state="disabled")

        # 底部小字：AI 辅助开发声明（低调，不抢彩蛋风头）
        ctk.CTkLabel(
            self, text="* 本程序界面及逻辑由 DeepSeek Harness 辅助开发",
            font=_font(10), text_color="#4E5668",
        ).pack(fill="x", padx=28, pady=(0, 8))

    # ============================================================
    # 配置读写
    # ============================================================
    def _load_config_into_form(self):
        try:
            cfg, created = core.load_config()
        except Exception as exc:
            messagebox.showerror("配置读取失败", "config.json 读不出来：\n%r" % (exc,))
            cfg = dict(core.DEFAULT_CONFIG)
            created = False
        core.apply_config(cfg)

        self.method_var.set(cfg.get("notify_method", "meow"))
        for key in ("meow_nickname", "bark_url", "serverchan_key",
                    "custom_webhook_url"):
            self.vars[key].set(str(cfg.get(key, "")))
        self.vars["notify_title"].set(str(cfg.get("notify_title", "")))
        self.relative_var.set(bool(cfg.get("relative_area")))
        self.content_box.delete("1.0", "end")
        self.content_box.insert("1.0", str(cfg.get("notify_content", "")))

        for prefix, cfg_key in (("area", "area"), ("continue", "continue_btn_area")):
            values = list(cfg.get(cfg_key) or [0, 0, 0, 0])
            for name, value in zip(("x1", "y1", "x2", "y2"), values):
                self.vars["%s_%s" % (prefix, name)].set(str(int(value)))

        for key in ("interval_many", "interval_mid", "interval_few",
                    "interval_critical", "interval_retry"):
            self.vars[key].set(str(cfg.get(key, "")))

        self._refresh_state_ui("stopped")
        if created:
            self._append_log("[配置] 未找到 config.json，已生成默认模板，请先框选坐标")

    _FIELD_LABELS = {
        "area_x1": "排队区域 x1", "area_y1": "排队区域 y1",
        "area_x2": "排队区域 x2", "area_y2": "排队区域 y2",
        "continue_x1": "继续按钮 x1", "continue_y1": "继续按钮 y1",
        "continue_x2": "继续按钮 x2", "continue_y2": "继续按钮 y2",
        "interval_many": "人多间隔", "interval_mid": "中等人间隔",
        "interval_few": "人少间隔", "interval_critical": "临界间隔",
        "interval_retry": "失败重试",
    }

    def _form_to_config(self, require_area=True):
        # 以当前生效配置打底：界面没有暴露的高级字段（http_timeout / 日志文件名 /
        # SIFT 阈值 / 继续按钮关键字等）沿用原值，避免点一次保存就被静默重置成默认值。
        try:
            cfg = dict(core.current_config())
        except Exception:
            cfg = dict(core.DEFAULT_CONFIG)

        def as_int(key, default):
            raw = str(self.vars[key].get()).strip() if key in self.vars else str(default)
            try:
                return int(raw)
            except ValueError:
                raise ValueError("%s 必须是整数，当前填的是 %r"
                                 % (self._FIELD_LABELS.get(key, key), raw))

        cfg.update({
            "notify_method": self.method_var.get(),
            "meow_nickname": self.vars["meow_nickname"].get().strip(),
            "bark_url": self.vars["bark_url"].get().strip(),
            "serverchan_key": self.vars["serverchan_key"].get().strip(),
            "custom_webhook_url": self.vars["custom_webhook_url"].get().strip(),
            "notify_title": self.vars["notify_title"].get().strip(),
            "notify_content": self.content_box.get("1.0", "end").strip(),
            "relative_area": bool(self.relative_var.get()),
        })
        for prefix, cfg_key in (("area", "area"), ("continue", "continue_btn_area")):
            cfg[cfg_key] = [
                as_int("%s_%s" % (prefix, n), 0) for n in ("x1", "y1", "x2", "y2")
            ]
        for key in ("interval_many", "interval_mid", "interval_few",
                    "interval_critical", "interval_retry"):
            cfg[key] = as_int(key, 0)

        if require_area and (cfg["area"][2] <= cfg["area"][0]
                             or cfg["area"][3] <= cfg["area"][1]):
            raise ValueError("排队区域的 x2/y2 必须大于 x1/y1（请先框选）")
        for key, label in (("interval_many", "人多间隔"), ("interval_mid", "中等人间隔"),
                           ("interval_few", "人少间隔"), ("interval_critical", "临界间隔"),
                           ("interval_retry", "失败重试")):
            if cfg[key] <= 0:
                raise ValueError("%s 必须是大于 0 的整数（单位：秒）" % label)
        return cfg

    def save_config(self, silent=False):
        try:
            cfg = self._form_to_config()
        except ValueError as exc:
            messagebox.showerror("配置有误", str(exc))
            return False
        try:
            core.save_config(cfg)
            core.apply_config(cfg)
        except Exception as exc:
            messagebox.showerror("保存失败", "%r" % (exc,))
            return False
        self._append_log("[配置] 已保存到 config.json")
        if not silent:
            self._toast("已保存")
        return True

    def _toast(self, text):
        self.state_hint.configure(text=text, text_color=COLOR_GREEN)
        # 1.6 秒后按当前状态恢复提示：监控进行中不能再说「点击开始监控」
        self.after(1600, lambda: self._refresh_state_ui(
            "running" if self.running else "stopped"))

    # ============================================================
    # 测试推送
    # ============================================================
    def test_push(self):
        try:
            cfg = self._form_to_config(require_area=False)
        except ValueError as exc:
            messagebox.showerror("配置有误", str(exc))
            return
        try:
            core.save_config(cfg)
            core.apply_config(cfg)
        except Exception as exc:
            messagebox.showerror("保存失败", "%r" % (exc,))
            return

        self.test_btn.configure(state="disabled", text="🧪  发送中…")
        self._append_log("[测试] 正在通过 %s 发送测试通知…" % cfg["notify_method"])
        threading.Thread(target=self._test_worker, daemon=True).start()

    def _test_worker(self):
        ok = False
        try:
            ok = core.send_test_notification()
        except Exception as exc:
            self.events.put(("log", "[测试] 异常：%r" % (exc,)))
        self.events.put(("testdone", ok))

    def _on_test_done(self, ok):
        self.test_btn.configure(state="normal", text="🧪  测试推送")
        if ok:
            self._append_log("[测试] 发送成功 ✅")
            self._toast("测试通知已发送")
        else:
            self._append_log("[测试] 发送失败 ❌ 原因见上方日志")
            self.state_hint.configure(text="测试推送失败，请检查通道配置",
                                      text_color=COLOR_RED)
            self.after(2200, lambda: self.state_hint.configure(
                text="点击「开始监控」进入排队监控", text_color=COLOR_MUTED))

    # ============================================================
    # 监控控制
    # ============================================================
    def start_monitor(self):
        if self.running:
            return
        try:
            cfg = self._form_to_config()
        except ValueError as exc:
            messagebox.showerror("配置有误", str(exc))
            return
        core.save_config(cfg)
        core.apply_config(cfg)

        area = tuple(cfg["area"])
        self.monitor = core.Monitor(area, emit=self._emit_from_thread, config=cfg)
        self.worker = threading.Thread(target=self.monitor.run, daemon=True,
                                       name="squad-monitor")
        self.worker.start()

        self.running = True
        self.next_at = None
        self._refresh_state_ui("running")
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

    def stop_monitor(self):
        if not self.running or self.monitor is None:
            return
        self._append_log("[界面] 正在停止监控…")
        self.monitor.stop()
        self.stop_btn.configure(state="disabled")
        self.state_hint.configure(text="正在停止，请稍候…", text_color=COLOR_AMBER)

    def _emit_from_thread(self, kind, payload):
        """后台线程只往队列里塞，绝不碰界面控件。"""
        self.events.put((kind, payload))

    def _drain_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                self._handle_event(kind, payload)
        except queue.Empty:
            pass
        self.after(80, self._drain_events)

    def _handle_event(self, kind, payload):
        if kind == "log":
            self._append_log(payload)
        elif kind == "status":
            count = payload.get("count")
            if payload.get("dead"):
                # 0/0：队列疑似卡死，用告警色显示
                self.count_label.configure(text="0/0", text_color=COLOR_AMBER)
            else:
                self.count_label.configure(
                    text="--" if count is None else str(count),
                    text_color=COLOR_TEXT if count is not None else COLOR_MUTED,
                )
            self.next_at = payload.get("next_at")
            self.countdown_label.configure(text_color=COLOR_TEXT)
        elif kind == "picked":
            which, coords = payload
            self._apply_picked(which, coords)
        elif kind == "testdone":
            self._on_test_done(payload)
        elif kind == "state":
            state = payload.get("state")
            if state == "stopped":
                self.running = False
                self.monitor = None
                self.next_at = None
                self._refresh_state_ui("stopped")
                self.countdown_label.configure(text="--:--", text_color=COLOR_MUTED)
                self.count_label.configure(text="--", text_color=COLOR_MUTED)
                self.start_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                reason = payload.get("reason") or ""
                if reason:
                    self._append_log("[界面] 已停止：%s" % reason)

    def _refresh_state_ui(self, state):
        if state == "running":
            self.state_label.configure(text="监控中", text_color=COLOR_GREEN)
            self.dot.configure(fg_color=COLOR_GREEN)
            self.state_hint.configure(text="正在后台线程中轮询排队画面…",
                                      text_color=COLOR_MUTED)
        else:
            self.state_label.configure(text="已停止", text_color=COLOR_MUTED)
            self.dot.configure(fg_color=COLOR_MUTED)
            self.state_hint.configure(text="点击「开始监控」进入排队监控",
                                      text_color=COLOR_MUTED)

    def _tick_countdown(self):
        if self.running and self.next_at:
            remain = max(0, int(round(self.next_at - time.time())))
            self.countdown_label.configure(
                text="%02d:%02d" % (remain // 60, remain % 60),
                text_color=COLOR_TEXT if remain > 0 else COLOR_AMBER,
            )
        self.after(250, self._tick_countdown)

    # ============================================================
    # 框选
    # ============================================================
    def pick_area(self, which):
        if self.picking:
            return
        if self.running:
            messagebox.showinfo("请先停止监控", "监控运行中不能框选，请先点「停止监控」。")
            return
        self.picking = True
        self.pick_btn.configure(state="disabled")
        self.pick_btn2.configure(state="disabled")
        self.state_hint.configure(text="主窗口已隐藏，请在屏幕上框选…",
                                  text_color=COLOR_AMBER)
        self._append_log("[界面] 正在打开框选工具，主窗口先隐藏，避免挡住游戏画面")

        # 先让界面把上面这句日志画出来，再隐藏自己，避免看起来像闪退
        self.after(120, lambda: self._begin_pick(which))

    def _begin_pick(self, which):
        try:
            self.withdraw()          # 隐藏主窗口，别挡住游戏
        except Exception:
            pass
        threading.Thread(target=self._pick_worker, args=(which,), daemon=True).start()

    def _restore_window(self):
        """框选结束（无论成功还是取消）后把主窗口恢复并置顶。"""
        try:
            self.deiconify()
            self.lift()
            self.focus_force()
            self.attributes("-topmost", True)
            self.after(250, lambda: self.attributes("-topmost", False))
        except Exception:
            pass

    def _pick_worker(self, which):
        coords = None
        try:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            if getattr(sys, "frozen", False):
                # exe 模式：再起一个自己，带 --pick-area 参数跑框选
                command = [sys.executable, "--pick-area"]
            else:
                command = [sys.executable,
                           os.path.join(BASE_DIR, "tools", "find_area.py")]
            proc = subprocess.run(
                command,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=env, timeout=300, cwd=BASE_DIR,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            match = re.search(r"\((-?\d+),\s*(-?\d+),\s*(-?\d+),\s*(-?\d+)\)",
                              proc.stdout or "")
            if match:
                coords = tuple(int(x) for x in match.groups())
        except Exception as exc:
            self.events.put(("log", "[界面] 框选失败：%r" % (exc,)))
        self.events.put(("picked", (which, coords)))

    def _apply_picked(self, which, coords):
        self.picking = False
        self.pick_btn.configure(state="normal")
        self.pick_btn2.configure(state="normal")
        self._restore_window()       # 框选结束，把主窗口请回来
        self._append_log("[界面] 框选结束，主窗口已恢复")

        if not coords:
            self.state_hint.configure(text="已取消框选", text_color=COLOR_MUTED)
            self._append_log("[界面] 框选已取消")
            return

        prefix = "area" if which == "area" else "continue"
        values = list(coords)
        if self.relative_var.get():
            hwnd = core.find_game_window()
            if hwnd:
                ox, oy = core.game_client_origin(hwnd)
                values = [values[0] - ox, values[1] - oy,
                          values[2] - ox, values[3] - oy]
                self._append_log("[界面] 已按游戏窗口原点 (%d,%d) 换算为相对坐标"
                                 % (ox, oy))
        for name, value in zip(("x1", "y1", "x2", "y2"), values):
            self.vars["%s_%s" % (prefix, name)].set(str(value))
        label = "排队区域" if which == "area" else "继续按钮"
        self._append_log("[界面] %s坐标已填入：%r（记得点保存）" % (label, coords))
        self.state_hint.configure(text="%s坐标已填入，记得点「保存配置」" % label,
                                  text_color=COLOR_GREEN)

    def convert_to_relative(self):
        """把当前的绝对坐标换算成"相对游戏窗口客户区"的偏移。"""
        hwnd = core.find_game_window()
        if not hwnd:
            messagebox.showerror(
                "没找到游戏窗口",
                "请先启动《战术小队》并让游戏窗口保持可见，再点一次。")
            return
        ox, oy = core.game_client_origin(hwnd)
        for prefix in ("area", "continue"):
            for name, offset in zip(("x1", "y1", "x2", "y2"), (ox, oy, ox, oy)):
                var = self.vars["%s_%s" % (prefix, name)]
                try:
                    value = int(str(var.get()).strip())
                except ValueError:
                    continue
                var.set(str(value - offset))
        self.relative_var.select()
        self._append_log("[配置] 已换算为相对游戏窗口的坐标（窗口原点 %d,%d），记得点保存"
                         % (ox, oy))
        self.state_hint.configure(text="已换算为相对坐标，记得点「保存配置」",
                                  text_color=COLOR_GREEN)

    # ============================================================
    # 日志
    # ============================================================
    def _append_log(self, text):
        try:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", text + "\n")
            # 日志太多时裁剪，避免内存无限增长
            if int(self.log_box.index("end-1c").split(".")[0]) > 2000:
                self.log_box.delete("1.0", "500.0")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        except Exception:
            pass

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    # ============================================================
    # 生命周期
    # ============================================================
    def _on_close(self):
        if self.monitor is not None:
            try:
                self.monitor.stop()
            except Exception:
                pass
            time.sleep(0.3)
        self.destroy()


def main():
    # 打包成 exe 后 CTk 的窗口缩放有时读成 1.0，与控件缩放不一致会导致内容被裁，
    # 这里按系统 DPI 统一设置一次。
    if getattr(sys, "frozen", False):
        try:
            # 统一为 1.0：窗口与控件同一口径，保证内容不被裁切
            ctk.set_widget_scaling(1.0)
            ctk.set_window_scaling(1.0)
        except Exception:
            pass

    # 打包成 exe 后，框选由"再启动一个自己 + --pick-area"完成
    if "--pick-area" in sys.argv:
        # find_area.py 在 tools/ 子目录：打包成 exe 后 tools 不会自动进 sys.path，
        # 这里手动补进去，否则 import find_area 会直接 ModuleNotFoundError。
        tools_dir = os.path.join(BASE_DIR, "tools")
        if os.path.isdir(tools_dir) and tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        try:
            import find_area
            return find_area.main()
        except Exception:
            import traceback
            traceback.print_exc()
            return 1

    core.enable_dpi_awareness()
    app = None
    try:
        app = App()
        # 界面回调里的异常不要直接崩掉，写进日志区
        app.report_callback_exception = lambda *exc_info: _show_callback_error(app, exc_info)
        app.mainloop()
    except Exception:
        import traceback
        detail = traceback.format_exc()
        try:
            with open(os.path.join(BASE_DIR, "app_error.log"), "w",
                      encoding="utf-8") as fp:
                fp.write(detail)
        except Exception:
            pass
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("界面启动失败",
                                 "详情已写入 app_error.log\n\n" + detail[-1500:])
            root.destroy()
        except Exception:
            pass


def _show_callback_error(app, exc_info):
    import traceback
    detail = "".join(traceback.format_exception(*exc_info))
    try:
        app._append_log("[界面异常] " + detail.strip().splitlines()[-1])
    except Exception:
        pass


if __name__ == "__main__":
    main()


# --------------------------------------------------
#  Developed with ❤️ by 李二牛 (Li Erniu)
# --------------------------------------------------

























