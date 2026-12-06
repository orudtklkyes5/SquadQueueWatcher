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


@pytest.mark.parametrize("count,expected_stage,expected_interval", [
    (30, "default", 900), (16, "default", 900), (11, "default", 900),
    (10, "stage1", 180), (6, "stage1", 180),
    (5, "stage2", 60), (4, "stage2", 60),
    (2, "stage3", 30), (1, "final", 30), (None, "retry", 45),
])
def test_resolve_stage(cfg, count, expected_stage, expected_interval):
    stage, interval = core.resolve_stage(count, cfg)
    assert (stage, interval) == (expected_stage, expected_interval)


def test_resolve_stage_follows_custom_threshold(cfg):
    """把第一档改成 <=20，20 人就应该进第一档、用第一档间隔。"""
    c = core.Config(interval_default=900, interval_stage1=180,
                    interval_stage2=60,
                    alert_threshold_1=20, alert_threshold_2=5,
                    alert_op_1="<=", alert_op_2="<=")
    assert core.resolve_stage(20, c) == ("stage1", 180)
    assert core.resolve_stage(21, c) == ("default", 900)


def test_resolve_stage_with_custom_ops(cfg):
    c = core.Config(interval_default=900, interval_stage1=120,
                    interval_stage2=30,
                    alert_threshold_1=15, alert_threshold_2=3,
                    alert_op_1="<", alert_op_2="==")
    assert core.resolve_stage(14, c) == ("stage1", 120)
    assert core.resolve_stage(3, c) == ("stage2", 30)
    assert core.resolve_stage(15, c) == ("default", 900)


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


# ----------------------------- v1.0.4：可配置提醒阈值 -----------------------------
def _alerts(monkeypatch, seq, cfg):
    """跑一遍监控，返回 (标题, 内容) 列表；序列跑完就跳出循环。"""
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


def test_custom_thresholds_trigger_correct_tier(monkeypatch):
    cfg = core.Config(alert_threshold_1=20, alert_threshold_2=8)
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 15), (core.STATUS_OK, 6),
                                 (core.STATUS_OK, 1)], cfg)
    contents = [c for _t, c in sent]
    assert any("15" in c for c in contents), contents     # 第一档 20
    assert any("6" in c for c in contents), contents      # 第二档 8
    assert any("1" in c for c in contents), contents      # 到号


def test_threshold_reset_uses_custom_value(monkeypatch):
    cfg = core.Config(alert_threshold_1=10, alert_threshold_2=5)
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 4), (core.STATUS_OK, 12),
                                 (core.STATUS_OK, 4)], cfg)
    assert len([c for _t, c in sent if "4" in c]) == 2, sent


def test_disabled_tier_does_not_alert(monkeypatch):
    cfg = core.Config(alert_threshold_1=0, alert_threshold_2=5)
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 9), (core.STATUS_OK, 4)], cfg)
    contents = [c for _t, c in sent]
    assert not any("9" in c for c in contents), contents  # 第一档关闭
    assert any("4" in c for c in contents), contents      # 第二档仍生效


def test_both_tiers_disabled_still_alerts_at_one(monkeypatch):
    cfg = core.Config(alert_threshold_1=0, alert_threshold_2=0)
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 3), (core.STATUS_OK, 1)], cfg)
    assert len(sent) == 1 and "1" in sent[0][1], sent


# ----------------------------- v1.0.4：关键节点文案 -----------------------------
def test_at_one_uses_custom_text(monkeypatch):
    cfg = core.Config(notify_title_1="到号了 {count}",
                      notify_content_1="第 {count} 位，快去")
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 1)], cfg)
    assert sent[0] == ("到号了 1", "第 1 位，快去"), sent


def test_dead_uses_custom_text(monkeypatch):
    cfg = core.Config(notify_title_dead="断线 {count}",
                      notify_content_dead="队列没了 {count}")
    sent = _alerts(monkeypatch, [(core.STATUS_QUEUE_DEAD, 0),
                                 (core.STATUS_QUEUE_DEAD, 0)], cfg)
    assert sent and sent[0] == ("断线 0", "队列没了 0"), sent


