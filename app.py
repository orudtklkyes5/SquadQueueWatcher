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
import math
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
    core.LOG_PATH = os.path.join(BASE_DIR, core.LOG_FILE)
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




# ============================================================
# 使用说明（单一内容源）
# 四区帮助弹窗与 tools/gen_manual.py 生成的「使用说明.txt」都取自这里，
# 改说明只改这一处，保证界面与文档永远一致。
# ============================================================
HELP_TEXTS = {
    "status": (
        "顶部状态区",
        """【状态灯与文字】
  已停止 / 监控中，右侧小圆点颜色同步变化。

【当前排队人数】
  程序每轮 OCR 读到的名次。读不到时显示 --。

【0/0 橙色显示】
  社区服换图、炸服时排队界面会变成 0/0，队列已卡死。
  识别到 0/0（或只框名次时的裸 0）会显示橙色 0/0：
    · 连续 2 次读到才推送「⚠️ 排队已断开」，避免 OCR 抖动误报；
    · 疑似异常期间用 60 秒短间隔复查；
    · 报警一次后不再重复，读到正常名次（≥1）自动重置；
    · 报警后继续监控，队列自己恢复就不用管；
    · 只报警，不模拟键鼠、不自动重排。

【人数旁的 (-1) / (+1)】
  名次变小代表前进，显示绿色 (-1)；
  名次变大代表被插队，显示红色 (+1)。
  也就是说：(-1) 代表前进，(+1) 代表被插队。

【手动 标记】
  用「确定」提交手改人数后，人数旁会出现橙色「手动」。
  本次读数按你填的值参与提醒与间隔计算，下一轮 OCR 结果会覆盖它，
  标记随之消失。

【下次检查倒计时】
  距离下一轮截图识别的剩余时间。间隔由当前所在区间决定，
  可在「监控策略与提醒」里改成任意秒数/分钟数。
"""),
    "controls": (
        "中部控制区",
        """【▶ 开始监控】
  按当前配置启动后台线程。启动前会自动保存一次配置。

【⏸ 停止监控】
  立即中断当前等待。游戏里进服、到 1 号位、队列卡死报警都不会自动停止，
  只有「检测到已进入服务器」才会自动停止。

【🔲 框选排队区域】
  1. 进游戏，停在能看到「队列：12 / 13」的排队界面；
  2. 点按钮，主窗口会自动隐藏、屏幕变暗；
  3. 按住左键只框住斜杠前面那个名次数字，松开即自动回填。
  注意：框窄不框宽。把「队列：」或「/ 13」框进来会识别成 77 之类。

【🔲 框选继续按钮】
  框住右下角「继续」两个字。命中即为已进入服务器，推送并停止。
  这个检测每轮都做，0/0 轮也会做。

【💾 保存配置】
  校验通过后写入 config.json。坐标没框选会提示先框选。

【窗口尺寸】
  主窗口尺寸已固定，禁止拖拽缩放，但可以拖标题栏移动。
  被 Win+↑ 或双击标题栏放大时会自动还原。
"""),
    "push": (
        "推送设置",
        """【推送方式】
  meow        鸿蒙 MeoW，填昵称即可
  bark        苹果 iOS，填专属推送地址
  serverchan  安卓 / 微信，填 Server酱 SendKey
  custom      自定义 Webhook（飞书 / 钉钉 / 自建服务）

【MeoW 昵称】
  填 App 里显示的昵称。坑：昵称写错时接口仍返回 HTTP 200，
  真正的失败信息在 JSON 的 data 字段里，程序会双重校验并在日志写明原因。

【Bark 地址】
  形如 https://api.day.app/你的Key/ ，整段粘贴即可，结尾斜杠会自动补。

【Server酱 Key】
  SCT 开头的 SendKey，在 sct.ftqq.com 登录后复制。

【自定义 Webhook】
  填能接收 POST JSON {"title": "...", "content": "..."} 的地址。
  注意：飞书/钉钉官方机器人要的是 {"msg_type","content"} 格式，
  与本程序不同，需要自己中转一层；只要 200 即视为成功。

【占位符防坑】
  昵称/Key 还是「你的昵称」「你的SendKey」「YOUR_BARK_KEY」时不会发送，
  日志会提示先去填写，避免把测试消息推到别人那里。

【测试推送】
  填好后点「🧪 测试推送」立即发一条，日志会写明成功或失败原因。
"""),
    "strategy": (
        "监控策略与提醒",
        """【模式 A：节点触发（精准推送）】
  勾选节点并填人数，人数正好等于该值时立刻推送，不受冷却限制：
    节点 A（默认 == 10 人）、节点 B（默认 == 5 人）、节点 C（默认 == 1 人）。
  节点 C 命中即推「到号」文案并停止监控。
  勾选「附带动态信息」后，推送文案里的 {direction} {delta} 会被替换成
  「前进 3 名」这类实际变动（{delta} 取绝对值）。
  名次变小 = 前进（界面显示 -1），名次变大 = 被插队（界面显示 +1）。

【模式 B：区间轮询 + 推送冷却】
  按人数分三个区间，各自有轮询间隔和推送冷却：
    默认（> N 人）：间隔 N 秒
    区间 1（M ~ N 人）：间隔 N 秒，冷却 N 秒
    区间 2（2 ~ M-1 人）：间隔 N 秒，冷却 N 秒
  人数一直在变时，受冷却限制不会把手机刷爆；
  只有命中模式 A 的节点才会无视冷却立刻推送。

【特殊重试】
  识别失败：截图/OCR 读不到数字时的重试间隔。
  卡死断线：识别到 0/0（疑似队列卡死）时的复查间隔。

【间隔单位 / 确定】
  上方可切「秒 / 分钟」，改完点「确定」立即保存，
  并让正在运行的监控马上重新检查、按新间隔重新倒数。
"""),
    "area": (
        "推送文案 与 识别区域",
        """【提醒条件（符号 + 人数）】
  每档都是「符号 + 人数」：如 [<=] [10] 表示名次 <= 10 时提醒一次。
  可选符号：<=  <  ==  >=  >    （空着按 <= 处理）
  条件不再成立时自动复位，下一轮再满足还会提醒：
    <= 10  -> 名次回到 11 及以上复位
    <  10  -> 名次回到 10 及以上复位
    == 10  -> 名次不等于 10 就复位
    >= 10  -> 名次掉到 9 及以下复位
    >  10  -> 名次掉到 10 及以下复位
  人数填 0 或留空 = 关闭该档；开启的档位人数必须大于 1。
  两档都用 <= / < 时，第一档阈值要大于第二档；用 == / >= / > 时不强制大小。

【两档各自的文案】
  「关键节点文案」里的第一档 / 第二档各有独立标题与内容，
  留空则回落到上面的「推送标题 / 推送内容」。

【推送标题 / 推送内容】
  两档普通提醒共用的模板，支持 {count} 占位符。
  例：「当前排队位置：{count}，请及时确认！」。

【关键节点文案】
  到号（== 1）、进服、0/0 断线三种提醒各自有独立的标题与内容，
  全部支持 {count}，留空则使用默认文案。

【排队区域】
  必填。点「🔲 框选名次」，只框住斜杠前面那个名次数字。
  框窄不框宽：把「队列：」或「/ 13」框进来会识别成 77 之类。

【继续按钮】
  推荐填。框住右下角「继续」两个字，命中即判定已进入服务器。
  这个检测每轮都做，0/0 断开轮也会做。

【坐标相对游戏窗口】
  勾选后窗口移动会自动跟随。用法：先框选拿到绝对坐标，
  再点「按当前窗口换算」转成相对偏移，最后保存。

【间隔（按触发条件命名）】
  > 15 人     人数大于 15 时的检查间隔，默认 15 分钟
  11~15 人    默认 1 分钟
  5~10 人     默认 1 分钟
  1~4 人      默认 1 分钟
  识别失败    截屏/OCR 读不到数字时的重试间隔，默认 1 分钟
  读到 0/0    识别到 0（疑似队列卡死）时的复查间隔，默认 1 分钟（最小 5 秒）

【间隔单位】
  在人数档位输入框的下方，可切换「秒 / 分钟」，切换时上面的数值就地换算。
  config.json 始终以秒保存，分钟支持一位小数（1.5 分钟 = 90 秒）。
  保存时校验：换算后至少 1 秒，「读到 0/0」至少 5 秒，非法输入拒绝保存。
  改完点旁边的「确定」：立即保存并让运行中的监控重新检查队列，
  下次检查倒计时按新间隔重新开始倒数。
"""),
    "log": (
        "底部日志区",
        """【日志文件】
  运行日志同时写入程序目录下的 squad_queue.log，
  界面只显示最近内容，历史请直接看这个文件。

【常见排错】
  识别失败：确认游戏是「无边框窗口化」，独占全屏截不到图；
            再确认框选范围只含数字。
  识别成 77 之类：框太宽，把「队列：」或「/ 13」框进来了，重新框小一点。
  推送失败：日志会写 HTTP 状态码和接口返回的具体原因；
            MeoW 常见是昵称写错（接口仍返回 200，但 data=false）。
  0/0 报警：连续 2 次读到 0 才提醒，属于队列卡死，需手动退回主菜单重排。
  手动修正：填人数后点「确定」，会立即按该值重算间隔并重启倒计时；
            若没反应，确认监控处于「监控中」。

【清空】
  只清空界面显示，不影响日志文件。
"""),
}

