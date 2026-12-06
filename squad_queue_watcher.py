# -*- coding: utf-8 -*-
# Copyright (c) 2026 SquadQueueWatcher Contributors
# SPDX-License-Identifier: MIT
"""
squad_queue_watcher.py —— 《战术小队》排队监控（核心逻辑 + 命令行入口）

工作方式：
    1. 每次截取 AREA 指定的屏幕区域（用 find_area.py 框选得到）
    2. 区域放大 2 倍后交给 rapidocrlite（纯本地 OCR，不联网、不调用任何大模型 API）
    3. 把识别结果里的 O/o 换成 0，提取整数当作排队位置
    4. 按当前人数决定下一次检查的间隔，并通过手机推送提醒
       （MeoW / Bark / Server酱 / 自定义 Webhook，见 config.json 的 notify_method）
    5. 每轮先 OCR 右下角按钮区域，读到"继续/部署/开战"就判定已进入服务器；
       其次再用 SIFT 把整屏画面和 ingame*.jpg 比对；最后还有"连续读不到
       数字且画面明显变了"的兜底规则。任一命中都发提醒并自动停止。

配置：
    全部配置都在同目录的 config.json 里（不再写死在本文件顶部）。
    第一次运行时如果文件不存在，会自动生成一份默认模板。

用法：
    图形界面（推荐）：双击 启动界面.bat，或 python app.py
    命令行：双击 启动监控.bat，或 python squad_queue_watcher.py

调试用参数（日常不需要）：
    --simulate 16,9,4,1   不截图，按给定人数序列模拟走一遍流程
    --no-notify           只打印、不真的发推送
    --area x1 y1 x2 y2    临时覆盖 config.json 里的坐标
"""

import argparse
import ctypes
import json
import os
import re
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

# ============================== 配置区 ==============================
# 所有配置都已抽离到同目录的 config.json。
# 推荐用 app.py 的图形界面修改；也可以直接用记事本编辑 config.json。
# 下面这份 DEFAULT_CONFIG 只是"config.json 不存在时自动生成的模板"。

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION = "1.0.2"
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

@dataclass
class Config(object):
    """运行配置（唯一真源）。load / save / apply / Monitor 都围绕它工作。"""

    notify_method: str = "meow"
    meow_nickname: str = "你的昵称"
    bark_url: str = "https://api.day.app/YOUR_BARK_KEY/"
    serverchan_key: str = "你的SendKey"
    custom_webhook_url: str = ""
    notify_title: str = "战术小队 · 排队提醒"
    notify_content: str = "当前排队位置：{count}，请及时确认！"
    area: tuple = (0, 0, 0, 0)
    continue_btn_area: tuple = (0, 0, 0, 0)
    relative_area: bool = False
    interval_many: int = 900
    interval_mid: int = 60
    interval_few: int = 60
    interval_critical: int = 60
    interval_retry: int = 60
    http_timeout: int = 10
    log_file: str = "squad_queue.log"
    save_fail_image: bool = False
    ingame_min_inliers: int = 150
    ingame_check_on_none_only: bool = True
    queue_baseline_min_inliers: int = 300
    queue_none_streak: int = 2
    continue_btn_keywords: tuple = ("继续", "繼續", "部署", "开战", "開始")
    continue_btn_scale: int = 3
    queue_dead_confirm: int = 2      # 连续几次识别到 0 才报警
    queue_dead_recheck: int = 60     # 疑似 0/0 时的短复查间隔（秒）

    def to_dict(self):
        return {
            "notify_method": self.notify_method,
            "meow_nickname": self.meow_nickname,
            "bark_url": self.bark_url,
            "serverchan_key": self.serverchan_key,
            "custom_webhook_url": self.custom_webhook_url,
            "notify_title": self.notify_title,
            "notify_content": self.notify_content,
            "area": list(self.area),
            "continue_btn_area": list(self.continue_btn_area),
            "relative_area": bool(self.relative_area),
            "interval_many": self.interval_many,
            "interval_mid": self.interval_mid,
            "interval_few": self.interval_few,
            "interval_critical": self.interval_critical,
            "interval_retry": self.interval_retry,
            "http_timeout": self.http_timeout,
            "log_file": self.log_file,
            "save_fail_image": self.save_fail_image,
            "ingame_min_inliers": self.ingame_min_inliers,
            "ingame_check_on_none_only": self.ingame_check_on_none_only,
            "queue_baseline_min_inliers": self.queue_baseline_min_inliers,
            "queue_none_streak": self.queue_none_streak,
            "continue_btn_keywords": list(self.continue_btn_keywords),
            "continue_btn_scale": self.continue_btn_scale,
            "queue_dead_confirm": self.queue_dead_confirm,
            "queue_dead_recheck": self.queue_dead_recheck,
        }

    @classmethod
    def from_dict(cls, data):
        data = data or {}
        base = cls()
        method = str(data.get("notify_method") or base.notify_method).strip().lower()
        return cls(
            notify_method=(method if method in ("meow", "bark", "serverchan", "custom")
                           else "meow"),
            meow_nickname=(str(data.get("meow_nickname") or "").strip()
                           or PLACEHOLDER_NICKNAME),
            bark_url=(str(data.get("bark_url") or "").strip() or base.bark_url),
            serverchan_key=(str(data.get("serverchan_key") or "").strip()
                            or PLACEHOLDER_SERVERCHAN),
            custom_webhook_url=str(data.get("custom_webhook_url") or "").strip(),
            notify_title=(str(data.get("notify_title") or "").strip()
                          or base.notify_title),
            notify_content=(str(data.get("notify_content") or "").strip()
                            or base.notify_content),
            area=_as_tuple4(data.get("area"), base.area),
            continue_btn_area=_as_tuple4(data.get("continue_btn_area"),
                                         base.continue_btn_area),
            relative_area=_as_bool(data.get("relative_area"), False),
            interval_many=_as_int(data.get("interval_many"), 900, 1),
            interval_mid=_as_int(data.get("interval_mid"), 60, 1),
            interval_few=_as_int(data.get("interval_few"), 60, 1),
            interval_critical=_as_int(data.get("interval_critical"), 60, 1),
            interval_retry=_as_int(data.get("interval_retry"), 60, 1),
            http_timeout=_as_int(data.get("http_timeout"), 10, 1),
            log_file=str(data.get("log_file") or "squad_queue.log"),
            save_fail_image=_as_bool(data.get("save_fail_image"), False),
            ingame_min_inliers=_as_int(data.get("ingame_min_inliers"), 150, 1),
            ingame_check_on_none_only=_as_bool(
                data.get("ingame_check_on_none_only"), True),
            queue_baseline_min_inliers=_as_int(
                data.get("queue_baseline_min_inliers"), 300, 1),
            queue_none_streak=_as_int(data.get("queue_none_streak"), 2, 1),
            continue_btn_keywords=_as_keywords(
                data.get("continue_btn_keywords"), base.continue_btn_keywords),
            continue_btn_scale=_as_int(data.get("continue_btn_scale"), 3, 1),
            queue_dead_confirm=_as_int(data.get("queue_dead_confirm"), 2, 1),
            queue_dead_recheck=_as_int(data.get("queue_dead_recheck"), 60, 5),
        )


