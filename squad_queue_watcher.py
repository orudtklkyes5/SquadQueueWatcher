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
from datetime import datetime
from urllib.parse import quote

# ============================== 配置区 ==============================
# 所有配置都已抽离到同目录的 config.json。
# 推荐用 app.py 的图形界面修改；也可以直接用记事本编辑 config.json。
# 下面这份 DEFAULT_CONFIG 只是"config.json 不存在时自动生成的模板"。

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

DEFAULT_CONFIG = {
    "notify_method": "meow",          # meow / bark / serverchan / custom
    "meow_nickname": "你的昵称",       # 鸿蒙 MeoW 昵称
    "bark_url": "https://api.day.app/YOUR_BARK_KEY/",   # 苹果 Bark 专属地址
    "serverchan_key": "你的SendKey",   # Server酱 SendKey
    "custom_webhook_url": "",          # 自定义 Webhook（飞书 / 钉钉 / 自建服务）
    "notify_title": "战术小队 · 排队提醒",           # 推送标题模板
    "notify_content": "当前排队位置：{count}，请及时确认！",  # 推送内容模板，{count} 会替换成人数
    "area": [0, 0, 0, 0],              # 排队名次区域
    "continue_btn_area": [0, 0, 0, 0],  # 右下角「继续」按钮区域
    "interval_many": 900,              # 人数 > 15
    "interval_mid": 900,               # 11 ~ 15
    "interval_few": 120,               # 5 ~ 10
    "interval_critical": 60,           # 1 ~ 4
    "interval_retry": 60,              # 识别失败
    "http_timeout": 10,
    "log_file": "squad_queue.log",
    "save_fail_image": False,
    "ingame_min_inliers": 150,
    "ingame_check_on_none_only": False,
    "queue_baseline_min_inliers": 300,
    "queue_none_streak": 2,
    "continue_btn_keywords": ["继续", "繼續", "部署", "开战", "開始"],
    "continue_btn_scale": 3,
}

# ---- 运行期变量：apply_config() 负责从 config.json 填进来 ----
NOTIFY_METHOD = DEFAULT_CONFIG["notify_method"]
MEOW_NICKNAME = DEFAULT_CONFIG["meow_nickname"]
BARK_URL = DEFAULT_CONFIG["bark_url"]
SERVERCHAN_KEY = DEFAULT_CONFIG["serverchan_key"]
CUSTOM_WEBHOOK_URL = DEFAULT_CONFIG["custom_webhook_url"]
NOTIFY_TITLE = DEFAULT_CONFIG["notify_title"]
NOTIFY_CONTENT = DEFAULT_CONFIG["notify_content"]
AREA = (0, 0, 0, 0)
CONTINUE_BTN_AREA = (0, 0, 0, 0)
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


def load_config(path=None):
    """读取 config.json；不存在就自动生成默认模板。

    返回 (配置字典, 是否新建)。
    """
    path = path or CONFIG_FILE
    if not os.path.isfile(path):
        save_config(DEFAULT_CONFIG, path)
        return dict(DEFAULT_CONFIG), True
    # utf-8-sig：兼容 Windows 记事本另存为 UTF-8 带 BOM 的情况
    with open(path, "r", encoding="utf-8-sig") as fp:
        data = json.load(fp)
    if not isinstance(data, dict):
        raise ValueError("config.json 顶层必须是一个 JSON 对象")
    cfg = dict(DEFAULT_CONFIG)
    for key in DEFAULT_CONFIG:
        if key in data:
            cfg[key] = data[key]
    return cfg, False


def save_config(cfg, path=None):
    """把配置写回 config.json（只保留已知字段，避免脏数据）。"""
    path = path or CONFIG_FILE
    data = dict(DEFAULT_CONFIG)
    data.update({k: v for k, v in (cfg or {}).items() if k in DEFAULT_CONFIG})
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    return data