MANUAL_HEADER = """================================================================
        《战术小队》排队监控  ·  新手使用说明
================================================================

⚠️ 免责声明：本程序仅通过 Windows 截屏接口读取画面，不修改游戏内存/
文件，不使用任何违规注入。但使用本工具仍需自行承担账号风险，请遵守
所在服务器规则。

（首次启动程序会弹出免责声明，点「是」表示同意并继续，点「否」直接退出。）

----------------------------------------------------------------
这是什么
----------------------------------------------------------------
一个给 Squad 排队玩家用的小工具：
定时截屏识别你的排队名次，人快排到时用手机提醒你。
识别全程在本机完成，不读游戏内存、不注入游戏、不修改游戏文件。

首次使用只需两步：框选排队区域 → 开始监控。
手机推送是可选项，在「推送设置」里配好并点「测试推送」即可。

界面每个功能区右上角都有一个「?」，点开只显示该区的说明；
下面按界面上的分区整理，内容与弹窗完全一致。
"""

MANUAL_FOOTER = """
----------------------------------------------------------------
小彩蛋
----------------------------------------------------------------
双击界面左上角「SQUAD QUEUE WATCHER」标题试试 👀

----------------------------------------------------------------
目录结构
----------------------------------------------------------------
app.py                  图形界面主程序（推荐入口）
squad_queue_watcher.py  核心逻辑 + 命令行入口
config.json             首次运行自动生成（界面里改就行）
启动界面.bat            双击启动图形界面
tools/                  框选/采样等小工具
assets/                 进服界面参考图（SIFT 匹配用）
tests/                  单元测试（pytest）
README.md               更详细的文档
================================================================
"""


INTERVAL_MIN_SECONDS = {"queue_dead_recheck": 5}


def sec_to_unit_text(seconds, unit):
    """秒 -> 显示文本。unit 取 "sec" 或 "min"；分钟保留一位小数。"""
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return ""
    if unit == "min":
        return "%g" % round(seconds / 60.0, 1)
    return str(seconds)


def unit_text_to_sec(text, unit, key=None, label=None):
    """显示文本 -> 秒。非法输入抛 ValueError。

    unit 取 "sec" 或 "min"；分钟允许一位小数（1.5 分钟 = 90 秒）。
    key 用于确定最小秒数（queue_dead_recheck 至少 5 秒，其余至少 1 秒）。
    """
    raw = str(text or "").strip()
    label = label or key or "间隔"
    if not raw:
        raise ValueError("%s 不能为空" % label)
    try:
        value = float(raw)
    except ValueError:
        raise ValueError("%s 必须是数字，当前填的是 %r" % (label, raw))
    if value <= 0:
        raise ValueError("%s 必须大于 0" % label)
    seconds = int(round(value * 60)) if unit == "min" else int(round(value))
    minimum = INTERVAL_MIN_SECONDS.get(key, 1)
    if seconds < minimum:
        raise ValueError("%s 至少 %d 秒，当前换算后是 %d 秒"
                         % (label, minimum, seconds))
    return seconds