DEFAULT_CONFIG = Config().to_dict()

# ---- 运行期全局变量（兼容旧调用；Monitor 内部改用线程内 Config 快照）----
NOTIFY_METHOD = DEFAULT_CONFIG["notify_method"]
MEOW_NICKNAME = DEFAULT_CONFIG["meow_nickname"]
BARK_URL = DEFAULT_CONFIG["bark_url"]
SERVERCHAN_KEY = DEFAULT_CONFIG["serverchan_key"]
CUSTOM_WEBHOOK_URL = DEFAULT_CONFIG["custom_webhook_url"]
NOTIFY_TITLE = DEFAULT_CONFIG["notify_title"]
NOTIFY_CONTENT = DEFAULT_CONFIG["notify_content"]
AREA = (0, 0, 0, 0)
CONTINUE_BTN_AREA = (0, 0, 0, 0)
RELATIVE_AREA = DEFAULT_CONFIG["relative_area"]
INTERVAL_MANY = DEFAULT_CONFIG["interval_many"]
INTERVAL_MID = DEFAULT_CONFIG["interval_mid"]
INTERVAL_FEW = DEFAULT_CONFIG["interval_few"]
INTERVAL_CRITICAL = DEFAULT_CONFIG["interval_critical"]
INTERVAL_RETRY = DEFAULT_CONFIG["interval_retry"]
HTTP_TIMEOUT = DEFAULT_CONFIG["http_timeout"]
LOG_FILE = DEFAULT_CONFIG["log_file"]
LOG_PATH = os.path.join(BASE_DIR, LOG_FILE)
SAVE_FAIL_IMAGE = DEFAULT_CONFIG["save_fail_image"]

INGAME_REF_PATTERNS = ("ingame1", "ingame2")
INGAME_REF_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
INGAME_MIN_INLIERS = DEFAULT_CONFIG["ingame_min_inliers"]
INGAME_CHECK_ON_NONE_ONLY = DEFAULT_CONFIG["ingame_check_on_none_only"]
QUEUE_BASELINE_MIN_INLIERS = DEFAULT_CONFIG["queue_baseline_min_inliers"]
QUEUE_NONE_STREAK = DEFAULT_CONFIG["queue_none_streak"]
CONTINUE_BTN_KEYWORDS = tuple(DEFAULT_CONFIG["continue_btn_keywords"])
CONTINUE_BTN_SCALE = DEFAULT_CONFIG["continue_btn_scale"]
QUEUE_DEAD_CONFIRM = DEFAULT_CONFIG["queue_dead_confirm"]
QUEUE_DEAD_RECHECK = DEFAULT_CONFIG["queue_dead_recheck"]

MEOW_API = "https://api.chuckfang.com/{nick}/{title}/{content}"
SERVERCHAN_API = "https://sctapi.ftqq.com/{key}.send"

PLACEHOLDER_NICKNAME = "你的昵称"
PLACEHOLDER_BARK = "YOUR_BARK_KEY"
PLACEHOLDER_SERVERCHAN = "你的SendKey"


def _as_int(value, default, minimum=None):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None and number < minimum:
        return default
    return number


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def _as_tuple4(value, default=(0, 0, 0, 0)):
    try:
        items = [int(x) for x in value][:4]
    except (TypeError, ValueError):
        return tuple(default)
    if len(items) != 4:
        return tuple(default)
    return tuple(items)


def _as_keywords(value, default):
    if isinstance(value, (list, tuple)):
        words = [str(x).strip() for x in value if str(x).strip()]
        if words:
            return tuple(words)
    return tuple(default)


def _as_config(cfg):
    """接受 dict / Config / None，统一转成 Config。"""
    if isinstance(cfg, Config):
        return cfg
    if cfg is None:
        return Config()
    return Config.from_dict(cfg)


def load_config(path=None):
    """读取 config.json；不存在就自动生成默认模板。

    返回 (配置字典, 是否新建)。返回值里的类型都已校验过。
    """
    path = path or CONFIG_FILE
    if not os.path.isfile(path):
        save_config(Config(), path)
        return Config().to_dict(), True
    # utf-8-sig：兼容 Windows 记事本另存为 UTF-8 带 BOM 的情况
    with open(path, "r", encoding="utf-8-sig") as fp:
        data = json.load(fp)
    if not isinstance(data, dict):
        raise ValueError("config.json 顶层必须是一个 JSON 对象")
    return Config.from_dict(data).to_dict(), False


def save_config(cfg, path=None):
    """把配置写回 config.json（只保留已知字段，避免脏数据）。"""
    path = path or CONFIG_FILE
    data = _as_config(cfg).to_dict()
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    return data


def apply_config(cfg):
    """把配置灌进模块级变量（兼容旧调用；Monitor 内部用线程快照）。"""
    global NOTIFY_METHOD, MEOW_NICKNAME, BARK_URL, SERVERCHAN_KEY
    global CUSTOM_WEBHOOK_URL, NOTIFY_TITLE, NOTIFY_CONTENT
    global AREA, CONTINUE_BTN_AREA, RELATIVE_AREA
    global INTERVAL_MANY, INTERVAL_MID, INTERVAL_FEW, INTERVAL_CRITICAL, INTERVAL_RETRY
    global HTTP_TIMEOUT, LOG_FILE, LOG_PATH, SAVE_FAIL_IMAGE
    global INGAME_MIN_INLIERS, INGAME_CHECK_ON_NONE_ONLY
    global QUEUE_BASELINE_MIN_INLIERS, QUEUE_NONE_STREAK
    global CONTINUE_BTN_KEYWORDS, CONTINUE_BTN_SCALE
    global QUEUE_DEAD_CONFIRM, QUEUE_DEAD_RECHECK

    c = _as_config(cfg)
    NOTIFY_METHOD = c.notify_method
    MEOW_NICKNAME = c.meow_nickname
    BARK_URL = c.bark_url
    SERVERCHAN_KEY = c.serverchan_key
    CUSTOM_WEBHOOK_URL = c.custom_webhook_url
    NOTIFY_TITLE = c.notify_title
    NOTIFY_CONTENT = c.notify_content

    AREA = c.area
    CONTINUE_BTN_AREA = c.continue_btn_area
    RELATIVE_AREA = c.relative_area

    INTERVAL_MANY = c.interval_many
    INTERVAL_MID = c.interval_mid
    INTERVAL_FEW = c.interval_few
    INTERVAL_CRITICAL = c.interval_critical
    INTERVAL_RETRY = c.interval_retry

    HTTP_TIMEOUT = c.http_timeout
    LOG_FILE = c.log_file
    LOG_PATH = os.path.join(BASE_DIR, LOG_FILE)
    SAVE_FAIL_IMAGE = c.save_fail_image

    INGAME_MIN_INLIERS = c.ingame_min_inliers
    INGAME_CHECK_ON_NONE_ONLY = c.ingame_check_on_none_only
    QUEUE_BASELINE_MIN_INLIERS = c.queue_baseline_min_inliers
    QUEUE_NONE_STREAK = c.queue_none_streak
    CONTINUE_BTN_KEYWORDS = c.continue_btn_keywords
    CONTINUE_BTN_SCALE = c.continue_btn_scale
    QUEUE_DEAD_CONFIRM = c.queue_dead_confirm
    QUEUE_DEAD_RECHECK = c.queue_dead_recheck
    return c.to_dict()