def apply_config(cfg):
    """把配置字典灌进模块级变量，供各函数直接使用。"""
    global NOTIFY_METHOD, MEOW_NICKNAME, BARK_URL, SERVERCHAN_KEY
    global CUSTOM_WEBHOOK_URL, NOTIFY_TITLE, NOTIFY_CONTENT
    global AREA, CONTINUE_BTN_AREA
    global INTERVAL_MANY, INTERVAL_MID, INTERVAL_FEW, INTERVAL_CRITICAL, INTERVAL_RETRY
    global HTTP_TIMEOUT, LOG_FILE, LOG_PATH, SAVE_FAIL_IMAGE
    global INGAME_MIN_INLIERS, INGAME_CHECK_ON_NONE_ONLY
    global QUEUE_BASELINE_MIN_INLIERS, QUEUE_NONE_STREAK
    global CONTINUE_BTN_KEYWORDS, CONTINUE_BTN_SCALE

    cfg = cfg or {}
    method = str(cfg.get("notify_method") or "meow").strip().lower()
    NOTIFY_METHOD = method if method in ("meow", "bark", "serverchan", "custom") else "meow"
    MEOW_NICKNAME = str(cfg.get("meow_nickname") or "").strip() or PLACEHOLDER_NICKNAME
    BARK_URL = str(cfg.get("bark_url") or "").strip() or DEFAULT_CONFIG["bark_url"]
    SERVERCHAN_KEY = str(cfg.get("serverchan_key") or "").strip() or PLACEHOLDER_SERVERCHAN
    CUSTOM_WEBHOOK_URL = str(cfg.get("custom_webhook_url") or "").strip()
    NOTIFY_TITLE = (str(cfg.get("notify_title") or "").strip()
                    or DEFAULT_CONFIG["notify_title"])
    NOTIFY_CONTENT = (str(cfg.get("notify_content") or "").strip()
                      or DEFAULT_CONFIG["notify_content"])

    AREA = _as_tuple4(cfg.get("area"), (0, 0, 0, 0))
    CONTINUE_BTN_AREA = _as_tuple4(cfg.get("continue_btn_area"), (0, 0, 0, 0))

    INTERVAL_MANY = _as_int(cfg.get("interval_many"), 900, 1)
    INTERVAL_MID = _as_int(cfg.get("interval_mid"), 900, 1)
    INTERVAL_FEW = _as_int(cfg.get("interval_few"), 120, 1)
    INTERVAL_CRITICAL = _as_int(cfg.get("interval_critical"), 60, 1)
    INTERVAL_RETRY = _as_int(cfg.get("interval_retry"), 60, 1)

    HTTP_TIMEOUT = _as_int(cfg.get("http_timeout"), 10, 1)
    LOG_FILE = str(cfg.get("log_file") or "squad_queue.log")
    LOG_PATH = os.path.join(BASE_DIR, LOG_FILE)
    SAVE_FAIL_IMAGE = _as_bool(cfg.get("save_fail_image"), False)

    INGAME_MIN_INLIERS = _as_int(cfg.get("ingame_min_inliers"), 150, 1)
    INGAME_CHECK_ON_NONE_ONLY = _as_bool(cfg.get("ingame_check_on_none_only"), False)
    QUEUE_BASELINE_MIN_INLIERS = _as_int(cfg.get("queue_baseline_min_inliers"), 300, 1)
    QUEUE_NONE_STREAK = _as_int(cfg.get("queue_none_streak"), 2, 1)
    CONTINUE_BTN_KEYWORDS = _as_keywords(cfg.get("continue_btn_keywords"),
                                         DEFAULT_CONFIG["continue_btn_keywords"])
    CONTINUE_BTN_SCALE = _as_int(cfg.get("continue_btn_scale"), 3, 1)
    return cfg


def current_config():
    """把当前运行期配置导回字典（供界面保存/展示）。"""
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
    }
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
_sct = None
_ocr_engine = None


def get_screenshotter():
    global _sct
    if _sct is None:
        import mss
        # mss 10.x 起 mss.mss 改名 mss.MSS，老版本没有 MSS，做兼容
        factory = getattr(mss, "MSS", None) or mss.mss
        _sct = factory()
    return _sct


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


def read_position(area):
    """截图 + OCR，返回排队人数整数；识别不出来返回 None。"""
    try:
        image = capture(area)
    except Exception as exc:
        log("截图失败：%r" % (exc,))
        return None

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
        return None

    # 预处理：全角转半角、O/o 当作 0，再取数字
    raw = "".join(t.strip() for t in texts)
    value = extract_number(raw)

    if value is None:
        log("OCR 原始结果：%r —— 没有数字，按识别失败处理" % (raw,))
        if SAVE_FAIL_IMAGE:
            try:
                image.save(os.path.join(BASE_DIR, "ocr_fail.png"))
            except Exception:
                pass
        return None

    log("OCR 原始结果：%r —— 解析为 %d" % (raw, value))
    return value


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


