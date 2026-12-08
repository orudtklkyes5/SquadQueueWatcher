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


# ----------------------------- 动态阶梯（v1.0.4）-----------------------------
@pytest.fixture()
def cfg():
    return core.Config(interval_default=900, interval_stage1=180,
                       interval_stage2=60, interval_retry=45,
                       alert_threshold_1=10, alert_threshold_2=5,
                       alert_op_1="<=", alert_op_2="<=")


def test_default_intervals_are_900_180_60():
    c = core.Config()
    assert (c.interval_default, c.interval_stage1, c.interval_stage2) == (900, 180, 60)


def test_old_config_migrates_intervals():
    """老 config（many/mid/few/critical）要能映射到新三档。"""
    c = core.Config.from_dict({
        "interval_many": 1200, "interval_mid": 240,
        "interval_few": 90, "interval_critical": 30,
    })
    assert c.interval_default == 1200
    assert c.interval_stage1 == 240
    assert c.interval_stage2 == 90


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
        "interval_default": "abc",
        "notify_method": "telegram",
        "relative_area": "true",
    })
    assert c.area == (0, 0, 0, 0)
    assert c.interval_default == 900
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
                       config=core.Config(interval_stage1=7,
                                          alert_threshold_1=20,
                                          alert_threshold_2=5))
    mon.run()
    status = [p for k, p in events if k == "status"]
    assert status and status[0]["interval"] == 7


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


# ----------------------------- v1.0.3：进服兜底 -----------------------------
class _FallbackDetector(object):
    refs = ["ref"]

    def __init__(self, base_inliers=0):
        self.base_inliers = base_inliers

    def describe(self, gray):
        return "kp", "des"

    def scores_from(self, kp, des):
        return {"ref": 0}

    def _inliers(self, kp, des, base_kp, base_des):
        return self.base_inliers


def _fallback_env(monkeypatch, cfg):
    monkeypatch.setattr(core, "active_config", lambda: cfg)
    monkeypatch.setattr(core, "game_window_on_top", lambda area: True)
    monkeypatch.setattr(core, "capture_fullscreen_gray", lambda: "gray")


def test_none_streak_declares_ingame_without_baseline(monkeypatch):
    """没有排队基准时，连续 N 次读不到数字也要判进服（v1.0.3 兜底）。"""
    cfg = core.Config(none_ingame_streak=5)
    _fallback_env(monkeypatch, cfg)
    det = _FallbackDetector()
    state = {"baseline_kp": None, "baseline_des": None, "none_streak": 0}

    results = [core.inspect_screen(det, (0, 0, 1, 1), None, state)[0]
               for _ in range(4)]
    assert results == [False] * 4, results

    ingame, detail = core.inspect_screen(det, (0, 0, 1, 1), None, state)
    assert ingame is True, detail
    assert "连续 5 次" in detail


def test_none_streak_keeps_waiting_when_baseline_still_matches(monkeypatch):
    """画面仍和排队基准一致时，读不到数字也不能误判进服。"""
    cfg = core.Config(none_ingame_streak=5, queue_none_streak=2,
                      queue_baseline_min_inliers=300)
    _fallback_env(monkeypatch, cfg)
    det = _FallbackDetector(base_inliers=800)     # 与基准高度相似
    state = {"baseline_kp": "kp", "baseline_des": "des", "none_streak": 0}

    for _ in range(6):
        ingame, _detail = core.inspect_screen(det, (0, 0, 1, 1), None, state)
        assert ingame is False


def test_baseline_mismatch_declares_ingame_quickly(monkeypatch):
    cfg = core.Config(none_ingame_streak=5, queue_none_streak=2,
                      queue_baseline_min_inliers=300)
    _fallback_env(monkeypatch, cfg)
    det = _FallbackDetector(base_inliers=10)      # 与基准完全不同
    state = {"baseline_kp": "kp", "baseline_des": "des", "none_streak": 0}

    first = core.inspect_screen(det, (0, 0, 1, 1), None, state)
    second = core.inspect_screen(det, (0, 0, 1, 1), None, state)
    assert first[0] is False
    assert second[0] is True


def test_none_ingame_streak_default_and_floor():
    assert core.Config().none_ingame_streak == 5
    assert core.Config.from_dict({"none_ingame_streak": 1}).none_ingame_streak == 5


# ----------------------------- v1.0.6：节点触发 + 区间轮询 -----------------------------
class _StopLoop(Exception):
    pass


def _run_monitor(monkeypatch, seq, cfg):
    sent = []
    mon = None

    def fake_read(area):
        if not seq:
            mon.stop_event.set()
            raise _StopLoop()
        return seq.pop(0)

    monkeypatch.setattr(core, "notify",
                        lambda t, c, no_notify=False, cfg=None:
                        sent.append((t, c)) or True)
    monkeypatch.setattr(core, "read_position", fake_read)
    monkeypatch.setattr(core, "inspect_continue_button", lambda *a, **k: False)
    monkeypatch.setattr(core, "InGameDetector", lambda *a, **k: _StubDetector())
    monkeypatch.setattr(core.Monitor, "_wait", lambda self, sec: True)

    mon = core.Monitor((0, 0, 10, 10), no_notify=True, config=cfg)
    mon.run()
    return sent