def current_config():
    """把当前运行期全局配置导回字典（界面保存/展示用）。"""
    return {
        "notify_method": NOTIFY_METHOD,
        "meow_nickname": MEOW_NICKNAME,
        "bark_url": BARK_URL,
        "serverchan_key": SERVERCHAN_KEY,
        "custom_webhook_url": CUSTOM_WEBHOOK_URL,
        "notify_title": NOTIFY_TITLE,
        "notify_content": NOTIFY_CONTENT,
        "area": list(AREA),
        "continue_btn_area": list(CONTINUE_BTN_AREA),
        "relative_area": RELATIVE_AREA,
        "interval_many": INTERVAL_MANY,
        "interval_mid": INTERVAL_MID,
        "interval_few": INTERVAL_FEW,
        "interval_critical": INTERVAL_CRITICAL,
        "interval_retry": INTERVAL_RETRY,
        "http_timeout": HTTP_TIMEOUT,
        "log_file": LOG_FILE,
        "save_fail_image": SAVE_FAIL_IMAGE,
        "ingame_min_inliers": INGAME_MIN_INLIERS,
        "ingame_check_on_none_only": INGAME_CHECK_ON_NONE_ONLY,
        "queue_baseline_min_inliers": QUEUE_BASELINE_MIN_INLIERS,
        "queue_none_streak": QUEUE_NONE_STREAK,
        "continue_btn_keywords": list(CONTINUE_BTN_KEYWORDS),
        "continue_btn_scale": CONTINUE_BTN_SCALE,
        "queue_dead_confirm": QUEUE_DEAD_CONFIRM,
        "queue_dead_recheck": QUEUE_DEAD_RECHECK,
    }


# ---- 线程内配置快照：Monitor 运行期间只读自己的快照，不碰全局 ----
_tls = threading.local()


def active_config():
    """当前线程生效的配置：Monitor 线程用快照，其他线程用全局。"""
    cfg = getattr(_tls, "config", None)
    if cfg is not None:
        return cfg
    return Config.from_dict(current_config())


def snapshot_config(cfg=None):
    """生成配置快照（dict 或 Config 均可）。"""
    if cfg is None:
        return Config.from_dict(current_config())
    return _as_config(cfg)
# ====================================================================


# ------------------------------------------------------------------
# 基础工具
# ------------------------------------------------------------------
_event_sink = None      # GUI 事件回调，由 set_event_sink() 注册