def extract_number(text):
    """从 OCR 文本里取出排队名次。

    规则：
      1. 全角数字/冒号/斜杠先转半角；只有和数字混在一起的 O/o 才当作 0
      2. 如果框里同时有人数比例（如 "7/12"、"队列：7 / 12"），取斜杠前面的名次
      3. 否则取第一段连续数字
    返回 int，取不到返回 None。
    """
    s = unicodedata.normalize("NFKC", text)
    s = _fix_digit_lookalikes(s)

    fraction = re.search(r"(\d+)\s*/\s*(\d+)", s)
    if fraction:
        return int(fraction.group(1))

    match = re.search(r"\d+", s)
    if match:
        return int(match.group(0))
    return None


# ------------------------------------------------------------------
# 间隔策略
# ------------------------------------------------------------------
def next_interval(count):
    """根据当前人数决定下一次检查的间隔（秒）。"""
    if count is None:
        return INTERVAL_RETRY
    if count > 15:
        return INTERVAL_MANY
    if count >= 11:
        return INTERVAL_MID
    if count >= 5:
        return INTERVAL_FEW
    return INTERVAL_CRITICAL


# ------------------------------------------------------------------
# 手机推送（MeoW / Bark / Server酱 / 自定义 Webhook）
# ------------------------------------------------------------------
def _is_blank(value):
    return not value or not value.strip()


def _meow_configured():
    return not _is_blank(MEOW_NICKNAME) and PLACEHOLDER_NICKNAME not in MEOW_NICKNAME


def _bark_configured():
    return not _is_blank(BARK_URL) and PLACEHOLDER_BARK not in BARK_URL


def _serverchan_configured():
    return not _is_blank(SERVERCHAN_KEY) and PLACEHOLDER_SERVERCHAN not in SERVERCHAN_KEY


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


def send_meow(title, content):
    """鸿蒙 MeoW：200 且 JSON 里 data 不为 false 才算成功。"""
    if not _meow_configured():
        log("没填 MeoW 昵称（config.json 的 meow_nickname），本次提醒没有发送。")
        return False

    url = build_meow_url(title, content)
    try:
        import requests
        resp = requests.get(url, timeout=HTTP_TIMEOUT)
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


def send_bark(title, content):
    """苹果 Bark：200 且 JSON 里 code == 200 才算成功。"""
    if not _bark_configured():
        log("没填 Bark 地址（config.json 的 bark_url），本次提醒没有发送。")
        return False

    url = build_bark_url(title, content)
    try:
        import requests
        resp = requests.get(url, timeout=HTTP_TIMEOUT)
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


def send_serverchan(title, content):
    """Server酱：200 且 JSON 里 code == 0 才算成功。"""
    if not _serverchan_configured():
        log("没填 SendKey（config.json 的 serverchan_key），本次提醒没有发送。")
        return False

    method, url, payload = build_serverchan_request(title, content)
    try:
        import requests
        if method == "POST":
            resp = requests.post(url, data=payload, timeout=HTTP_TIMEOUT)
        else:
            resp = requests.get(url, params=payload, timeout=HTTP_TIMEOUT)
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


def send_custom(title, content):
    """自定义 Webhook：POST JSON {"title":..., "content":...}，返回 200 即成功。

    适配飞书 / 钉钉 / 自建服务等自定义机器人，只要对方接受这个 JSON 结构即可。
    """
    url = (CUSTOM_WEBHOOK_URL or "").strip()
    if not url:
        log("没填自定义 Webhook 地址（config.json 的 custom_webhook_url），本次提醒没有发送。")
        return False

    payload = {"title": title, "content": content}
    try:
        import requests
        resp = requests.post(url, json=payload, timeout=HTTP_TIMEOUT)
    except Exception as exc:
        log("发送自定义 Webhook 失败：%r" % (exc,))
        return False

    if resp.status_code != 200:
        log("自定义 Webhook 返回 HTTP %s，发送失败：%s"
            % (resp.status_code, resp.text[:200]))
        return False

    log("自定义 Webhook 提醒已发送：%s" % title)
    return True


def render_notify_template(count):
    """把 push 模板里的 {count} 换成实际人数，返回 (标题, 内容)。"""
    shown = "--" if count is None else str(count)
    title = (NOTIFY_TITLE or DEFAULT_CONFIG["notify_title"]).replace("{count}", shown)
    content = (NOTIFY_CONTENT or DEFAULT_CONFIG["notify_content"]).replace("{count}", shown)
    return title, content


def send_notification(title, content):
    """按 NOTIFY_METHOD 选择推送通道，异常一律吞掉并返回 False。"""
    method = (NOTIFY_METHOD or "meow").strip().lower()
    try:
        if method == "meow":
            return send_meow(title, content)
        if method == "bark":
            return send_bark(title, content)
        if method == "serverchan":
            return send_serverchan(title, content)
        if method == "custom":
            return send_custom(title, content)
    except Exception as exc:
        log("推送出错（%s）：%r" % (method, exc))
        return False

    log("未知的 notify_method：%r，可选 meow / bark / serverchan / custom" % (NOTIFY_METHOD,))
    return False


