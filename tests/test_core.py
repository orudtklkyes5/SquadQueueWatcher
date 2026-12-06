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
    """默认配置应当是 15 / 5 / 2 / 1 分钟四档，而不是重复的两档（Issue 2）。"""
    c = core.Config()
    assert (c.interval_many, c.interval_mid, c.interval_few,
            c.interval_critical) == (900, 300, 120, 60)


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