def enable_dpi_awareness():
    """按物理像素工作，保证截图坐标与框选时的坐标一致。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def log(msg):
    """打印到控制台并追加写入日志文件；有 GUI 事件回调时同时推给界面。"""
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fp:
            fp.write(line + "\n")
    except Exception:
        pass
    sink = _event_sink
    if sink is not None:
        try:
            sink("log", line)
        except Exception:
            pass


def set_event_sink(callback):
    """注册事件回调（GUI 用），callback(kind, payload)。"""
    global _event_sink
    _event_sink = callback


def fmt_interval(seconds):
    """把秒数变成好读的文字。"""
    if seconds % 60 == 0:
        minutes = seconds // 60
        return "%d 分钟（%d 秒）" % (minutes, seconds)
    return "%d 秒" % seconds


def _initial_load():
    """模块导入时就把 config.json 读进来；没有就生成模板。"""
    try:
        cfg, created = load_config()
        apply_config(cfg)
        if created:
            print("[配置] 未找到 config.json，已生成默认模板：%s" % CONFIG_FILE)
    except Exception as exc:
        print("[配置] 读取 config.json 失败：%r，暂时使用默认配置" % (exc,))
        apply_config(DEFAULT_CONFIG)


_initial_load()


# ------------------------------------------------------------------
# 截图 + OCR
# ------------------------------------------------------------------
_sct_local = threading.local()
_ocr_engine = None


def get_screenshotter():
    """每个线程持有自己的 mss 实例（mss 实例与创建它的线程绑定）。"""
    sct = getattr(_sct_local, "instance", None)
    if sct is None:
        import mss
        # mss 10.x 起 mss.mss 改名 mss.MSS，老版本没有 MSS，做兼容
        factory = getattr(mss, "MSS", None) or mss.mss
        sct = factory()
        _sct_local.instance = sct
    return sct


def close_screenshotter():
    """释放当前线程的 mss 实例。"""
    sct = getattr(_sct_local, "instance", None)
    if sct is not None:
        try:
            sct.close()
        except Exception:
            pass
        _sct_local.instance = None


def capture(area):
    """截取 (x1, y1, x2, y2) 区域，返回 PIL.Image（RGB）。"""
    from PIL import Image
    x1, y1, x2, y2 = area
    monitor = {"left": int(x1), "top": int(y1),
               "width": int(x2 - x1), "height": int(y2 - y1)}
    shot = get_screenshotter().grab(monitor)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def get_ocr_engine():
    """创建 OCR 引擎（rapidocrlite 的导入名是 rapidocr）。"""
    global _ocr_engine
    if _ocr_engine is not None:
        return _ocr_engine

    # 关掉 rapidocr 加载模型时的 INFO 噪音，只保留警告和错误。
    # 注意：rapidocr 自己会在 import 时把级别设成 INFO，所以要在 import 之后再设一次。
    import logging

    last_err = None
    for module_name, attr in (("rapidocr", "RapidOCR"),
                              ("rapidocr_onnxruntime", "RapidOCR")):
        try:
            module = __import__(module_name, fromlist=[attr])
            logging.getLogger("RapidOCR").setLevel(logging.WARNING)
            engine = getattr(module, attr)()
            _ocr_engine = engine
            log("OCR 引擎已就绪：%s" % module_name)
            return _ocr_engine
        except Exception as exc:  # 换下一个候选包
            last_err = exc

    raise RuntimeError("无法初始化 OCR 引擎，最后一次错误：%r" % (last_err,))


def _texts_from_result(result):
    """兼容 rapidocr 各版本：既可能是 (items, elapse)，也可能是带 .txts 的对象。"""
    texts = []

    # 新版 rapicocr 2.x/3.x：RapidOCROutput，有 .txts / .boxes / .scores
    txts = getattr(result, "txts", None)
    if txts is not None:
        return [str(t) for t in txts]

    # 旧版：(list_of_[box, text, score], elapse)
    if isinstance(result, tuple) and result:
        result = result[0]

    if isinstance(result, dict):
        for key in ("txts", "text", "texts"):
            if key in result:
                value = result[key]
                if isinstance(value, (list, tuple)):
                    return [str(t) for t in value]
                return [str(value)]

    if isinstance(result, (list, tuple)):
        for item in result:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                texts.append(str(item[1]))
            elif isinstance(item, str):
                texts.append(item)
    elif isinstance(result, str):
        texts.append(result)

    return texts


def ocr_once(image):
    """对一张 PIL 图做识别，返回识别到的文字列表。"""
    import numpy as np
    arr = np.array(image)
    engine = get_ocr_engine()
    result = engine(arr)
    return _texts_from_result(result)


STATUS_OK = "ok"
STATUS_NONE = "none"
STATUS_QUEUE_DEAD = "queue_dead"


def read_position(area):
    """截图 + OCR，返回 (status, value)。

    status 取值：
        STATUS_OK          正常名次（>=1），value 为人数
        STATUS_NONE        没识别到数字（截图失败 / 画面无文字）
        STATUS_QUEUE_DEAD  识别到 0（裸 0 或 0/0），疑似队列卡死
    """
    try:
        image = capture(area)
    except Exception as exc:
        log("截图失败：%r" % (exc,))
        return STATUS_NONE, None

    # 预处理：放大 2 倍
    try:
        from PIL import Image
        image = image.resize((image.width * 2, image.height * 2), Image.LANCZOS)
    except Exception as exc:
        log("放大图片失败：%r" % (exc,))

    try:
        texts = ocr_once(image)
    except Exception as exc:
        log("OCR 失败：%r" % (exc,))
        return STATUS_NONE, None

    # 预处理：全角转半角、O/o 当作 0，再取数字
    raw = "".join(t.strip() for t in texts)
    status, value = parse_position_text(raw)

    if status == STATUS_NONE:
        log("OCR 原始结果：%r —— 没有数字，按识别失败处理" % (raw,))
        if SAVE_FAIL_IMAGE:
            try:
                image.save(os.path.join(BASE_DIR, "ocr_fail.png"))
            except Exception:
                pass
        return STATUS_NONE, None

    if status == STATUS_QUEUE_DEAD:
        log("OCR 原始结果：%r —— 解析为 0（疑似 0/0 队列卡死）" % (raw,))
        return STATUS_QUEUE_DEAD, 0

    log("OCR 原始结果：%r —— 解析为 %d" % (raw, value))
    return STATUS_OK, value


def _fix_digit_lookalikes(s):
    """把 O/o 当成 0，但只在其处于数字上下文时才替换。

    这样 "1O" → "10"、"O/40" → "0/40" 能正确还原，
    而 "executor"、"OK" 这类纯字母词里的 o/O 保持原样，不会被误解析成 0。
    """
    out = []
    size = len(s)
    for i, ch in enumerate(s):
        if ch in "Oo":
            left = s[i - 1] if i > 0 else ""
            right = s[i + 1] if i + 1 < size else ""
            if left.isdigit() or right.isdigit() or left == "/" or right == "/":
                out.append("0")
                continue
        out.append(ch)
    return "".join(out)


def parse_position_text(text):
    """把 OCR 文本解析成 (status, value)。

    只有"0/0"和裸"0"算疑似卡死：正常名次从 1 开始，两个 0 说明队列卡死；
    "0/12" 这种（前面 0、总人数非 0）视为 OCR 误读，按识别失败处理。
    """
    s = unicodedata.normalize("NFKC", text or "")
    s = _fix_digit_lookalikes(s)

    fraction = re.search(r"(\d+)\s*/\s*(\d+)", s)
    if fraction:
        value = int(fraction.group(1))
        total = int(fraction.group(2))
        if value == 0 and total == 0:
            return STATUS_QUEUE_DEAD, 0
        if value == 0:
            # 0/12 这类"第 0 位 / 共 12 人"物理上不存在，
            # 多半是 10/12 被 OCR 吞了一位数，按识别失败处理，避免误报
            return STATUS_NONE, None
        return STATUS_OK, value

    match = re.search(r"\d+", s)
    if match:
        value = int(match.group(0))
        if value == 0:
            return STATUS_QUEUE_DEAD, 0
        return STATUS_OK, value
    return STATUS_NONE, None


def extract_number(text):
    """从 OCR 文本里取出排队名次（兼容旧调用）。

    取不到返回 None；0 属于异常值，同样返回 None。
    """
    status, value = parse_position_text(text)
    if status == STATUS_OK:
        return value
    return None


def next_interval(count, cfg=None):
    """根据当前人数决定下一次检查的间隔（秒）。"""
    c = cfg or active_config()
    if count is None:
        return c.interval_retry
    if count > 15:
        return c.interval_many
    if count >= 11:
        return c.interval_mid
    if count >= 5:
        return c.interval_few
    return c.interval_critical


# ------------------------------------------------------------------
# 手机推送（MeoW / Bark / Server酱 / 自定义 Webhook）
# ------------------------------------------------------------------
def _is_blank(value):
    return not value or not value.strip()


def _meow_configured(cfg=None):
    c = cfg or active_config()
    return (not _is_blank(c.meow_nickname)
            and PLACEHOLDER_NICKNAME not in c.meow_nickname)


def _bark_configured(cfg=None):
    c = cfg or active_config()
    return not _is_blank(c.bark_url) and PLACEHOLDER_BARK not in c.bark_url


def _serverchan_configured(cfg=None):
    c = cfg or active_config()
    return (not _is_blank(c.serverchan_key)
            and PLACEHOLDER_SERVERCHAN not in c.serverchan_key)


def _response_json(resp):
    try:
        return resp.json()
    except Exception:
        return None


def build_meow_url(title, content, nickname=None):
    """MeoW：GET https://api.chuckfang.com/{nick}/{title}/{content} （依次为昵称、标题、内容，需 URL 编码）。"""
    nick = nickname if nickname is not None else MEOW_NICKNAME
    return MEOW_API.format(
        nick=quote((nick or "").strip(), safe=""),
        title=quote(title, safe=""),
        content=quote(content, safe=""),
    )


def build_bark_url(title, content, base=None):
    """Bark：GET {BARK_URL}{标题}/{内容}?group=战术小队（结尾自动补斜杠）。"""
    root = (base if base is not None else BARK_URL) or ""
    root = root.strip()
    if not root.endswith("/"):
        root += "/"
    return "%s%s/%s?group=%s" % (
        root,
        quote(title, safe=""),
        quote(content, safe=""),
        quote("战术小队", safe=""),
    )


def build_serverchan_request(title, content, send_key=None):
    """Server酱：返回 (method, url, payload)，内容过长自动改 POST。"""
    key = (send_key if send_key is not None else SERVERCHAN_KEY) or ""
    url = SERVERCHAN_API.format(key=key.strip())
    payload = {"title": title, "desp": content}
    method = "GET" if len(url) + len(title) * 3 + len(content) * 3 < 1600 else "POST"
    return method, url, payload


def send_meow(title, content, cfg=None):
    """鸿蒙 MeoW：200 且 JSON 里 data 不为 false 才算成功。"""
    c = cfg or active_config()
    if not _meow_configured(c):
        log("没填 MeoW 昵称（config.json 的 meow_nickname），本次提醒没有发送。")
        return False

    url = build_meow_url(title, content, c.meow_nickname)
    try:
        import requests
        resp = requests.get(url, timeout=c.http_timeout)
    except Exception as exc:
        log("发送 MeoW 提醒失败：%r" % (exc,))
        return False

    if resp.status_code != 200:
        log("MeoW 返回 HTTP %s，发送失败：%s" % (resp.status_code, resp.text[:200]))
        return False

    # 这个接口参数不对时也返回 HTTP 200，失败信息在 JSON 的 data=false 里
    payload = _response_json(resp)
    if isinstance(payload, dict) and payload.get("data") is False:
        log("MeoW 返回 200 但 data=false：%s" % (payload.get("msg") or "未知原因"))
        return False

    log("MeoW 提醒已发送：%s" % title)
    return True