def test_ingame_uses_custom_text(monkeypatch):
    cfg = core.Config(notify_title_ingame="进服 {count}",
                      notify_content_ingame="快部署 {count}",
                      ingame_check_on_none_only=False)
    sent = []
    monkeypatch.setattr(core, "notify",
                        lambda t, c, no_notify=False, cfg=None:
                        sent.append((t, c)) or True)
    seq = [(core.STATUS_OK, 9)]
    monkeypatch.setattr(core, "read_position",
                        lambda area: seq.pop(0) if seq else (core.STATUS_NONE, None))
    monkeypatch.setattr(core, "inspect_continue_button", lambda *a, **k: False)
    monkeypatch.setattr(core, "inspect_screen", lambda *a, **k: (True, "stub"))
    monkeypatch.setattr(core, "InGameDetector", lambda *a, **k: _StubDetector())
    monkeypatch.setattr(core.Monitor, "_wait", lambda self, sec: True)
    core.Monitor((0, 0, 10, 10), no_notify=True, config=cfg).run()
    assert sent and sent[0] == ("进服 9", "快部署 9"), sent


def test_render_text_replaces_count():
    assert core.render_text("a{count}b", "c{count}d", 7) == ("a7b", "c7d")
    assert core.render_text("x{count}", "y{count}", None) == ("x--", "y--")


def test_threshold_defaults():
    c = core.Config()
    assert (c.alert_threshold_1, c.alert_threshold_2) == (10, 5)


# ----------------------------- v1.0.3 修复：等待空转死循环 -----------------------------
def test_update_config_wake_is_cleared_by_take_injection():
    """update_config 只置唤醒标志、没有 pending 值，也必须被清掉，否则 _wait 永不睡。"""
    mon = core.Monitor((0, 0, 10, 10), config=core.Config())
    mon.update_config(core.Config(interval_retry=60))
    assert mon._wake.is_set() is True
    assert mon._take_injection() is None
    assert mon._wake.is_set() is False


def test_wait_sleeps_after_update_config():
    """热更新只唤醒一次，之后 _wait 必须真的睡满。"""
    import time as _time

    mon = core.Monitor((0, 0, 10, 10), config=core.Config())
    mon.update_config(core.Config())
    mon._take_injection()

    start = _time.time()
    mon._wait(0.4)
    elapsed = _time.time() - start
    assert elapsed >= 0.3, "等待被提前返回：%.3f 秒" % elapsed


def test_loop_does_not_spin_after_update_config(monkeypatch):
    """真实循环里热更新之后不能在 1 秒内疯狂跑多轮。"""
    import threading as _threading
    import time as _time

    calls = {"n": 0}

    def fake_read(area):
        calls["n"] += 1
        return core.STATUS_NONE, None

    monkeypatch.setattr(core, "read_position", fake_read)
    monkeypatch.setattr(core, "inspect_continue_button", lambda *a, **k: False)
    monkeypatch.setattr(core, "InGameDetector", lambda *a, **k: _StubDetector())

    mon = core.Monitor((0, 0, 10, 10), no_notify=True,
                       config=core.Config(interval_retry=1,
                                          ingame_check_on_none_only=True))
    thread = _threading.Thread(target=mon.run, daemon=True)
    thread.start()
    _time.sleep(0.3)
    mon.update_config(core.Config(interval_retry=1,
                                  ingame_check_on_none_only=True))
    _time.sleep(2.0)
    mon.stop()
    thread.join(timeout=3)

    # 2.3 秒内按 1 秒间隔最多跑 4 轮；死循环会是几十上百轮
    assert calls["n"] <= 5, "疑似空转：2.3 秒内跑了 %d 轮" % calls["n"]
    assert calls["n"] >= 2, "轮询太少，程序可能没在跑：%d 轮" % calls["n"]


# ----------------------------- v1.0.3：导入 core 不应写配置 -----------------------------
def test_import_core_does_not_create_config(tmp_path, monkeypatch):
    """被 GUI 导入时不能提前生成 config.json（否则会写进打包的 _internal）。"""
    import importlib.util
    import shutil

    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "squad_queue_watcher.py")
    target = tmp_path / "squad_queue_watcher.py"
    shutil.copyfile(src, str(target))

    spec = importlib.util.spec_from_file_location("_sqw_probe", str(target))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert not (tmp_path / "config.json").exists(), "导入时不应生成 config.json"


# ----------------------------- v1.0.3：重依赖必须在主线程预热 -----------------------------
def test_heavy_deps_prewarmed_on_import():
    """numpy / mss 必须在导入 core 时就加载完。

    否则第一次在监控线程里 import 可能触发 GC，
    而 GC 若回收到 Tk 对象会在工作线程访问 Tcl 导致卡死。
    """
    import sys

    assert "numpy" in sys.modules, "numpy 未在导入期预热"
    assert "mss" in sys.modules, "mss 未在导入期预热"