TEST_TITLE = "测试通知"
TEST_CONTENT = "如果你收到这条消息，说明推送配置成功！"


def send_test_notification():
    """发一条测试推送，结果写进日志。供界面的「测试推送」按钮和 --test-notify 使用。"""
    log("开始发送测试通知（通道：%s）…" % (NOTIFY_METHOD,))
    ok = send_notification(TEST_TITLE, TEST_CONTENT)
    if ok:
        log("测试推送：发送成功")
    else:
        log("测试推送：发送失败（原因见上一条日志）")
    return ok


def notify(title, content, no_notify=False):
    if no_notify:
        log("[--no-notify] 本应发送：%s | %s" % (title, content))
        return True
    return send_notification(title, content)


# ------------------------------------------------------------------
# 右下角按钮检测（优先于截图匹配）
# ------------------------------------------------------------------
def read_continue_button(area):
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
    try:
        from PIL import Image
        img = img.resize((img.width * CONTINUE_BTN_SCALE,
                          img.height * CONTINUE_BTN_SCALE), Image.LANCZOS)
        texts = ocr_once(img)
    except Exception as exc:
        log("右下角按钮 OCR 失败：%r" % (exc,))
        return False, ""

    text = "".join(t.strip() for t in texts)
    for keyword in CONTINUE_BTN_KEYWORDS:
        if keyword in text:
            return True, text
    return False, text