def send_bark(title, content, cfg=None):
    """苹果 Bark：200 且 JSON 里 code == 200 才算成功。"""
    c = cfg or active_config()
    if not _bark_configured(c):
        log("没填 Bark 地址（config.json 的 bark_url），本次提醒没有发送。")
        return False

    url = build_bark_url(title, content, c.bark_url)
    try:
        import requests
        resp = requests.get(url, timeout=c.http_timeout)
    except Exception as exc:
        log("发送 Bark 提醒失败：%r" % (exc,))
        return False

    if resp.status_code != 200:
        log("Bark 返回 HTTP %s，发送失败：%s" % (resp.status_code, resp.text[:200]))
        return False

    payload = _response_json(resp)
    if isinstance(payload, dict) and payload.get("code") not in (200, "200", None):
        log("Bark 返回 200 但 code=%r：%s"
            % (payload.get("code"), payload.get("message") or "未知原因"))
        return False

    log("Bark 提醒已发送：%s" % title)
    return True


def send_serverchan(title, content, cfg=None):
    """Server酱：200 且 JSON 里 code == 0 才算成功。"""
    c = cfg or active_config()
    if not _serverchan_configured(c):
        log("没填 SendKey（config.json 的 serverchan_key），本次提醒没有发送。")
        return False

    method, url, payload = build_serverchan_request(title, content, c.serverchan_key)
    try:
        import requests
        if method == "POST":
            resp = requests.post(url, data=payload, timeout=c.http_timeout)
        else:
            resp = requests.get(url, params=payload, timeout=c.http_timeout)
    except Exception as exc:
        log("发送 Server酱 提醒失败：%r" % (exc,))
        return False

    if resp.status_code != 200:
        log("Server酱 返回 HTTP %s，发送失败：%s" % (resp.status_code, resp.text[:200]))
        return False

    payload_json = _response_json(resp)
    if isinstance(payload_json, dict) and payload_json.get("code") not in (0, "0", None):
        log("Server酱 返回 200 但 code=%r：%s"
            % (payload_json.get("code"), payload_json.get("message") or "未知原因"))
        return False

    log("Server酱 提醒已发送：%s" % title)
    return True


def send_custom(title, content, cfg=None):
    """自定义 Webhook：POST JSON {"title":..., "content":...}，返回 200 即成功。

    适配飞书 / 钉钉 / 自建服务等自定义机器人，只要对方接受这个 JSON 结构即可。
    """
    c = cfg or active_config()
    url = (c.custom_webhook_url or "").strip()
    if not url:
        log("没填自定义 Webhook 地址（config.json 的 custom_webhook_url），本次提醒没有发送。")
        return False

    payload = {"title": title, "content": content}
    try:
        import requests
        resp = requests.post(url, json=payload, timeout=c.http_timeout)
    except Exception as exc:
        log("发送自定义 Webhook 失败：%r" % (exc,))
        return False

    if resp.status_code != 200:
        log("自定义 Webhook 返回 HTTP %s，发送失败：%s"
            % (resp.status_code, resp.text[:200]))
        return False

    log("自定义 Webhook 提醒已发送：%s" % title)
    return True


def render_notify_template(count, cfg=None):
    """把 push 模板里的 {count} 换成实际人数，返回 (标题, 内容)。"""
    c = cfg or active_config()
    shown = "--" if count is None else str(count)
    title = (c.notify_title or DEFAULT_CONFIG["notify_title"]).replace("{count}", shown)
    content = (c.notify_content or DEFAULT_CONFIG["notify_content"]).replace(
        "{count}", shown)
    return title, content


def send_notification(title, content, cfg=None):
    """按配置里的 notify_method 选择通道，异常一律吞掉并返回 False。"""
    c = cfg or active_config()
    method = (c.notify_method or "meow").strip().lower()
    try:
        if method == "meow":
            return send_meow(title, content, c)
        if method == "bark":
            return send_bark(title, content, c)
        if method == "serverchan":
            return send_serverchan(title, content, c)
        if method == "custom":
            return send_custom(title, content, c)
    except Exception as exc:
        log("推送出错（%s）：%r" % (method, exc))
        return False

    log("未知的 notify_method：%r，可选 meow / bark / serverchan / custom"
        % (c.notify_method,))
    return False


TEST_TITLE = "测试通知"
TEST_CONTENT = "如果你收到这条消息，说明推送配置成功！"


def send_test_notification(cfg=None):
    """发一条测试推送，结果写进日志。供界面「测试推送」按钮和 --test-notify 使用。"""
    c = cfg or active_config()
    log("开始发送测试通知（通道：%s）…" % (c.notify_method,))
    ok = send_notification(TEST_TITLE, TEST_CONTENT, c)
    if ok:
        log("测试推送：发送成功")
    else:
        log("测试推送：发送失败（原因见上一条日志）")
    return ok


def notify(title, content, no_notify=False, cfg=None):
    if no_notify:
        log("[--no-notify] 本应发送：%s | %s" % (title, content))
        return True
    return send_notification(title, content, cfg)


# ------------------------------------------------------------------
# 右下角按钮检测（优先于截图匹配）
# ------------------------------------------------------------------
def read_continue_button(area, cfg=None):
    """OCR 右下角按钮区域。

    返回 (是否命中关键字, 识别到的文字)。
    """
    x1, y1, x2, y2 = area
    if x2 <= x1 or y2 <= y1:
        return False, ""
    try:
        img = capture(area)
    except Exception as exc:
        log("右下角按钮截图失败：%r" % (exc,))
        return False, ""
    c = cfg or active_config()
    try:
        from PIL import Image
        img = img.resize((img.width * c.continue_btn_scale,
                          img.height * c.continue_btn_scale), Image.LANCZOS)
        texts = ocr_once(img)
    except Exception as exc:
        log("右下角按钮 OCR 失败：%r" % (exc,))
        return False, ""

    text = "".join(t.strip() for t in texts)
    for keyword in c.continue_btn_keywords:
        if keyword in text:
            return True, text
    return False, text


def inspect_continue_button(area, wanted=True, cfg=None):
    """包装一层日志，返回是否命中；识别不到文字时静默返回 False。"""
    if not wanted:
        return False
    c = cfg or active_config()
    hit, text = read_continue_button(area, c)
    if hit:
        log("右下角按钮识别到：%r" % (text,))
        return True
    if text:
        log("右下角按钮区域文字：%r（未命中 %s）"
            % (text, "/".join(c.continue_btn_keywords)))
    return False


ASSETS_DIR = os.path.join(BASE_DIR, "assets")
TOOLS_DIR = os.path.join(BASE_DIR, "tools")


def ref_dirs():
    """参考图查找目录：assets/ 优先，其次程序目录（兼容旧结构）。

    每次调用都按当前 BASE_DIR 计算 —— 打包成 exe 后 BASE_DIR 会被改成
    exe 所在目录，若在模块导入时固定成常量，就会一直指向 _internal。
    """
    return (os.path.join(BASE_DIR, "assets"), BASE_DIR)