def _base_cfg(**kw):
    base = dict(alert_threshold_1=10, alert_threshold_2=5, alert_threshold_3=1,
                node_enable_1=True, node_enable_2=True, node_enable_3=True,
                node_attach_dynamics=True,
                zone_boundary_n=10, zone_boundary_m=5,
                interval_default=900, interval_stage1=180, interval_stage2=60,
                interval_retry=45, cooldown_zone1=300, cooldown_zone2=120,
                notify_title_t1="节点A {count}", notify_content_t1="节点A {count}",
                notify_title_t2="节点B {count}", notify_content_t2="节点B {count}",
                notify_title_1="到号 {count}", notify_content_1="到号 {count}",
                notify_title="区间 {count}", notify_content="区间 {count}")
    base.update(kw)
    return core.Config(**base)


@pytest.mark.parametrize("count,expected", [
    (20, ("default", 900)),
    (11, ("default", 900)),
    (10, ("zone1", 180)),
    (5, ("zone1", 180)),
    (4, ("zone2", 60)),
    (2, ("zone2", 60)),
    (1, ("final", 60)),
    (None, ("retry", 45)),
])
def test_zone_for_count(count, expected):
    assert core.zone_for_count(count, _base_cfg()) == expected


def test_zone_for_count_custom_boundaries():
    c = _base_cfg(zone_boundary_n=8, zone2_upper=2,
                  zone1_low=3, zone2_low=2)
    assert core.zone_for_count(9, c) == ("default", 900)
    assert core.zone_for_count(8, c) == ("zone1", 180)
    assert core.zone_for_count(3, c) == ("zone1", 180)
    assert core.zone_for_count(2, c) == ("zone2", 60)


def test_node_push_at_exact_count(monkeypatch):
    sent = _run_monitor(monkeypatch, [(core.STATUS_OK, 11),
                                      (core.STATUS_OK, 10)], _base_cfg())
    titles = [t for t, _c in sent]
    assert any(t.startswith("节点A") for t in titles), titles


def test_node_push_only_once_while_staying(monkeypatch):
    sent = _run_monitor(monkeypatch, [(core.STATUS_OK, 10),
                                      (core.STATUS_OK, 10),
                                      (core.STATUS_OK, 10)], _base_cfg())
    assert len([t for t, _c in sent if t.startswith("节点A")]) == 1, sent


def test_final_node_stops_monitor(monkeypatch):
    sent = _run_monitor(monkeypatch, [(core.STATUS_OK, 3),
                                      (core.STATUS_OK, 1)], _base_cfg())
    assert any(t.startswith("到号") for t, _c in sent), sent


def test_zone_push_respects_cooldown(monkeypatch):
    """区间内反复变动，冷却未到不重复推送。"""
    cfg = _base_cfg(node_enable_1=False, node_enable_2=False, node_enable_3=False,
                    cooldown_zone2=9999)
    sent = _run_monitor(monkeypatch, [(core.STATUS_OK, 4),
                                      (core.STATUS_OK, 3),
                                      (core.STATUS_OK, 2)], cfg)
    assert len(sent) == 1, sent


def test_node_push_ignores_cooldown(monkeypatch):
    cfg = _base_cfg(cooldown_zone1=9999, cooldown_zone2=9999)
    sent = _run_monitor(monkeypatch, [(core.STATUS_OK, 4),
                                      (core.STATUS_OK, 10)], cfg)
    assert any(t.startswith("节点A") for t, _c in sent), sent


def test_disabled_node_does_not_push(monkeypatch):
    cfg = _base_cfg(node_enable_1=False)
    sent = _run_monitor(monkeypatch, [(core.STATUS_OK, 10)], cfg)
    assert not [t for t, _c in sent if t.startswith("节点A")], sent


def test_dynamics_in_template(monkeypatch):
    """{delta} / {direction} 会被替换。"""
    cfg = _base_cfg(node_enable_1=False, node_enable_2=False, node_enable_3=False,
                    cooldown_zone1=0, cooldown_zone2=0,
                    notify_content="\u524d\u8fdb\u4e86 {delta} \u540d\uff0c\u5f53\u524d {count}")
    sent = _run_monitor(monkeypatch, [(core.STATUS_OK, 12),
                                      (core.STATUS_OK, 10)], cfg)
    assert sent, "应当有区间推送"
    assert "2" in sent[-1][1] and "10" in sent[-1][1], sent


def test_render_text_delta_and_direction():
    title, content = core.render_text("t", "{direction} {delta} 名，当前 {count}",
                                      8, 2, "前进")
    assert content == "前进 2 名，当前 8"
    _t, c2 = core.render_text("t", "{direction}{delta}", 5, -3, "后退")
    assert c2 == "后退3"
    _t, c3 = core.render_text("t", "无变动{delta}", 5, 0, "")
    assert c3 == "无变动0"