def inspect_continue_button(area, wanted=True):
    """包装一层日志，返回是否命中；识别不到文字时静默返回 False。"""
    if not wanted:
        return False
    hit, text = read_continue_button(area)
    if hit:
        log("右下角按钮识别到：%r" % (text,))
        return True
    if text:
        log("右下角按钮区域文字：%r（未命中 %s）"
            % (text, "/".join(CONTINUE_BTN_KEYWORDS)))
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

    scores = detector.scores_from(kp, des)
    best_name, best = "", 0
    if scores:
        best_name, best = max(scores.items(), key=lambda kv: kv[1])

    if best >= INGAME_MIN_INLIERS:
        return True, ("与参考图 %s 匹配 %d 个特征点（阈值 %d）"
                      % (best_name, best, INGAME_MIN_INLIERS))

    if count is not None:
        # 还在排队：记下这张画面当作"排队基准"，并清空失败计数
        state["baseline_kp"] = kp
        state["baseline_des"] = des
        state["none_streak"] = 0
        return False, "与 %s 匹配 %d 点，未达阈值" % (best_name or "-", best)

    # 读不到数字：累计次数，连续多次且画面和排队基准明显不符 -> 判定进服
    state["none_streak"] += 1
    baseline_des = state.get("baseline_des")
    if baseline_des is not None and state["none_streak"] >= QUEUE_NONE_STREAK:
        base = detector._inliers(kp, des, state["baseline_kp"], baseline_des)
        if base < QUEUE_BASELINE_MIN_INLIERS:
            return True, ("连续 %d 次读不到数字，且与排队基准画面只匹配 %d 点"
                          "（< %d），画面明显不是排队界面"
                          % (state["none_streak"], base, QUEUE_BASELINE_MIN_INLIERS))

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

    放在 threading.Thread 里跑，通过 emit(kind, payload) 把事件抛给界面：
        emit("state",  {"state": "running"/"stopped", "reason": ...})
        emit("status", {"count", "interval", "next_at", "next_label"})
    日志本身由全局 log() 经由 set_event_sink 转发，不需要额外处理。
    """

    def __init__(self, area, simulate=None, no_notify=False, emit=None, stop_event=None):
        self.area = tuple(area)
        self.simulate = list(simulate) if simulate else None
        self.no_notify = no_notify
        self.emit = emit
        self.stop_event = stop_event or threading.Event()
        self.state = {"baseline_kp": None, "baseline_des": None, "none_streak": 0}

    def stop(self):
        self.stop_event.set()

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
            remaining = deadline - time.time()
            if remaining <= 0:
                return True
            time.sleep(min(0.2, remaining))

    def run(self):
        check_area(self.area)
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
            set_event_sink(None)
            log("监控结束。")
            self._event("state", {"state": "stopped", "reason": reason})
        return 0

    def _loop(self):
        area = self.area
        no_notify = self.no_notify
        simulating = self.simulate is not None
        simulate_list = list(self.simulate) if simulating else []

        log("=" * 60)
        log("开始监控排队位置，区域 = %r" % (area,))
        log(">15 人：%s；11~15 人：%s；5~10 人：%s；1~4 人：%s；识别失败：%s"
            % (fmt_interval(INTERVAL_MANY), fmt_interval(INTERVAL_MID),
               fmt_interval(INTERVAL_FEW), fmt_interval(INTERVAL_CRITICAL),
               fmt_interval(INTERVAL_RETRY)))
        log("推送方式：%s" % (NOTIFY_METHOD,))
        log("=" * 60)

        alerted_10 = False   # 第一次 ≤10 提醒
        alerted_5 = False    # 第一次 <5 提醒

        detector = None
        if not simulating:
            try:
                detector = InGameDetector()
            except Exception as exc:
                log("进服检测初始化失败（%r），只保留右下角按钮检测。" % (exc,))
                detector = None
            if detector is not None:
                log("进服检测已启用：参考图 %d 张，阈值 %d 个特征点（%s）"
                    % (len(detector.refs), INGAME_MIN_INLIERS,
                       "只在读不到数字时比对" if INGAME_CHECK_ON_NONE_ONLY else "每轮都比对"))

        continue_area_ok = (CONTINUE_BTN_AREA[2] > CONTINUE_BTN_AREA[0]
                            and CONTINUE_BTN_AREA[3] > CONTINUE_BTN_AREA[1])
        if not simulating:
            if continue_area_ok:
                log("右下角按钮检测已启用：区域 %r，关键字 %s"
                    % (CONTINUE_BTN_AREA, "/".join(CONTINUE_BTN_KEYWORDS)))
            else:
                log("右下角按钮区域没配置好：%r，跳过该检测。" % (CONTINUE_BTN_AREA,))

        while not self.stop_event.is_set():
            if simulating:
                if not simulate_list:
                    log("【模拟】序列已走完，停止。")
                    return "模拟序列结束"
                count = simulate_list.pop(0)
                log("【模拟】读到人数：%s" % ("None" if count is None else count))
            else:
                count = read_position(area)

            interval = next_interval(count)
            shown = "识别失败（None）" if count is None else "%d 人" % count

            # --- 打印当前人数 + 下次检查间隔 ---
            if count == 1:
                log("当前人数：%s  →  到号了，不再等待" % shown)
            else:
                log("当前人数：%s  →  下次检查间隔：%s"
                    % (shown, fmt_interval(interval)))

            self._event("status", {
                "count": count,
                "interval": interval,
                "next_at": time.time() + interval,
                "next_label": fmt_interval(interval),
            })

            # --- 优先进服判断：右下角"继续/部署"按钮 ---
            if continue_area_ok and not simulating:
                if inspect_continue_button(CONTINUE_BTN_AREA):
                    notify("战术小队 · 已进入服务器",
                           "检测到右下角继续按钮，快去部署！",
                           no_notify)
                    log("判定已进入服务器（右下角按钮），脚本自动停止。")
                    return "已进入服务器（右下角按钮）"

            # --- 进服检测 ---
            if detector is not None and (count is None or not INGAME_CHECK_ON_NONE_ONLY):
                try:
                    ingame, detail = inspect_screen(detector, area, count, self.state)
                except Exception as exc:
                    ingame, detail = False, "比对出错：%r" % (exc,)
                log("进服检测：%s" % detail)
                if ingame:
                    notify("战术小队 · 已进入服务器",
                           "检测到已进服画面，请立即部署！",
                           no_notify)
                    log("判定已进入服务器，脚本自动停止。")
                    return "已进入服务器（画面匹配）"

            # --- 提醒判断（每档只触发一次）---
            if count == 1:
                # 已经到 1 了，只发一次严重提醒（不再补发 ≤10 / <5 的普通提醒）
                alerted_10 = True
                alerted_5 = True
                notify("战术小队：轮到你了！",
                       "排队位置已经到 1，请立刻确认进入游戏！",
                       no_notify)
                log("已到 1 号位，脚本自动停止。")
                return "已到 1 号位"
            else:
                # 同一轮只发最紧急的一条：先判 <5（更紧急），命中就不再补发 <=10 那条
                if count is not None and count < 5 and not alerted_5:
                    alerted_5 = True
                    alerted_10 = True
                    title, content = render_notify_template(count)
                    notify(title, content, no_notify)
                elif count is not None and count <= 10 and not alerted_10:
                    alerted_10 = True
                    title, content = render_notify_template(count)
                    notify(title, content, no_notify)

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

