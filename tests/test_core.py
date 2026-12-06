# -*- coding: utf-8 -*-
"""核心纯函数的单元测试（Issue 6）。

运行：
    pip install -r requirements-dev.txt
    pytest -q
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import squad_queue_watcher as core  # noqa: E402


# ----------------------------- OCR 文本解析 -----------------------------
@pytest.mark.parametrize("text,expected", [
    ("队列：7/12", 7),
    ("7/12", 7),
    ("7 / 12", 7),
    ("第 7 位 / 共 12", 7),
    ("1O", 10),
    ("O/40", None),
    ("１２", 12),
    ("#9", 9),
    ("列：77/10", 77),
    ("", None),
    ("abc", None),
    ("O", None),
    ("队列：", None),
])
def test_extract_number(text, expected):
    assert core.extract_number(text) == expected


# ----------------------------- 动态间隔 -----------------------------
@pytest.fixture()
def cfg():
    return core.Config(interval_many=900, interval_mid=300,
                       interval_few=120, interval_critical=60,
                       interval_retry=45)


@pytest.mark.parametrize("count,expected", [
    (30, 900), (16, 900), (15, 300), (11, 300),
    (10, 120), (5, 120), (4, 60), (1, 60), (None, 45),
])
def test_next_interval(cfg, count, expected):
    assert core.next_interval(count, cfg) == expected


def test_default_intervals_are_four_tiers():
    """默认配置：>15 人 15 分钟，其余中前段收紧到 1 分钟（v1.0.2）。"""
    c = core.Config()
    assert (c.interval_many, c.interval_mid, c.interval_few,
            c.interval_critical) == (900, 60, 60, 60)


# ----------------------------- 0/0 卡死识别 -----------------------------
DEAD, OK, NONE = core.STATUS_QUEUE_DEAD, core.STATUS_OK, core.STATUS_NONE


@pytest.mark.parametrize("text,status,value", [
    ("0/0", DEAD, 0),
    ("0 / 0", DEAD, 0),
    ("０/０", DEAD, 0),
    ("0", DEAD, 0),
    ("O", NONE, None),          # 纯字母 O 不当数字
    ("O/0", DEAD, 0),
    ("0/12", NONE, None),   # 第 0 位/共 12 人 → 视为误读
    ("10/12", OK, 10),
    ("8", OK, 8),
    ("队列：7/12", OK, 7),
    ("", NONE, None),
    ("识别失败", NONE, None),
])
def test_parse_position_text(text, status, value):
    assert core.parse_position_text(text) == (status, value)


# ----------------------------- 推送文案 -----------------------------
def test_render_notify_template():
    c = core.Config(notify_title="排队 {count} 名",
                    notify_content="现在第 {count} 位")
    assert core.render_notify_template(7, c) == ("排队 7 名", "现在第 7 位")
    assert core.render_notify_template(None, c) == ("排队 -- 名", "现在第 -- 位")


def test_render_default_template():
    title, content = core.render_notify_template(12, core.Config())
    assert title == "战术小队 · 排队提醒"
    assert "12" in content and "{count}" not in content


# ----------------------------- 推送 URL -----------------------------
def test_build_meow_url_encodes_chinese():
    url = core.build_meow_url("标题 A", "内容/测试", nickname="小明")
    assert url.startswith("https://api.chuckfang.com/")
    assert "%E5%B0%8F%E6%98%8E" in url          # 小明
    assert " " not in url


def test_build_bark_url_adds_trailing_slash():
    url = core.build_bark_url("标题", "内容", base="https://api.day.app/KEY")
    assert url.startswith("https://api.day.app/KEY/")
    assert "?group=" in url


def test_build_serverchan_request_switches_to_post_for_long_text():
    method, url, payload = core.build_serverchan_request("t", "短", send_key="SCT1")
    assert method == "GET"
    assert url == "https://sctapi.ftqq.com/SCT1.send"
    assert payload["title"] == "t"

    method2, _, _ = core.build_serverchan_request("t", "长" * 900, send_key="SCT1")
    assert method2 == "POST"


# ----------------------------- 配置校验 -----------------------------
def test_config_from_dict_rejects_bad_types():
    c = core.Config.from_dict({
        "area": ["x", 1, 2, 3],
        "interval_many": "abc",
        "notify_method": "telegram",
        "relative_area": "true",
    })
    assert c.area == (0, 0, 0, 0)
    assert c.interval_many == 900
    assert c.notify_method == "meow"
    assert c.relative_area is True


def test_config_roundtrip_dict():
    c = core.Config(area=(1, 2, 3, 4), meow_nickname="n")
    d = c.to_dict()
    assert d["area"] == [1, 2, 3, 4]
    assert core.Config.from_dict(d).area == (1, 2, 3, 4)


# ----------------------------- Monitor 的配置快照 -----------------------------
def test_monitor_uses_its_own_config_snapshot():
    """Issue 7：Monitor 构造时传快照，运行期不读全局。"""
    events = []
    mon = core.Monitor((0, 0, 10, 10), simulate=[8], no_notify=True,
                       emit=lambda kind, payload: events.append((kind, payload)),
                       config=core.Config(interval_few=7))
    mon.run()
    status = [p for k, p in events if k == "status"]
    assert status and status[0]["interval"] == 7


def test_monitor_rearms_alerts_after_count_rises(monkeypatch):
    """Issue 1：名次回升后再下降，应当重新提醒。"""
    sent = []
    monkeypatch.setattr(core, "notify",
                        lambda title, content, no_notify=False, cfg=None:
                        sent.append(content) or True)
    mon = core.Monitor((0, 0, 10, 10), simulate=[4, 12, 4], no_notify=True,
                       config=core.Config())
    mon.run()
    assert len(sent) == 2, sent



# ----------------------------- Monitor：0/0 报警行为 -----------------------------
def _run(monkeypatch, seq, cfg=None):
    sent = []
    monkeypatch.setattr(
        core, "notify",
        lambda title, content, no_notify=False, cfg=None:
        sent.append((title, content)) or True)
    core.Monitor((0, 0, 10, 10), simulate=seq, no_notify=True,
                 config=cfg or core.Config()).run()
    return sent


def test_dead_alert_after_two_consecutive_reads(monkeypatch):
    sent = _run(monkeypatch, [8, 0, 0, 12])
    titles = [t for t, _ in sent]
    assert sum("排队已断开" in t for t in titles) == 1
    assert any("0/0" in c for _, c in sent if "排队已断开" in _)


def test_single_zero_does_not_alert(monkeypatch):
    sent = _run(monkeypatch, [8, 0, 8])
    assert not [t for t, _ in sent if "排队已断开" in t]


def test_dead_alert_resets_after_recovery(monkeypatch):
    sent = _run(monkeypatch, [0, 0, 12, 0, 0])
    assert sum("排队已断开" in t for t, _ in sent) == 2


def test_dead_recheck_interval_is_short(monkeypatch):
    events = []
    core.Monitor((0, 0, 10, 10), simulate=[0], no_notify=True,
                 emit=lambda k, p: events.append((k, p)),
                 config=core.Config()).run()
    status = [p for k, p in events if k == "status"]
    assert status[0]["dead"] is True
    assert status[0]["interval"] == 60


# ----------------------------- v1.0.2：卡死轮也要查继续按钮 -----------------------------
class _StopLoop(Exception):
    """序列跑完后用它跳出 _loop，避免多跑一轮干扰计数。"""


class _StubDetector(object):
    refs = ["stub"]

    def scores_from(self, kp, des):
        return {"stub": 0}

    def describe(self, gray):
        return None, None


def _drive(monkeypatch, seq, button_hit=False, cfg=None):
    """用假 read_position 驱动 Monitor._loop，记录按钮/SIFT 调用次数。"""
    calls = {"button": 0, "sift": 0}
    events = []
    mon = None

    def fake_read(area):
        if not seq:
            mon.stop_event.set()
            raise _StopLoop()
        return seq.pop(0)

    def fake_button(area, wanted=True, cfg=None):
        calls["button"] += 1
        return button_hit

    def fake_screen(detector, area, count, state):
        calls["sift"] += 1
        return False, "stub"

    monkeypatch.setattr(core, "read_position", fake_read)
    monkeypatch.setattr(core, "inspect_continue_button", fake_button)
    monkeypatch.setattr(core, "inspect_screen", fake_screen)
    monkeypatch.setattr(core, "InGameDetector", lambda *a, **k: _StubDetector())
    monkeypatch.setattr(core.Monitor, "_wait", lambda self, sec: True)

    mon = core.Monitor(
        (0, 0, 10, 10), no_notify=True,
        emit=lambda kind, payload: events.append((kind, payload)),
        config=cfg or core.Config(continue_btn_area=(1, 1, 2, 2)))
    mon.run()
    return mon, calls, events


def test_continue_button_checked_on_none_round(monkeypatch):
    """a) 识别失败（none）轮也要查继续按钮。"""
    mon, calls, _ = _drive(monkeypatch, [(core.STATUS_NONE, None)])
    assert calls["button"] >= 1


def test_continue_button_checked_on_queue_dead_round(monkeypatch):
    """b) 0/0 轮也查继续按钮，命中按已进入服务器处理。"""
    mon, calls, events = _drive(
        monkeypatch, [(core.STATUS_QUEUE_DEAD, 0)], button_hit=True)
    assert calls["button"] >= 1
    reasons = [p.get("reason", "") for k, p in events if k == "state"]
    assert any("已进入服务器" in r for r in reasons), reasons


def test_queue_dead_round_skips_sift_and_baseline(monkeypatch):
    """c) 0/0 轮不调用 inspect_screen、不更新排队基准。"""
    mon, calls, _ = _drive(monkeypatch, [(core.STATUS_QUEUE_DEAD, 0)])
    assert calls["sift"] == 0
    assert mon.state["baseline_kp"] is None
    assert mon.state["baseline_des"] is None


def test_default_mid_and_few_are_60():
    """d) 默认 mid / few 都是 60 秒。"""
    c = core.Config()
    assert c.interval_mid == 60
    assert c.interval_few == 60


# ----------------------------- v1.0.2：手动修正人数 -----------------------------
def _drive_manual(monkeypatch, plan):
    """按剧本驱动 _loop：("read",(status,count)) / ("inject",v) / ("stop",)。"""
    sent, events = [], []
    mon = None
    steps = list(plan)

    def fake_read(area):
        while steps:
            action = steps.pop(0)
            if action[0] == "inject":
                mon.inject(action[1])
                continue
            if action[0] == "stop":
                mon.stop_event.set()
                raise _StopLoop()
            return action[1]
        mon.stop_event.set()
        raise _StopLoop()

    monkeypatch.setattr(core, "notify",
                        lambda t, c, no_notify=False, cfg=None:
                        sent.append((t, c)) or True)
    monkeypatch.setattr(core, "read_position", fake_read)
    monkeypatch.setattr(core, "inspect_continue_button",
                        lambda *a, **k: False)
    monkeypatch.setattr(core, "InGameDetector", lambda *a, **k: _StubDetector())
    monkeypatch.setattr(core.Monitor, "_wait", lambda self, sec: True)

    mon = core.Monitor((0, 0, 10, 10), no_notify=True,
                       emit=lambda k, p: events.append((k, p)),
                       config=core.Config())
    mon.run()
    return mon, sent, [p for k, p in events if k == "status"]


def test_manual_correction_triggers_alert_with_60s_interval(monkeypatch):
    """修正为 4 → 立即按 4 触发 <5 档提醒、间隔 60 秒。"""
    mon, sent, statuses = _drive_manual(
        monkeypatch, [("inject", 4), ("read", (core.STATUS_NONE, None)), ("stop",)])
    assert any("4" in c for _, c in sent), sent
    manual = [s for s in statuses if s.get("manual")]
    assert manual and manual[0]["count"] == 4
    assert manual[0]["interval"] == 60


def test_manual_correction_resets_dead_flag(monkeypatch):
    """修正为 >=1 会重置卡死标志，之后再次 0/0 能重新报警。"""
    mon, sent, statuses = _drive_manual(monkeypatch, [
        ("read", (core.STATUS_QUEUE_DEAD, 0)),
        ("read", (core.STATUS_QUEUE_DEAD, 0)),
        ("inject", 4),
        ("read", (core.STATUS_QUEUE_DEAD, 0)),
        ("read", (core.STATUS_QUEUE_DEAD, 0)),
        ("read", (core.STATUS_QUEUE_DEAD, 0)),
        ("stop",),
    ])
    dead_alerts = [t for t, _ in sent if "排队已断开" in t]
    assert len(dead_alerts) == 2, sent


def test_next_reading_overrides_manual_and_clears_flag(monkeypatch):
    """下一轮 OCR 结果覆盖修正值，manual 标记消失。"""
    mon, sent, statuses = _drive_manual(monkeypatch, [
        ("inject", 4),
        ("read", (core.STATUS_NONE, None)),
        ("read", (core.STATUS_OK, 8)),
        ("stop",),
    ])
    manual = [s for s in statuses if s.get("manual")]
    auto = [s for s in statuses if not s.get("manual") and s.get("count") == 8]
    assert manual and manual[0]["count"] == 4
    assert auto, statuses


# ----------------------------- v1.0.2：秒/分钟换算 -----------------------------
def test_seconds_minutes_roundtrip():
    """90<->1.5、60<->1、900<->15 往返无损。"""
    import app as gui

    for sec, minutes in ((90, "1.5"), (60, "1"), (900, "15")):
        assert gui.sec_to_unit_text(sec, "min") == minutes
        assert gui.unit_text_to_sec(minutes, "min") == sec
        assert gui.sec_to_unit_text(sec, "sec") == str(sec)
        assert gui.unit_text_to_sec(str(sec), "sec") == sec


def test_minutes_input_saves_correct_seconds(tmp_path):
    """按分钟填写保存后，config.json 里的秒数是正确的。"""
    import json
    import app as gui

    seconds = gui.unit_text_to_sec("1.5", "min", key="interval_few")
    cfg = core.Config().to_dict()
    cfg["interval_few"] = seconds
    path = tmp_path / "config.json"
    core.save_config(cfg, str(path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["interval_few"] == 90


def test_unit_switch_keeps_stored_values():
    """切换单位只改显示，不改已存的秒数。"""
    import app as gui

    stored = {"interval_few": 90, "interval_many": 900}
    shown = {k: gui.sec_to_unit_text(v, "min") for k, v in stored.items()}
    back = {k: gui.unit_text_to_sec(v, "min") for k, v in shown.items()}
    assert back == stored


def test_unit_validation_rejects_bad_input():
    import app as gui

    for bad in ("", "abc", "0", "-5"):
        try:
            gui.unit_text_to_sec(bad, "sec")
        except ValueError:
            pass
        else:
            raise AssertionError("应当拒绝：%r" % (bad,))

    # 卡死复查最小 5 秒
    try:
        gui.unit_text_to_sec("1", "sec", key="queue_dead_recheck")
    except ValueError:
        pass
    else:
        raise AssertionError("卡死复查应至少 5 秒")
    assert gui.unit_text_to_sec("5", "sec", key="queue_dead_recheck") == 5