# ------------------------------------------------------------------
# 进服检测（SIFT/ORB 特征匹配）
# ------------------------------------------------------------------
def find_ref_image(pattern):
    """在 assets/（及程序目录）里找参考图，自动尝试多种后缀，找不到返回 None。"""
    for directory in ref_dirs():
        for ext in INGAME_REF_EXTS:
            path = os.path.join(directory, pattern + ext)
            if os.path.isfile(path):
                return path
    # 后缀大小写、文件名大小写兜底
    for directory in ref_dirs():
        try:
            for name in os.listdir(directory):
                stem, ext = os.path.splitext(name)
                if stem.lower() == pattern.lower() and ext.lower() in INGAME_REF_EXTS:
                    return os.path.join(directory, name)
        except OSError:
            pass
    return None


def imread_gray(path):
    """读灰度图，兼容中文/非 ASCII 路径。

    cv2.imread 在 Windows 下按 ANSI 路径打开文件，路径含中文时必定返回 None，
    所以统一改成「先用 numpy 读字节，再 imdecode」。
    """
    import cv2
    import numpy as np

    try:
        buf = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None
    if buf is None or buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)


class InGameDetector(object):
    """用 SIFT 特征点 + RANSAC 单应性判断当前画面是不是进服后的界面。"""

    def __init__(self):
        import cv2
        self.cv2 = cv2
        self.sift = cv2.SIFT_create(nfeatures=3000)
        self.matcher = cv2.BFMatcher(cv2.NORM_L2)
        self.refs = []          # [(name, kp, des)]
        self.reasons = []

        for pattern in self._reference_names():
            path = find_ref_image(pattern)
            if path is None:
                self.reasons.append("找不到参考图 %s（试过后缀 %s）"
                                    % (pattern, "/".join(INGAME_REF_EXTS)))
                continue
            gray = imread_gray(path)
            if gray is None:
                self.reasons.append("参考图读不出来：%s" % path)
                continue
            kp, des = self.sift.detectAndCompute(gray, None)
            if des is None or len(kp) < 10:
                self.reasons.append("参考图特征点太少：%s" % path)
                continue
            log("进服检测：已加载 %s（%d 个特征点）"
                % (os.path.basename(path), len(kp)))
            self.refs.append((os.path.basename(path), kp, des))

        if not self.refs:
            log("进服检测：目录里没有 ingame*.jpg 参考图，跳过截图匹配；仍可用右下角按钮 OCR 和“数字消失”兜底判断。")

    @property
    def enabled(self):
        return bool(self.refs)

    def _reference_names(self):
        """配置里点名的参考图 + assets/ 里所有 ingame*.jpg/png，自动去重。

        以后要加第三张，直接丢个 ingame3.jpg 进 assets/ 就行，不用改代码。
        """
        names = [p for p in INGAME_REF_PATTERNS]
        seen = {p.lower() for p in names}
        for directory in ref_dirs():
            try:
                for filename in os.listdir(directory):
                    stem, ext = os.path.splitext(filename)
                    low = stem.lower()
                    if (ext.lower() in INGAME_REF_EXTS and low.startswith("ingame")
                            and low not in seen):
                        names.append(stem)
                        seen.add(low)
            except OSError:
                pass
        return names

    def _inliers(self, kp_query, des_query, kp_ref, des_ref):
        if des_query is None or des_ref is None:
            return 0
        try:
            pairs = self.matcher.knnMatch(des_query, des_ref, k=2)
        except Exception:
            return 0
        good = []
        for pair in pairs:
            if len(pair) < 2:
                continue
            m, n = pair
            if m.distance < 0.75 * n.distance:   # Lowe 比值检验
                good.append(m)
        if len(good) < 8:
            return 0
        try:
            import numpy as np
            src = np.float32([kp_query[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
            dst = np.float32([kp_ref[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
            _, mask = self.cv2.findHomography(src, dst, self.cv2.RANSAC, 5.0)
        except Exception:
            return 0
        if mask is None:
            return 0
        return int(mask.sum())

    def scores(self, gray):
        """返回 {参考图名: 内点数}；画面没有特征点时返回空字典。"""
        kp, des = self.describe(gray)
        return self.scores_from(kp, des)

    def describe(self, gray):
        """算一张图的特征点。"""
        return self.sift.detectAndCompute(gray, None)

    def scores_from(self, kp, des):
        """用已算好的特征点跟所有参考图比对，返回 {参考图名: 内点数}。"""
        if des is None:
            return {}
        out = {}
        for name, kp_ref, des_ref in self.refs:
            out[name] = self._inliers(kp, des, kp_ref, des_ref)
        return out


def capture_fullscreen_gray():
    """抓整个屏幕（所有显示器），返回灰度 numpy 数组。"""
    import numpy as np
    from PIL import Image

    sct = get_screenshotter()
    shot = sct.grab(sct.monitors[0])
    image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    return np.array(image.convert("L"))


def window_info_at(x, y):
    """屏幕坐标 (x, y) 处最上层窗口的 (标题, 进程名)；取不到返回 ("", "")。"""
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        root = user32.GetAncestor(hwnd, 2)      # GA_ROOT
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(root, buf, 512)
        title = buf.value

        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
        proc = ""
        handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                pbuf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, pbuf, ctypes.byref(size)):
                    proc = os.path.basename(pbuf.value)
            finally:
                kernel32.CloseHandle(handle)
        return title, proc
    except Exception:
        return "", ""


def window_title_at(x, y):
    return window_info_at(x, y)[0]


def _process_name_of_window(hwnd):
    """返回窗口所属进程名（如 SquadGame.exe），取不到返回空串。"""
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        pass
    return ""


def find_game_window():
    """找《战术小队》的顶层窗口（按进程名 Squad* 匹配），找不到返回 0。"""
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = {"hwnd": 0}

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _param):
            if not user32.IsWindowVisible(hwnd):
                return True
            name = _process_name_of_window(hwnd).lower()
            if name.startswith("squad"):
                found["hwnd"] = hwnd
                return False
            return True

        user32.EnumWindows(_cb, 0)
        return found["hwnd"]
    except Exception:
        return 0


def game_client_origin(hwnd):
    """游戏窗口客户区左上角的屏幕坐标，返回 (x, y)。"""
    if not hwnd:
        return 0, 0
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        pt = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        return int(pt.x), int(pt.y)
    except Exception:
        return 0, 0


def game_window_on_top(area):
    """排队数字那一块当前是不是游戏窗口在最上层（判断有没有被别的窗口挡住）。

    认进程名而不是标题：DeepSeek 窗口标题里也带"战术小队"，只认标题会误判。
    """
    x1, y1, x2, y2 = area
    title, proc = window_info_at((x1 + x2) // 2, (y1 + y2) // 2)
    if not title and not proc:
        return True          # 查不到就别挡着检测
    if proc.lower().startswith("squad"):          # SquadGame.exe / SquadGame-Win64-Shipping.exe
        return True
    return title.strip().lower().startswith("squadgame")


def inspect_screen(detector, area, count, state):
    """比对当前整屏画面，判断是否已经进入服务器。

    state 里保存排队时的基准画面特征点和连续读不到数字的次数。
    返回 (是否进服, 说明文字)。
    """
    # 被别的窗口挡住时不作判断，避免把聊天窗口、控制台误认成进服
    if not game_window_on_top(area):
        state["none_streak"] = state["none_streak"] + 1 if count is None else 0
        return False, "画面被其他窗口挡住，跳过比对"

    try:
        gray = capture_fullscreen_gray()
    except Exception as exc:
        return False, "抓全屏失败：%r" % (exc,)

    try:
        kp, des = detector.describe(gray)
    except Exception as exc:
        return False, "特征提取失败：%r" % (exc,)

    c = active_config()
    scores = detector.scores_from(kp, des)
    best_name, best = "", 0
    if scores:
        best_name, best = max(scores.items(), key=lambda kv: kv[1])

    if best >= c.ingame_min_inliers:
        return True, ("与参考图 %s 匹配 %d 个特征点（阈值 %d）"
                      % (best_name, best, c.ingame_min_inliers))

    if count is not None:
        # 还在排队：记下这张画面当作"排队基准"，并清空失败计数
        state["baseline_kp"] = kp
        state["baseline_des"] = des
        state["none_streak"] = 0
        return False, "与 %s 匹配 %d 点，未达阈值" % (best_name or "-", best)

    # 读不到数字：累计次数，连续多次且画面和排队基准明显不符 -> 判定进服
    state["none_streak"] += 1
    baseline_des = state.get("baseline_des")
    if baseline_des is not None and state["none_streak"] >= c.queue_none_streak:
        base = detector._inliers(kp, des, state["baseline_kp"], baseline_des)
        if base < c.queue_baseline_min_inliers:
            return True, ("连续 %d 次读不到数字，且与排队基准画面只匹配 %d 点"
                          "（< %d），画面明显不是排队界面"
                          % (state["none_streak"], base, c.queue_baseline_min_inliers))

    return False, ("与 %s 匹配 %d 点，未达阈值（连续读不到数字 %d 次）"
                   % (best_name or "-", best, state["none_streak"]))


# ------------------------------------------------------------------
# 主流程
# ------------------------------------------------------------------
def check_area(area):
    x1, y1, x2, y2 = area
    if x2 <= x1 or y2 <= y1:
        raise SystemExit(
            "排队区域坐标还没填好：%r\n"
            "请双击「启动界面.bat」，点「框选排队区域」只框住名次那个数字，保存即可；\n"
            "也可以把坐标写进 config.json 的 \"area\": [x1, y1, x2, y2]，\n"
            "命令行模式下还能用 --area x1 y1 x2 y2 临时指定。" % (area,)
        )


class Monitor(object):
    """后台监控循环。

    构造函数接收一份配置快照（Config），运行期间只读这份快照，
    不依赖模块级全局变量（Issue 7 的迁移第一步）。
    """

    def __init__(self, area, simulate=None, no_notify=False, emit=None,
                 stop_event=None, config=None):
        self.area = tuple(area)
        self.simulate = list(simulate) if simulate else None
        self.no_notify = no_notify
        self.emit = emit
        self.stop_event = stop_event or threading.Event()
        self.config = snapshot_config(config)
        self.state = {"baseline_kp": None, "baseline_des": None, "none_streak": 0}
        # 界面「应用修正」用：把人工读数当作一次轮询结果塞进来
        self._inject_lock = threading.Lock()
        self._pending_value = None
        self._wake = threading.Event()

    def stop(self):
        self.stop_event.set()

    def inject(self, value):
        """手动修正当前人数：作为下一轮读数立即生效（不产生额外副作用）。"""
        with self._inject_lock:
            self._pending_value = int(value)
        self._wake.set()

    def update_config(self, cfg):
        """运行中热更新配置：下一轮立即用新配置重新检查，倒计时随之重启。"""
        with self._inject_lock:
            self.config = snapshot_config(cfg)
        self._wake.set()

    def _take_injection(self):
        with self._inject_lock:
            value = self._pending_value
            self._pending_value = None
        if value is not None:
            self._wake.clear()
        return value

    def _event(self, kind, payload):
        if self.emit is None:
            return
        try:
            self.emit(kind, payload)
        except Exception:
            pass

    def _wait(self, seconds):
        """分段等待，随时可以被打断。返回 False 表示收到停止请求。"""
        deadline = time.time() + max(0, seconds)
        while True:
            if self.stop_event.is_set():
                return False
            if self._wake.is_set():
                # 有手动修正插入，立即进入下一轮
                return True
            remaining = deadline - time.time()
            if remaining <= 0:
                return True
            time.sleep(min(0.2, remaining))

    def _resolve_area(self, area):
        """relative_area 开启时，把"相对游戏窗口"的坐标换算成当前屏幕坐标。"""
        if not self.config.relative_area:
            return area
        hwnd = find_game_window()
        if not hwnd:
            return area
        ox, oy = game_client_origin(hwnd)
        x1, y1, x2, y2 = area
        return (ox + x1, oy + y1, ox + x2, oy + y2)

    def run(self):
        check_area(self.area)
        _tls.config = self.config          # 本线程只读这份快照
        set_event_sink(self._event)
        self._event("state", {"state": "running"})
        reason = "已停止"
        try:
            reason = self._loop()
        except KeyboardInterrupt:
            reason = "收到 Ctrl+C"
        except Exception as exc:
            log("监控线程异常：%r" % (exc,))
            reason = "异常：%r" % (exc,)
        finally:
            close_screenshotter()          # 释放本线程的 mss 实例
            _tls.config = None
            set_event_sink(None)
            log("监控结束。")
            self._event("state", {"state": "stopped", "reason": reason})
        return 0

    def _loop(self):
        cfg = self.config
        no_notify = self.no_notify
        simulating = self.simulate is not None
        simulate_list = list(self.simulate) if simulating else []

        area = self._resolve_area(self.area)
        if cfg.relative_area:
            log("坐标模式：相对游戏窗口（本次换算为 %r）" % (area,))

        log("=" * 60)
        log("开始监控排队位置，区域 = %r" % (area,))
        log(">15 人：%s；11~15 人：%s；5~10 人：%s；1~4 人：%s；识别失败：%s"
            % (fmt_interval(cfg.interval_many), fmt_interval(cfg.interval_mid),
               fmt_interval(cfg.interval_few), fmt_interval(cfg.interval_critical),
               fmt_interval(cfg.interval_retry)))
        log("推送方式：%s" % (cfg.notify_method,))
        log("=" * 60)

        alerted_10 = False      # 第一次 ≤10 提醒
        alerted_5 = False       # 第一次 <5 提醒
        queue_dead_alerted = False   # 0/0 警报只发一次，恢复正常后重置
        dead_streak = 0              # 连续识别到 0 的次数

        detector = None
        if not simulating:
            try:
                detector = InGameDetector()
            except Exception as exc:
                log("进服检测初始化失败（%r），只保留右下角按钮检测。" % (exc,))
                detector = None
            if detector is not None:
                log("进服检测已启用：参考图 %d 张，阈值 %d 个特征点（%s）"
                    % (len(detector.refs), cfg.ingame_min_inliers,
                       "只在读不到数字时比对" if cfg.ingame_check_on_none_only
                       else "每轮都比对"))

        continue_base = cfg.continue_btn_area
        continue_area_ok = (continue_base[2] > continue_base[0]
                            and continue_base[3] > continue_base[1])
        if not simulating:
            if continue_area_ok:
                log("右下角按钮检测已启用：区域 %r，关键字 %s"
                    % (continue_base, "/".join(cfg.continue_btn_keywords)))
            else:
                log("右下角按钮区域没配置好：%r，跳过该检测。" % (continue_base,))

        while not self.stop_event.is_set():
            cfg = self.config          # 支持运行中热更新
            area = self._resolve_area(self.area)
            manual = False
            manual_value = self._take_injection()
            if manual_value is not None:
                manual = True
                if manual_value == 0:
                    status, count = STATUS_QUEUE_DEAD, 0
                else:
                    status, count = STATUS_OK, int(manual_value)
                log("【手动修正】本轮按 %s 处理"
                    % ("0/0" if manual_value == 0 else "%d 人" % manual_value))
            if not manual and simulating:
                if not simulate_list:
                    log("【模拟】序列已走完，停止。")
                    return "模拟序列结束"
                token = simulate_list.pop(0)
                if token is None:
                    status, count = STATUS_NONE, None
                elif int(token) == 0:
                    status, count = STATUS_QUEUE_DEAD, 0
                else:
                    status, count = STATUS_OK, int(token)
                log("【模拟】读到：%s" % ("None" if count is None else count))
            elif not manual:
                status, count = read_position(area)

            # --- 优先进服判断：右下角"继续/部署"按钮（含 0/0 轮，每轮都查）---
            if continue_area_ok and not simulating:
                btn_area = self._resolve_area(continue_base)
                if inspect_continue_button(btn_area, cfg=cfg):
                    notify("战术小队 · 已进入服务器",
                           "检测到右下角继续按钮，快去部署！",
                           no_notify, cfg=cfg)
                    log("判定已进入服务器（右下角按钮），脚本自动停止。")
                    return "已进入服务器（右下角按钮）"

            # === 0/0 队列卡死：优先于一切数值比较单独处理 ===
            if status == STATUS_QUEUE_DEAD:
                dead_streak += 1
                interval = cfg.queue_dead_recheck
                log("当前人数：0/0（疑似卡死，第 %d 次）  →  %s 后复查"
                    % (dead_streak, fmt_interval(interval)))
                self._event("status", {
                    "count": 0,
                    "dead": True,
                    "manual": manual,
                    "interval": interval,
                    "next_at": time.time() + interval,
                    "next_label": fmt_interval(interval),
                })
                if dead_streak >= cfg.queue_dead_confirm and not queue_dead_alerted:
                    queue_dead_alerted = True
                    notify("⚠️ 排队已断开",
                           "检测到排队显示 0/0，队列可能已卡死，"
                           "请切回游戏确认后手动重新排队",
                           no_notify, cfg=cfg)
                    log("连续 %d 次识别到 0，已发送「排队已断开」警报。" % dead_streak)
                # 卡死状态下不做 SIFT、不更新排队基准、不累加 none_streak
                if simulating:
                    log("【模拟】跳过等待 %d 秒" % interval)
                else:
                    if not self._wait(interval):
                        log("收到停止请求，监控结束。")
                        return "手动停止"
                continue

            # 恢复正常数字（>=1）或识别失败：清空卡死计数
            dead_streak = 0
            if status == STATUS_OK and count is not None and count >= 1:
                if queue_dead_alerted:
                    queue_dead_alerted = False
                    log("识别到正常名次 %d，卡死警报标志已重置。" % count)

            interval = next_interval(count, cfg)

            shown = "识别失败（None）" if count is None else "%d 人" % count

            # --- 打印当前人数 + 下次检查间隔 ---
            if count == 1:
                log("当前人数：%s  →  到号了，不再等待" % shown)
            else:
                log("当前人数：%s  →  下次检查间隔：%s"
                    % (shown, fmt_interval(interval)))

            self._event("status", {
                "count": count,
                "manual": manual,
                "interval": interval,
                "next_at": time.time() + interval,
                "next_label": fmt_interval(interval),
            })

            # --- 名次回升后重新武装提醒（Issue 1）---
            if count is not None:
                if count > 10:
                    alerted_10 = False
                if count >= 5:
                    alerted_5 = False

            # --- 进服检测 ---
            if (detector is not None and not manual
                    and (count is None or not cfg.ingame_check_on_none_only)):
                try:
                    ingame, detail = inspect_screen(detector, area, count, self.state)
                except Exception as exc:
                    ingame, detail = False, "比对出错：%r" % (exc,)
                log("进服检测：%s" % detail)
                if ingame:
                    notify("战术小队 · 已进入服务器",
                           "检测到已进服画面，请立即部署！",
                           no_notify, cfg=cfg)
                    log("判定已进入服务器，脚本自动停止。")
                    return "已进入服务器（画面匹配）"

            # --- 提醒判断（每档一次，离开档位后重新武装）---
            if count == 1:
                # 已经到 1 了，只发一次严重提醒（不再补发 ≤10 / <5 的普通提醒）
                alerted_10 = True
                alerted_5 = True
                notify("战术小队：轮到你了！",
                       "排队位置已经到 1，请立刻确认进入游戏！",
                       no_notify, cfg=cfg)
                log("已到 1 号位，脚本自动停止。")
                return "已到 1 号位"
            else:
                # 同一轮只发最紧急的一条：先判 <5，命中就不再补发 <=10 那条
                if count is not None and count < 5 and not alerted_5:
                    alerted_5 = True
                    alerted_10 = True
                    title, content = render_notify_template(count, cfg)
                    notify(title, content, no_notify, cfg=cfg)
                elif count is not None and count <= 10 and not alerted_10:
                    alerted_10 = True
                    title, content = render_notify_template(count, cfg)
                    notify(title, content, no_notify, cfg=cfg)

            if simulating:
                log("【模拟】跳过等待 %d 秒" % interval)
            else:
                if not self._wait(interval):
                    log("收到停止请求，监控结束。")
                    return "手动停止"
        return "手动停止"

def run(area, simulate=None, no_notify=False):
    """命令行兼容入口。"""
    return Monitor(area, simulate=simulate, no_notify=no_notify).run()


def parse_args(argv):
    parser = argparse.ArgumentParser(description="战术小队排队监控（本地 OCR）")
    parser.add_argument("--area", nargs=4, type=int, metavar=("X1", "Y1", "X2", "Y2"),
                        help="临时覆盖配置区 AREA 坐标")
    parser.add_argument("--simulate", default=None,
                        help="模拟人数序列，例如 16,9,4,1 或 16,None,3")
    parser.add_argument("--no-notify", action="store_true",
                        help="只打印提醒内容，不真的发推送")
    parser.add_argument("--test-notify", action="store_true",
                        help="只发一条测试推送然后退出，用来检查配置")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    enable_dpi_awareness()

    if args.test_notify:
        return 0 if send_test_notification() else 1

    area = tuple(args.area) if args.area else AREA

    simulate = None
    if args.simulate:
        simulate = []
        for part in args.simulate.split(","):
            part = part.strip()
            if not part:
                continue
            simulate.append(None if part.lower() in ("none", "null", "-") else int(part))

    return run(area, simulate=simulate, no_notify=args.no_notify)


if __name__ == "__main__":
    sys.exit(main())


# --------------------------------------------------
#  Developed with ❤️ by 李二牛 (Li Erniu)
# --------------------------------------------------