# ----------------------------- v1.0.4：两档各自可自定义文案 -----------------------------
def test_each_tier_uses_its_own_text(monkeypatch):
    cfg = core.Config(
        alert_threshold_1=10, alert_threshold_2=5,
        notify_title_t1="一档 {count}", notify_content_t1="一档内容 {count}",
        notify_title_t2="二档 {count}", notify_content_t2="二档内容 {count}")
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 9), (core.STATUS_OK, 4)], cfg)
    assert sent[0] == ("一档 9", "一档内容 9"), sent
    assert sent[1] == ("二档 4", "二档内容 4"), sent


def test_tier_text_falls_back_to_generic():
    c = core.Config.from_dict({
        "notify_title": "通用标题 {count}",
        "notify_content": "通用内容 {count}",
        "alert_threshold_1": 10, "alert_threshold_2": 5,
    })
    assert c.notify_title_t1 == "通用标题 {count}"
    assert c.notify_content_t2 == "通用内容 {count}"


def test_tier_text_defaults_when_everything_empty():
    c = core.Config.from_dict({})
    assert "{count}" in c.notify_content_t1
    assert c.notify_title_t1 == core.Config().notify_title_t1


# ----------------------------- v1.0.4：自定义比较符号 -----------------------------
@pytest.mark.parametrize("count,op,threshold,expected", [
    (10, "<=", 10, True), (11, "<=", 10, False), (9, "<=", 10, True),
    (9, "<", 10, True), (10, "<", 10, False), (11, "<", 10, False),
    (10, "==", 10, True), (9, "==", 10, False), (11, "==", 10, False),
    (10, ">=", 10, True), (11, ">=", 10, True), (9, ">=", 10, False),
    (11, ">", 10, True), (10, ">", 10, False), (9, ">", 10, False),
    (5, "", 10, True),          # 空符号回落 <=
    (5, "??", 10, True),        # 非法符号回落 <=
    (None, "<=", 10, False),    # 读不到数字不触发
])
def test_compare_ops(count, op, threshold, expected):
    assert core.compare(count, op, threshold) is expected


@pytest.mark.parametrize("count,op,threshold,expected", [
    (11, "<=", 10, True), (10, "<=", 10, False),
    (10, "<", 10, True), (9, "<", 10, False),
    (9, "==", 10, True), (10, "==", 10, False),
    (9, ">=", 10, True), (10, ">=", 10, False),
    (10, ">", 10, True), (11, ">", 10, False),
    (None, "<=", 10, False),
])
def test_should_reset_ops(count, op, threshold, expected):
    assert core.should_reset(count, op, threshold) is expected


def test_normalize_op_falls_back():
    assert core.normalize_op("") == "<="
    assert core.normalize_op(None) == "<="
    assert core.normalize_op("<>") == "<="
    assert core.normalize_op(" < ") == "<"
    assert core.normalize_op("==") == "=="


def test_monitor_triggers_with_lt_operator(monkeypatch):
    cfg = core.Config(alert_op_1="<", alert_threshold_1=15,
                      alert_op_2="==", alert_threshold_2=3)
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 20), (core.STATUS_OK, 14),
                                 (core.STATUS_OK, 3)], cfg)
    contents = [c for _t, c in sent]
    assert any("14" in c for c in contents), contents      # < 15
    assert any("3" in c for c in contents), contents       # == 3
    assert not any("20" in c for c in contents), contents  # 20 不满足 < 15


def test_monitor_resets_by_operator(monkeypatch):
    """== 档：离开等值就复位，再回来还能提醒。"""
    cfg = core.Config(alert_op_1="", alert_threshold_1=0,
                      alert_op_2="==", alert_threshold_2=4)
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 4), (core.STATUS_OK, 6),
                                 (core.STATUS_OK, 4)], cfg)
    assert len([c for _t, c in sent if "4" in c]) == 2, sent


def test_monitor_ge_operator_resets_when_below(monkeypatch):
    cfg = core.Config(alert_op_1=">=", alert_threshold_1=20,
                      alert_op_2="", alert_threshold_2=0)
    sent = _alerts(monkeypatch, [(core.STATUS_OK, 25), (core.STATUS_OK, 10),
                                 (core.STATUS_OK, 25)], cfg)
    # >= 20 在 25 时触发一次；掉到 10 复位；回到 25 再触发 → 两次
    assert len([c for _t, c in sent if "25" in c]) == 2, sent