def _font(size, weight="normal"):
    return ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()


        self.title("战术小队 · 排队监控")
        self.configure(fg_color=COLOR_BG)
        self.geometry("1180x820")
        # 允许随时拖动改变长宽；最小尺寸在 _fit_window 里按内容算，避免被裁切
        self.resizable(True, True)
        self._fixed_size = (1180, 820)
        self._other_phys = 0
        self._k = 1.0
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
        self.unit_var = ctk.StringVar(value="秒")
        self.unit_hints = []
        self._unit_labels = []        # 所有「秒/分钟」后缀标签（单一注册表）
        self._sec_cache = {}          # 每个间隔字段的精确秒数（避免分钟取整导致往返漂移）
        self._unit_flag = "sec"

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Configure>", self._on_resize)

        self._build_header()
        self._build_status()
        self._build_controls()
        self._build_config()
        self._build_log()

        self._load_config_into_form()

        # 主线程定时器：收事件 + 刷倒计时
        self.after(80, self._drain_events)
        self.after(250, self._tick_countdown)

        core.log("[启动] SquadQueueWatcher v%s" % core.VERSION)
        self._append_log("[界面] 就绪。版本 v%s，配置来自 config.json" % core.VERSION)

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
        """算出最小可用尺寸并给个合适的初始大小；之后用户可自由拖动。"""
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        try:
            from ctypes import wintypes
            rect = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(rect), 0)   # SPI_GETWORKAREA
            work_w = rect.right - rect.left
            work_h = rect.bottom - rect.top
            if work_w <= 200 or work_h <= 200:
                work_w, work_h = screen_w, screen_h
        except Exception:
            work_w, work_h = screen_w, screen_h

        try:
            k = float(ctk.ScalingTracker.get_window_scaling(self) or 1.0)
        except Exception:
            k = 1.0
        if not (0.8 <= k <= 3.0):
            k = 1.0
        self._k = k

        # 先把配置区压到最小，量出「其余内容」要占多少高
        try:
            self.cfg_holder.configure(height=88)
            self.geometry("%dx%d" % (1100, 760))
            self.update_idletasks()
            log_phys = self.log_card.winfo_height() if hasattr(self, "log_card") else 0
            self._other_phys = max(0, self.winfo_reqheight()
                                   - self.cfg_holder.winfo_height())
            # 「除配置区和日志区之外」的固定高度
            self._fixed_phys = max(0, self._other_phys - log_phys)
        except Exception:
            self._other_phys = 0

        # 最小尺寸直接取「内容自身请求的尺寸」（此时配置区已压到最小）
        try:
            min_w_phys = max(880, min(self.winfo_reqwidth() + 12, 1200))
            min_h_phys = max(520, min(self.winfo_reqheight() + 12, 820))
        except Exception:
            min_w_phys, min_h_phys = 1180 * k, 820 * k
        min_u_w = int(min_w_phys / k)
        min_u_h = int(min_h_phys / k)
        try:
            self.minsize(min_u_w, min_u_h)
            self.maxsize(32767, 32767)
        except Exception:
            pass

        # 初始大小：默认 1180x820，但不超出工作区
        # 工作区可能把任务栏算进来，这里再保守留 60px
        limit_w = max(min_w_phys, min(work_w - 16, screen_w - 16))
        limit_h = max(min_h_phys, min(work_h - 60, screen_h - 120))
        u_w = int(min(limit_w, max(700 * k, min_w_phys)) / k)
        u_h = int(min(limit_h, max(820 * k, min_h_phys)) / k)
        u_w = max(min_u_w, u_w)
        u_h = max(min_u_h, u_h)

        try:
            self.geometry("%dx%d" % (u_w, u_h))
            self.update_idletasks()
            self._sync_holder()
            self.update_idletasks()
            self._fixed_size = (u_w, u_h)
            real_w, real_h = self.winfo_width(), self.winfo_height()
            x = max(0, (screen_w - real_w) // 2)
            y = max(0, (work_h - real_h) // 2 + 4)
            self.geometry("+%d+%d" % (x, y))
        except Exception:
            pass

        try:
            core.log("[界面] 初始窗口 %dx%d，最小 %dx%d，工作区 %dx%d"
                     % (self.winfo_width(), self.winfo_height(),
                        min_u_w, min_u_h, work_w, work_h))
            self._append_log("[界面] 可随时拖动窗口改变大小（最小 %dx%d）"
                             % (min_u_w, min_u_h))
        except Exception:
            pass

    def _sync_holder(self):
        """配置区现在是主导伸缩区，这里只需保证它不小于最小高度。"""
        return

    def _on_resize(self, event=None):
        """拖动改变窗口大小时重新分配配置区高度。"""
        if event is not None and getattr(event, "widget", None) is not self:
            return
        if getattr(self, "_resizing", False):
            return
        try:
            self._resizing = True
            self._sync_holder()
        finally:
            self._resizing = False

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

    def _help_button(self, parent, key):
        return ctk.CTkButton(
            parent, text="?", width=26, height=26, corner_radius=13,
            font=_font(12, "bold"), fg_color=COLOR_CARD_2,
            hover_color="#2A3242", text_color=COLOR_MUTED,
            border_width=1, border_color=COLOR_BORDER,
            command=lambda: self._show_help(key),
        )

    def _show_help(self, key):
        """独立可滚动说明窗口；不会改变主窗口尺寸。"""
        title, body = HELP_TEXTS.get(key, ("使用说明", "暂无说明"))
        try:
            win = ctk.CTkToplevel(self)
        except Exception:
            messagebox.showinfo(title, body)
            return
        win.title("使用说明 · " + title)
        win.geometry("680x640")
        win.transient(self)
        win.configure(fg_color=COLOR_BG)

        ctk.CTkLabel(win, text=title, font=_font(16, "bold"),
                     text_color=COLOR_TEXT).pack(anchor="w", padx=20, pady=(18, 8))

        box = ctk.CTkTextbox(
            win, fg_color=COLOR_CARD_2, corner_radius=10, border_width=1,
            border_color=COLOR_BORDER, font=_font(12), text_color=COLOR_TEXT,
            wrap="word",
        )
        box.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        box.insert("1.0", body)
        box.configure(state="disabled")

        ctk.CTkButton(
            win, text="关闭", width=100, height=34, corner_radius=8,
            font=_font(12, "bold"), fg_color=COLOR_CARD_2, hover_color="#2A3242",
            text_color=COLOR_TEXT, border_width=1, border_color=COLOR_BORDER,
            command=lambda: self._close_help(win),
        ).pack(pady=(0, 16))
        win.lift()
        win.focus_force()

    def _close_help(self, win):
        """关闭说明窗口，并在主线程立刻回收 Tk 对象（避免工作线程 GC 到它们）。"""
        try:
            win.destroy()
        except Exception:
            pass
        try:
            import gc
            gc.collect()
        except Exception:
            pass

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
        card.grid_columnconfigure(3, weight=0)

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
        count_row = ctk.CTkFrame(middle, fg_color="transparent")
        count_row.pack(anchor="center")
        self.count_label = ctk.CTkLabel(
            count_row, text="--", font=_font(34, "bold"), text_color=COLOR_TEXT,
        )
        self.count_label.pack(side="left")
        self.manual_marker = ctk.CTkLabel(
            count_row, text="", font=_font(11, "bold"), text_color=COLOR_AMBER,
        )
        self.manual_marker.pack(side="left", padx=(6, 0), pady=(12, 0))
        self.delta_label = ctk.CTkLabel(
            count_row, text="", font=_font(13, "bold"), text_color=COLOR_GREEN,
        )
        self.delta_label.pack(side="left", padx=(8, 0), pady=(6, 0))

        ctk.CTkLabel(
            middle, text="(-1) 代表前进，(+1) 代表被插队",
            font=_font(9), text_color="#5C6478",
        ).pack(anchor="center", pady=(2, 0))

        # 确定按钮在上、输入框在下，整体居中（在人数正下方）
        fix_row = ctk.CTkFrame(middle, fg_color="transparent")
        fix_row.pack(anchor="center", pady=(4, 0))
        # 注意：CTk 的 placeholder 在传了 textvariable 时不会激活，这里不用变量
        self.manual_entry = ctk.CTkEntry(
            fix_row, width=150, height=26,
            corner_radius=8, fg_color=COLOR_CARD_2, border_color=COLOR_BORDER,
            border_width=1, font=_font(11),
            placeholder_text="手动输入排队人数",
            placeholder_text_color="#6B7385",
        )
        self.manual_entry.pack(side="left")
        ctk.CTkButton(
            fix_row, text="确定", width=56, height=26, corner_radius=8,
            font=_font(11, "bold"), fg_color=COLOR_ACCENT, hover_color="#2563EB",
            text_color="#FFFFFF", command=self.apply_manual_count,
        ).pack(side="left", padx=(6, 0))

        # 右：倒计时
        right = ctk.CTkFrame(card, fg_color="transparent")
        right.grid(row=0, column=2, padx=(10, 16), pady=14, sticky="e")
        ctk.CTkLabel(right, text="下次检查倒计时", font=_font(12),
                     text_color=COLOR_MUTED).pack(anchor="e")
        self.countdown_label = ctk.CTkLabel(
            right, text="--:--", font=_font(28, "bold"), text_color=COLOR_MUTED,
        )
        self.countdown_label.pack(anchor="e")

        self._help_button(card, "status").grid(row=0, column=3, padx=(0, 12),
                                              pady=(14, 0), sticky="ne")

    def _build_controls(self):
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(0, 12))

        self.start_btn = ctk.CTkButton(
            bar, text="▶  开始监控", width=120, height=44, corner_radius=12,
            font=_font(13, "bold"), fg_color=COLOR_GREEN, hover_color="#16A34A",
            text_color="#04140A", command=self.start_monitor,
        )
        self.start_btn.pack(side="left")

        self.stop_btn = ctk.CTkButton(
            bar, text="⏸  停止监控", width=100, height=44, corner_radius=12,
            font=_font(13, "bold"), fg_color=COLOR_CARD_2, hover_color="#2A3242",
            text_color=COLOR_TEXT, border_width=1, border_color=COLOR_BORDER,
            command=self.stop_monitor, state="disabled",
        )
        self.stop_btn.pack(side="left", padx=(12, 0))

        self.pick_btn = ctk.CTkButton(
            bar, text="🔲  框选队列", width=120, height=44, corner_radius=12,
            font=_font(13, "bold"), fg_color=COLOR_ACCENT, hover_color="#2563EB",
            text_color="#FFFFFF", command=lambda: self.pick_area("area"),
        )
        self.pick_btn.pack(side="left", padx=(12, 0))

        self.pick_btn2 = ctk.CTkButton(
            bar, text="🔲  框选继续按钮", width=150, height=44, corner_radius=12,
            font=_font(13, "bold"), fg_color=COLOR_CARD_2, hover_color="#2A3242",
            text_color=COLOR_TEXT, border_width=1, border_color=COLOR_BORDER,
            command=lambda: self.pick_area("continue"),
        )
        self.pick_btn2.pack(side="left", padx=(12, 0))

        self.save_btn = ctk.CTkButton(
            bar, text="💾  保存配置", width=100, height=44, corner_radius=12,
            font=_font(13, "bold"), fg_color=COLOR_AMBER, hover_color="#D97706",
            text_color="#1A1200", command=self.save_config,
        )
        self._help_button(bar, "controls").pack(side="right", padx=(0, 10))
        self.save_btn.pack(side="right")

    def _section(self, parent, title, help_key=None):
        card = ctk.CTkFrame(parent, fg_color=COLOR_CARD, corner_radius=16,
                            border_width=1, border_color=COLOR_BORDER)
        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=14, pady=(14, 6))
        ctk.CTkLabel(head, text=title, font=_font(13, "bold"),
                     text_color=COLOR_TEXT).pack(side="left")
        if help_key:
            self._help_button(head, help_key).pack(side="right")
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

    INTERVAL_KEYS = ("interval_default", "interval_stage1", "interval_stage2",
                     "interval_retry", "queue_dead_recheck",
                     "cooldown_zone1", "cooldown_zone2")

    def _build_config(self):
        wrap = ctk.CTkFrame(self, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=16, pady=(0, 12))

        # 配置项变多了，用可滚动区域装；它负责吸收窗口多余高度
        holder = ctk.CTkFrame(wrap, fg_color="transparent", height=350)
        holder.pack(fill="both", expand=True)
        holder.pack_propagate(False)
        self.cfg_holder = holder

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
        push = self._section(wrap, "📱 推送设置", help_key="push")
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

        # ---- 右：推送文案 + 识别区域 ----
        area_card = self._section(wrap, "✍️ 推送文案 与 🎯 识别区域",
                                  help_key="area")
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

        ctk.CTkLabel(
            area_card,
            text="可用变量：{count} (人数)   {delta} (变动)   {direction} (前进/后退)",
            font=_font(10), text_color="#5C6478",
        ).pack(anchor="w", padx=110, pady=(0, 6))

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

        # ---- 第二行：监控策略与提醒（阈值 + 间隔 + 文案，合并在一起）----
        strat = self._section(wrap, "🎯 监控策略与提醒", help_key="strategy")
        strat.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(8, 0))

        unit_row = ctk.CTkFrame(strat, fg_color="transparent")
        unit_row.pack(fill="x", padx=14, pady=(2, 4))
        ctk.CTkLabel(unit_row, text="间隔单位", width=96, anchor="w",
                     font=_font(12), text_color=COLOR_MUTED).pack(side="left")
        ctk.CTkSegmentedButton(
            unit_row, values=["秒", "分钟"], variable=self.unit_var,
            height=28, corner_radius=8,
            font=_font(11), selected_color=COLOR_ACCENT,
            selected_hover_color="#2563EB", unselected_color=COLOR_CARD_2,
            unselected_hover_color="#2A3242", text_color=COLOR_TEXT,
        ).pack(side="left")
        # 统一由变量监听触发：无论鼠标点击还是代码 set，都会走同一套换算
        try:
            self.unit_var.trace_add("write", self._on_unit_var_changed)
        except Exception:
            pass
        ctk.CTkButton(
            unit_row, text="确定", width=56, height=28, corner_radius=8,
            font=_font(12, "bold"), fg_color=COLOR_ACCENT, hover_color="#2563EB",
            text_color="#FFFFFF", command=self.apply_intervals,
        ).pack(side="left", padx=(10, 0))
        ctk.CTkLabel(
            unit_row, text="改完点确定：立即重新检查，倒计时按新间隔重算",
            font=_font(10), text_color="#5C6478",
        ).pack(side="left", padx=(10, 0))

        def unit_hint(parent, text):
            lbl = ctk.CTkLabel(parent, text=text, font=_font(11),
                               text_color=COLOR_MUTED)
            lbl.pack(side="left")
            self.unit_hints.append(lbl)
            return lbl

        def interval_entry(parent, key, width=62):
            var = ctk.StringVar()
            ctk.CTkEntry(parent, textvariable=var, width=width, height=28,
                         corner_radius=8, fg_color=COLOR_CARD_2,
                         border_color=COLOR_BORDER, border_width=1,
                         font=_font(12)).pack(side="left", padx=(2, 4))
            self.vars[key] = var
            return var

        def text_entry(parent, key, width=210):
            var = ctk.StringVar()
            ctk.CTkEntry(parent, textvariable=var, height=28,
                         corner_radius=8, fg_color=COLOR_CARD_2,
                         border_color=COLOR_BORDER, border_width=1,
                         font=_font(11)).pack(side="left", fill="x",
                                              expand=True, padx=(2, 0))
            self.vars[key] = var
            return var

        def op_menu(parent, op_var):
            ctk.CTkOptionMenu(
                parent, values=list(core.ALERT_OPS), variable=op_var,
                width=62, height=28, corner_radius=8, font=_font(12),
                fg_color=COLOR_CARD_2, button_color=COLOR_ACCENT,
                button_hover_color="#2563EB", dropdown_fg_color=COLOR_CARD_2,
            ).pack(side="left", padx=(0, 4))

        # 节点（模式 A）
        self.node_vars = []
        for i, (label, key) in enumerate((("节点 A", "alert_threshold_1"),
                                          ("节点 B", "alert_threshold_2"),
                                          ("节点 C（到号）", "alert_threshold_3")), 1):
            row = ctk.CTkFrame(strat, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=2)
            var = ctk.BooleanVar(value=True)
            self.node_vars.append(var)
            ctk.CTkCheckBox(
                row, text="", variable=var, width=22, checkbox_width=18,
                checkbox_height=18, corner_radius=4, border_width=2,
                fg_color=COLOR_ACCENT, hover_color="#2563EB",
            ).pack(side="left")
            ctk.CTkLabel(row, text=label, width=88, anchor="w",
                         font=_font(11), text_color=COLOR_MUTED).pack(side="left")
            ctk.CTkLabel(row, text="==", font=_font(12, "bold"),
                         text_color=COLOR_MUTED).pack(side="left")
            var2 = ctk.StringVar()
            ctk.CTkEntry(row, textvariable=var2, width=58, height=28,
                         corner_radius=8, fg_color=COLOR_CARD_2,
                         border_color=COLOR_BORDER, border_width=1,
                         font=_font(12)).pack(side="left", padx=(4, 4))
            self.vars[key] = var2
            ctk.CTkLabel(row, text="人时立刻推送（不受冷却限制）",
                         font=_font(10), text_color="#5C6478").pack(side="left")

        self.dyn_var = ctk.BooleanVar(value=True)
        dyn_row = ctk.CTkFrame(strat, fg_color="transparent")
        dyn_row.pack(fill="x", padx=14, pady=(2, 4))
        ctk.CTkCheckBox(
            dyn_row, text="推送时附带排队动态（{direction} {delta} 名）",
            variable=self.dyn_var, font=_font(11), checkbox_width=18,
            checkbox_height=18, corner_radius=4, border_width=2,
            fg_color=COLOR_ACCENT, hover_color="#2563EB",
            text_color=COLOR_MUTED,
        ).pack(side="left")

        ctk.CTkFrame(strat, fg_color=COLOR_BORDER, height=1).pack(
            fill="x", padx=14, pady=6)

        # ---- 区间 / 冷却：三列网格（区间范围 | 检查间隔 | 推送冷却）----
        grid = ctk.CTkFrame(strat, fg_color="transparent")
        grid.pack(fill="x", padx=14, pady=(2, 2))
        for col, weight in ((0, 0), (1, 1), (2, 1)):
            grid.grid_columnconfigure(col, weight=weight)

        # 区间 1 的下限现在是派生值（= 区间 2 上限 + 1），
        # 但仍保留一个隐式变量，方便保存时写进 config 兼容旧逻辑。
        self.vars.setdefault("zone_boundary_m", ctk.StringVar())

        def glabel(parent, text, row, col, bold=False, muted=True):
            lbl = ctk.CTkLabel(
                parent, text=text,
                font=_font(11, "bold") if bold else _font(11),
                text_color=COLOR_MUTED if muted else COLOR_TEXT,
                anchor="w",
            )
            lbl.grid(row=row, column=col, sticky="w", padx=(0, 8), pady=3)
            return lbl

        def gnum(parent, key, row, col, width=58):
            # 同一字段可能出现多次（如“大于 N”和“区间 1 上限”），
            # 必须共用同一个 StringVar，否则其中一个永远是空的。
            var = self.vars.get(key)
            if var is None:
                var = ctk.StringVar()
                self.vars[key] = var
            entry = ctk.CTkEntry(parent, textvariable=var, width=width, height=28,
                                 corner_radius=8, fg_color=COLOR_CARD_2,
                                 border_color=COLOR_BORDER, border_width=1,
                                 font=_font(12))
            entry.grid(row=row, column=col, sticky="w", padx=(0, 2), pady=3)
            return entry

        def gunit(parent, row, col):
            lbl = ctk.CTkLabel(parent, text="秒", width=34, anchor="w",
                               font=_font(11), text_color=COLOR_MUTED)
            lbl.grid(row=row, column=col, sticky="w", padx=(0, 8), pady=3)
            self._unit_labels.append(lbl)
            return lbl

        def inline(parent, text, row, col, colspan=1):
            lbl = ctk.CTkLabel(parent, text=text, font=_font(11),
                               text_color=COLOR_MUTED, anchor="w")
            lbl.grid(row=row, column=col, columnspan=colspan,
                     sticky="w", padx=(0, 6), pady=3)
            return lbl

        # 表头
        glabel(grid, "区间范围", 0, 0, bold=True)
        glabel(grid, "检查间隔", 0, 1, bold=True)
        glabel(grid, "推送冷却", 0, 2, bold=True)

        # 行 1：默认区间
        r = 1
        box = ctk.CTkFrame(grid, fg_color="transparent")
        box.grid(row=r, column=0, sticky="w")
        inline(box, "默认区间 大于", 0, 0)
        gnum(box, "zone_boundary_n", 0, 1, 46)
        inline(box, "人", 0, 2)
        box2 = ctk.CTkFrame(grid, fg_color="transparent")
        box2.grid(row=r, column=1, sticky="w")
        inline(box2, "间隔", 0, 0)
        gnum(box2, "interval_default", 0, 1)
        gunit(box2, 0, 2)
        inline(grid, "无推送", r, 2)

        # 行 2：区间 1（下限由区间 2 上限自动派生）
        r = 2
        box = ctk.CTkFrame(grid, fg_color="transparent")
        box.grid(row=r, column=0, sticky="w")
        inline(box, "区间 1", 0, 0)
        gnum(box, "zone1_low", 0, 1, 46)
        inline(box, "~", 0, 2)
        gnum(box, "zone_boundary_n", 0, 3, 46)
        inline(box, "人", 0, 4)
        box2 = ctk.CTkFrame(grid, fg_color="transparent")
        box2.grid(row=r, column=1, sticky="w")
        inline(box2, "间隔", 0, 0)
        gnum(box2, "interval_stage1", 0, 1)
        gunit(box2, 0, 2)
        box3 = ctk.CTkFrame(grid, fg_color="transparent")
        box3.grid(row=r, column=2, sticky="w")
        inline(box3, "推送冷却", 0, 0)
        gnum(box3, "cooldown_zone1", 0, 1)
        gunit(box3, 0, 2)

        # 行 3：区间 2（上限可编辑，下限固定 2）
        r = 3
        box = ctk.CTkFrame(grid, fg_color="transparent")
        box.grid(row=r, column=0, sticky="w")
        inline(box, "区间 2", 0, 0)
        gnum(box, "zone2_low", 0, 1, 46)
        inline(box, "~", 0, 2)
        gnum(box, "zone2_upper", 0, 3, 46)
        inline(box, "人", 0, 4)
        box2 = ctk.CTkFrame(grid, fg_color="transparent")
        box2.grid(row=r, column=1, sticky="w")
        inline(box2, "间隔", 0, 0)
        gnum(box2, "interval_stage2", 0, 1)
        gunit(box2, 0, 2)
        box3 = ctk.CTkFrame(grid, fg_color="transparent")
        box3.grid(row=r, column=2, sticky="w")
        inline(box3, "推送冷却", 0, 0)
        gnum(box3, "cooldown_zone2", 0, 1)
        gunit(box3, 0, 2)

        # 行 4：最终档（固定 1 人，不可编辑）
        r = 4
        inline(grid, "最终档  等于 1 人", r, 0)
        inline(grid, "立刻推送并停止", r, 1, colspan=2)

        # 行 4.5：进服检测说明
        r = 5
        inline(grid, "进服检测：读到「继续」按钮时，立刻推送并停止。", r, 0,
               colspan=3)

        # 行 6：特殊
        r = 6
        box = ctk.CTkFrame(grid, fg_color="transparent")
        box.grid(row=r, column=0, columnspan=3, sticky="w")
        inline(box, "特殊：识别失败间隔", 0, 0)
        gnum(box, "interval_retry", 0, 1)
        gunit(box, 0, 2)
        inline(box, "，读到0/0复查间隔", 0, 3)
        gnum(box, "queue_dead_recheck", 0, 4)
        gunit(box, 0, 5)

        # ---- 第三行：其余关键节点文案 ----
        node_card = self._section(wrap, "📝 其他节点文案（支持 {count}）",
                                  help_key="area")
        node_card.grid(row=2, column=0, columnspan=2, sticky="nsew",
                       pady=(8, 0))
        node_wrap = ctk.CTkFrame(node_card, fg_color="transparent")
        node_wrap.pack(fill="x", padx=10, pady=(0, 10))
        node_wrap.grid_columnconfigure(0, weight=1, uniform="node")
        node_wrap.grid_columnconfigure(1, weight=1, uniform="node")

        def node_group(parent, row, col, title, tkey, ckey):
            box = ctk.CTkFrame(parent, fg_color="transparent")
            box.grid(row=row, column=col, sticky="nsew", padx=4, pady=4)
            ctk.CTkLabel(box, text=title, font=_font(11, "bold"),
                         text_color=COLOR_MUTED).pack(anchor="w")
            for label, key in (("标题", tkey), ("内容", ckey)):
                row2 = ctk.CTkFrame(box, fg_color="transparent")
                row2.pack(fill="x", pady=2)
                ctk.CTkLabel(row2, text=label, width=34, anchor="w",
                             font=_font(11), text_color=COLOR_MUTED).pack(side="left")
                var = ctk.StringVar()
                ctk.CTkEntry(row2, textvariable=var, height=28,
                             corner_radius=8, fg_color=COLOR_CARD_2,
                             border_color=COLOR_BORDER, border_width=1,
                             font=_font(11)).pack(side="left", fill="x", expand=True)
                self.vars[key] = var

        node_group(node_wrap, 0, 0, "进服提醒",
                   "notify_title_ingame", "notify_content_ingame")
        node_group(node_wrap, 0, 1, "断线提醒（0/0）",
                   "notify_title_dead", "notify_content_dead")

    def _unit_is_minute(self):
        try:
            return self.unit_var.get() == "分钟"
        except Exception:
            return False

    def _sec_to_display(self, seconds):
        """秒 -> 当前单位下的显示文本。"""
        return sec_to_unit_text(seconds, "min" if self._unit_is_minute() else "sec")

    def _display_to_sec(self, text, key):
        """当前单位下的输入 -> 秒；非法输入抛 ValueError。"""
        return unit_text_to_sec(text, "min" if self._unit_is_minute() else "sec",
                                key=key, label=self._FIELD_LABELS.get(key, key))

    def _on_unit_var_changed(self, *_args):
        """unit_var 变化回调（点击 / 代码设置都会触发）。"""
        if getattr(self, "_unit_switching", False):
            return
        try:
            self._unit_switching = True
            self._on_unit_change(self.unit_var.get())
        finally:
            self._unit_switching = False

    def _on_unit_change(self, _value=None):
        """切换单位：数值与标签一起换算，config.json 里仍存秒。"""
        new_unit = "min" if self._unit_is_minute() else "sec"
        prev = getattr(self, "_unit_flag", "sec")

        for key in self.INTERVAL_KEYS:
            if key not in self.vars:
                continue
            raw = str(self.vars[key].get()).strip()
            cached = self._sec_cache.get(key)

            # 只有「用户改过」才重新解析，否则沿用精确秒数，
            # 避免 111 秒 -> 1.9 分 -> 114 秒 这种往返漂移。
            if raw:
                expected = sec_to_unit_text(cached, prev) if cached is not None else None
                if cached is None or raw != expected:
                    try:
                        seconds = int(round(float(raw) * 60)) if prev == "min" \
                            else int(round(float(raw)))
                    except ValueError:
                        seconds = cached
                    if seconds is not None and seconds >= 1:
                        self._sec_cache[key] = seconds

            if self._sec_cache.get(key) is not None:
                self.vars[key].set(sec_to_unit_text(self._sec_cache[key], new_unit))
        suffix = "分钟" if new_unit == "min" else "秒"
        for lbl in getattr(self, "_unit_labels", []):
            try:
                lbl.configure(text=suffix)
            except Exception:
                pass
        # 兼容旧的 unit_hints（若还存在）
        for hint in self.unit_hints:
            try:
                hint.configure(text=suffix)
            except Exception:
                pass
        self._unit_flag = new_unit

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
        card.pack(fill="x", padx=16, pady=(0, 12))
        card.pack_propagate(False)
        card.configure(height=132)      # 适当加高，日志看得见；再多自己滚动
        self.log_card = card

        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(head, text="运行日志", font=_font(13, "bold"),
                     text_color=COLOR_TEXT).pack(side="left")
        ctk.CTkLabel(
            head, text="* 本程序界面及逻辑由 DeepSeek Harness 辅助开发",
            font=_font(9), text_color="#4E5668",
        ).pack(side="left", padx=(10, 0), pady=(3, 0))
        ctk.CTkButton(head, text="清空", width=64, height=26, corner_radius=8,
                      font=_font(11), fg_color=COLOR_CARD_2,
                      hover_color="#2A3242", text_color=COLOR_MUTED,
                      command=self._clear_log).pack(side="right")
        self._help_button(head, "log").pack(side="right", padx=(0, 8))

        self.log_box = ctk.CTkTextbox(
            card, height=64, fg_color="#0D1017", corner_radius=10, border_width=0,
            font=ctk.CTkFont(family="Consolas", size=12),
            text_color="#C9D3E3", wrap="word",
        )
        self.log_box.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.log_box.configure(state="disabled")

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
        try:
            self.op1_var.set(core.normalize_op(cfg.get("alert_op_1")))
            self.op2_var.set(core.normalize_op(cfg.get("alert_op_2")))
            self.op3_var.set(core.normalize_op(cfg.get("alert_op_3")))
        except Exception:
            pass
        try:
            for idx, var in enumerate(getattr(self, "node_vars", [])):
                var.set(bool(cfg.get("node_enable_%d" % (idx + 1), True)))
            if hasattr(self, "dyn_var"):
                self.dyn_var.set(bool(cfg.get("node_attach_dynamics", True)))
        except Exception:
            pass
        for key in ("alert_threshold_1", "alert_threshold_2", "alert_threshold_3",
                    "zone_boundary_n", "zone_boundary_m", "zone2_upper",
                    "zone1_low", "zone2_low",
                    "notify_title_1", "notify_content_1",
                    "notify_title_ingame", "notify_content_ingame",
                    "notify_title_dead", "notify_content_dead",
                    "notify_title_t1", "notify_content_t1",
                    "notify_title_t2", "notify_content_t2"):
            if key in self.vars:
                value = cfg.get(key, "")
                text = "" if value is None else str(value)
                if key in ("zone_boundary_n", "zone_boundary_m") and text in ("", "0"):
                    text = "10" if key == "zone_boundary_n" else "5"
                self.vars[key].set(text)
        self.relative_var.set(bool(cfg.get("relative_area")))
        self.content_box.delete("1.0", "end")
        self.content_box.insert("1.0", str(cfg.get("notify_content", "")))

        for prefix, cfg_key in (("area", "area"), ("continue", "continue_btn_area")):
            values = list(cfg.get(cfg_key) or [0, 0, 0, 0])
            for name, value in zip(("x1", "y1", "x2", "y2"), values):
                self.vars["%s_%s" % (prefix, name)].set(str(int(value)))

        for key in self.INTERVAL_KEYS:
            if key not in self.vars:
                continue
            try:
                seconds = int(cfg.get(key) or 0)
            except (TypeError, ValueError):
                seconds = 0
            self._sec_cache[key] = seconds
            self.vars[key].set(self._sec_to_display(seconds))

        self._refresh_state_ui("stopped")
        if created:
            self._append_log("[配置] 未找到 config.json，已生成默认模板，请先框选坐标")

    _FIELD_LABELS = {
        "area_x1": "排队区域 x1", "area_y1": "排队区域 y1",
        "area_x2": "排队区域 x2", "area_y2": "排队区域 y2",
        "continue_x1": "继续按钮 x1", "continue_y1": "继续按钮 y1",
        "continue_x2": "继续按钮 x2", "continue_y2": "继续按钮 y2",
        "interval_default": "默认间隔",
        "interval_stage1": "第一档间隔", "interval_stage2": "第二档间隔",
        "interval_retry": "识别失败间隔",
        "queue_dead_recheck": "读到 0/0 的复查间隔",
        "alert_threshold_1": "第一档人数",
        "alert_threshold_2": "第二档人数",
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
        # 间隔统一以「秒」存进 config.json；界面上可能按分钟填写
        for key in self.INTERVAL_KEYS:
            if key not in self.vars:
                continue
            raw = str(self.vars[key].get()).strip()
            cached = self._sec_cache.get(key)
            unit = "min" if self._unit_is_minute() else "sec"
            if cached is not None and raw == sec_to_unit_text(cached, unit):
                cfg[key] = cached          # 没改过，保留精确秒数
            else:
                cfg[key] = self._display_to_sec(raw, key)
                self._sec_cache[key] = cfg[key]

        # 提醒阈值：空或 0 表示关闭该档
        def threshold(key, label):
            raw = str(self.vars[key].get()).strip() if key in self.vars else ""
            if raw == "":
                return 0
            try:
                value = int(float(raw))
            except ValueError:
                raise ValueError("%s 必须是整数（0 或留空表示关闭）" % label)
            if value < 0:
                raise ValueError("%s 不能是负数" % label)
            return value

        t1 = threshold("alert_threshold_1", "节点 A 人数")
        t2 = threshold("alert_threshold_2", "节点 B 人数")
        t3 = threshold("alert_threshold_3", "节点 C 人数")
        for label, value in (("节点 A", t1), ("节点 B", t2)):
            if value and value <= 1:
                raise ValueError("%s 人数必须大于 1（填 0 可关闭该节点）" % label)
        if t3 < 0:
            raise ValueError("节点 C 人数不能为负")
        cfg["alert_threshold_1"] = t1
        cfg["alert_threshold_2"] = t2
        cfg["alert_threshold_3"] = t3

        for idx, var in enumerate(self.node_vars):
            cfg["node_enable_%d" % (idx + 1)] = bool(var.get())
        cfg["node_attach_dynamics"] = bool(self.dyn_var.get())

        n = threshold("zone_boundary_n", "区间上界 N")
        m = threshold("zone_boundary_m", "区间下界 M")
        # 四个边界都可编辑；非法/颠倒时自动纠正
        upper2 = threshold("zone2_upper", "区间 2 上限")
        low1 = threshold("zone1_low", "区间 1 下限")
        low2 = threshold("zone2_low", "区间 2 下限")

        if upper2 < 2:
            upper2 = 4
        if low2 < 2:
            low2 = 2
        if low1 < 2:
            low1 = max(3, upper2 + 1)
        if n < 2:
            n = low1 if low1 > low2 else 10
        if upper2 >= n:
            upper2 = max(2, n - 1)
        if low1 > n:
            low1 = max(2, n)
        if low1 <= upper2:
            low1 = min(n, upper2 + 1)
        if low2 > upper2:
            low2 = max(2, upper2)
        # 上界必须大于区间 1 下限，不够就自动抬高，不报错
        if n <= low1:
            n = low1 + 1
        m = low1
        self.vars["zone2_upper"].set(str(upper2))
        self.vars["zone1_low"].set(str(low1))
        self.vars["zone2_low"].set(str(low2))
        self.vars["zone_boundary_n"].set(str(n))
        self.vars["zone_boundary_m"].set(str(m))
        cfg["zone2_upper"] = upper2
        cfg["zone1_low"] = low1
        cfg["zone2_low"] = low2
        cfg["zone_boundary_n"] = n
        cfg["zone_boundary_m"] = m

        # 关键节点文案（支持 {count}）
        for key in ("notify_title_1", "notify_content_1",
                    "notify_title_ingame", "notify_content_ingame",
                    "notify_title_dead", "notify_content_dead",
                    "notify_title_t1", "notify_content_t1",
                    "notify_title_t2", "notify_content_t2",
                    "notify_title_t3", "notify_content_t3"):
            if key in self.vars:
                cfg[key] = str(self.vars[key].get()).strip()

        if require_area and (cfg["area"][2] <= cfg["area"][0]
                             or cfg["area"][3] <= cfg["area"][1]):
            raise ValueError("排队区域的 x2/y2 必须大于 x1/y1（请先框选）")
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

    # ============================================================
    # 线程安全：后台线程一律不许直接碰 Tk
    # ============================================================
    def _ui(self, func, *args, **kwargs):
        """把界面操作切回主线程执行。

        注意：Tk 的 after() 本身不是线程安全的，从工作线程调用可能被吞掉，
        所以跨线程时统一走 events 队列，由主线程的 _drain_events 执行。
        """
        if threading.current_thread() is threading.main_thread():
            try:
                return func(*args, **kwargs)
            except Exception:
                return None
        try:
            self.events.put(("__ui__", (func, args, kwargs)))
        except Exception:
            pass
        return None

    def _msgbox(self, kind, title, message):
        """弹窗统一入口：一定在主线程执行，绝不从工作线程直接弹。"""
        func = getattr(messagebox, kind, messagebox.showinfo)
        self._ui(func, title, message)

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
        if kind == "__ui__":
            func, args, kwargs = payload
            try:
                func(*args, **kwargs)
            except Exception:
                pass
        elif kind == "log":
            self._append_log(payload)
        elif kind == "status":
            if not self.running:
                # 已经停止，迟到的轮询结果不再显示，避免"进服了还在跳数字"
                return
            count = payload.get("count")
            try:
                if payload.get("manual"):
                    self.manual_marker.configure(text="手动", text_color=COLOR_AMBER)
                else:
                    self.manual_marker.configure(text="")
            except Exception:
                pass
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
        elif kind == "dynamics":
            delta = payload.get("delta") or 0
            try:
                if delta == 0:
                    self.delta_label.configure(text="")
                else:
                    # 负数 = 名次变小 = 前进（绿色）；正数 = 被插队（红色）
                    color = COLOR_GREEN if delta < 0 else COLOR_RED
                    self.delta_label.configure(text="(%+d)" % delta,
                                               text_color=color)
            except Exception:
                pass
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
                # 不管是手动停止、到 1 号位还是自动判定进服，一律清空显示
                self.next_at = None
                self.countdown_label.configure(text="--:--", text_color=COLOR_MUTED)
                self.count_label.configure(text="--", text_color=COLOR_MUTED)
                try:
                    self.manual_marker.configure(text="")
                    self.delta_label.configure(text="")
                except Exception:
                    pass
                try:
                    self.manual_entry.delete(0, "end")
                except Exception:
                    pass
                self.start_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                reason = payload.get("reason") or ""
                if reason:
                    self._append_log("[界面] 已停止：%s" % reason)

    def apply_intervals(self):
        """间隔区「确定」：保存新间隔，并让运行中的监控立即重新检查、重启倒计时。"""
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
        unit = "分钟" if self._unit_is_minute() else "秒"
        self._append_log("[界面] 间隔已应用：" + " / ".join(
            "%s=%s%s" % (self._FIELD_LABELS.get(k, k),
                         self.vars[k].get().strip(), unit)
            for k in self.INTERVAL_KEYS if k in self.vars))
        if self.running and self.monitor is not None:
            try:
                self.monitor.update_config(cfg)
                self._append_log("[界面] 已按新间隔立即重新检查，倒计时重启")
                self.state_hint.configure(text="已应用新间隔，正在重新检查…",
                                          text_color=COLOR_GREEN)
            except Exception as exc:
                self._append_log("[界面] 热更新失败：%r" % (exc,))
        else:
            self._toast("间隔已应用")

    def apply_manual_count(self):
        """把输入框里的人数当作一次读数塞给监控线程（下一轮 OCR 会覆盖）。"""
        if not self.running or self.monitor is None:
            messagebox.showinfo("还没开始监控",
                                "请先点「开始监控」，再手动修正人数。")
            return
        raw = str(self.manual_entry.get()).strip()
        status, value = core.parse_position_text(raw)
        if status == core.STATUS_NONE:
            messagebox.showerror(
                "输入有误",
                "请输入 0 或正整数（例如 4）。\n"
                "输入 0 会按「排队已断开」处理。")
            return
        try:
            self.monitor.inject(value)
        except Exception as exc:
            messagebox.showerror("修正失败", "%r" % (exc,))
            return
        self.manual_entry.delete(0, "end")
        try:
            self.manual_entry._activate_placeholder()   # 清空后恢复灰色提示
        except Exception:
            pass
        self.manual_marker.configure(text="手动", text_color=COLOR_AMBER)
        self._append_log("[界面] 已手动修正当前人数为 %d，本轮按修正值处理"
                         % value)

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
        # 先清掉可能残留的旧覆盖层进程，避免叠出多个黑屏窗口
        self._kill_pick_process()
        try:
            self.withdraw()          # 隐藏主窗口，别挡住游戏
        except Exception:
            pass
        self._pick_deadline = time.time() + 180
        threading.Thread(target=self._pick_worker, args=(which,), daemon=True).start()
        self.after(1000, self._pick_watchdog)

    def _kill_pick_process(self):
        proc = getattr(self, "_pick_proc", None)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        self._pick_proc = None

    def _pick_watchdog(self):
        """框选超时兜底：万一覆盖层卡住，强制结束并把主窗口请回来。"""
        if not self.picking:
            return
        if time.time() < getattr(self, "_pick_deadline", 0):
            self.after(1000, self._pick_watchdog)
            return
        self._kill_pick_process()
        self._append_log("[界面] 框选超时，已强制关闭覆盖层")
        self._apply_picked(None, None)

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
            # 用 Popen 自己管生命周期，超时/退出时都能确保覆盖层被回收
            self._pick_proc = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                env=env, cwd=BASE_DIR,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                out, _err = self._pick_proc.communicate(timeout=170)
            except subprocess.TimeoutExpired:
                self._pick_proc.kill()
                out, _err = self._pick_proc.communicate()
                self.events.put(("log", "[界面] 框选超时，已结束覆盖层进程"))
            proc = self._pick_proc
            self._pick_proc = None
            match = re.search(r"\((-?\d+),\s*(-?\d+),\s*(-?\d+),\s*(-?\d+)\)",
                              out or "")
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
        self._kill_pick_process()
        if self.monitor is not None:
            try:
                self.monitor.stop()
            except Exception:
                pass
            time.sleep(0.3)
        self.destroy()


def main():
    # 先声明 DPI 感知，后面 GetDpiForSystem 才能读到真实比例（否则会当成 96）
    core.enable_dpi_awareness()

    # 打包成 exe 后 CTk 的窗口缩放有时读成 1.0，与控件缩放不一致会导致内容被裁。
    # 这里按系统 DPI 把两者设成同一个值，窗口与控件同一口径。
    if getattr(sys, "frozen", False):
        try:
            import ctypes as _ct
            _dpi = _ct.windll.user32.GetDpiForSystem()
            _scale = (_dpi / 96.0) if _dpi else 1.0
            if not (1.0 <= _scale <= 3.0):
                _scale = 1.0
            ctk.set_widget_scaling(_scale)
            ctk.set_window_scaling(_scale)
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

























