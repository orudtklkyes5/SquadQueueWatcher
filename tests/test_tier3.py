# -*- coding: utf-8 -*-
"""v1.0.5：三档阶梯（第三档）单元测试。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import squad_queue_watcher as core  # noqa: E402


class _StubDetector(object):
    refs = ["stub"]

    def scores_from(self, kp, des):
        return {"stub": 0}

    def describe(self, gray):
        return None, None


class _StopLoop(Exception):
    pass


def _run(monkeypatch, seq, cfg):
    """跑一遍监控，返回 (标题, 内容) 列表。"""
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


def _cfg(**kw):
    base = dict(alert_threshold_1=10, alert_threshold_2=5, alert_threshold_3=2,
                alert_op_1="<=", alert_op_2="<=", alert_op_3="<=",
                interval_default=900, interval_stage1=180,
                interval_stage2=60, interval_stage3=30, interval_retry=45,
                notify_title_t1="一档 {count}", notify_content_t1="一档 {count}",
                notify_title_t2="二档 {count}", notify_content_t2="二档 {count}",
                notify_title_t3="三档 {count}", notify_content_t3="三档 {count}")
    base.update(kw)
    return core.Config(**base)


# ----------------------------- 默认值与解析 -----------------------------
def test_third_tier_defaults():
    c = core.Config()
    assert c.alert_threshold_3 == 2
    assert c.alert_op_3 == "<="
    assert c.interval_stage3 == 30


@pytest.mark.parametrize("count,expected", [
    (16, ("default", 900)),
    (10, ("stage1", 180)),
    (9, ("stage1", 180)),
    (5, ("stage2", 60)),
    (4, ("stage2", 60)),
    (2, ("stage3", 30)),
    (1, ("final", 30)),
])
def test_resolve_stage_three_tiers(count, expected):
    assert core.resolve_stage(count, _cfg()) == expected


def test_resolve_stage_third_tier_with_custom_threshold():
    c = _cfg(alert_threshold_3=3, interval_stage3=15)
    assert core.resolve_stage(3, c) == ("stage3", 15)
    assert core.resolve_stage(4, c) == ("stage2", 60)


def test_third_tier_disabled_falls_back_to_second():
    c = _cfg(alert_threshold_3=0)
    assert core.resolve_stage(2, c) == ("stage2", 60)


# ----------------------------- 提醒与复位 -----------------------------
def test_three_tiers_alert_in_order_then_stop(monkeypatch):
    """16,9,4,2,1：一档 -> 二档 -> 三档 -> 到号停止。"""
    sent = _run(monkeypatch, [(core.STATUS_OK, 16), (core.STATUS_OK, 9),
                              (core.STATUS_OK, 4), (core.STATUS_OK, 2),
                              (core.STATUS_OK, 1)], _cfg())
    titles = [t for t, _c in sent]
    assert titles[0].startswith("一档"), titles
    assert titles[1].startswith("二档"), titles
    assert titles[2].startswith("三档"), titles
    assert "轮到你了" in titles[3], titles


def test_third_tier_resets_when_leaving(monkeypatch):
    """== 2 时提醒；回到 4 复位；再回 2 再提醒。"""
    cfg = _cfg(alert_op_1="", alert_threshold_1=0,
               alert_op_2="", alert_threshold_2=0,
               alert_op_3="==", alert_threshold_3=2)
    sent = _run(monkeypatch, [(core.STATUS_OK, 2), (core.STATUS_OK, 4),
                              (core.STATUS_OK, 2)], cfg)
    assert len([t for t, _c in sent if t.startswith("三档")]) == 2, sent


def test_third_tier_alert_once_while_staying(monkeypatch):
    """连续停在第三档区间只提醒一次。"""
    sent = _run(monkeypatch, [(core.STATUS_OK, 2), (core.STATUS_OK, 2),
                              (core.STATUS_OK, 2)], _cfg())
    assert len([t for t, _c in sent if t.startswith("三档")]) == 1, sent


# ----------------------------- 兼容老配置 -----------------------------
def test_old_config_without_third_tier_gets_defaults():
    c = core.Config.from_dict({"alert_threshold_1": 10, "alert_threshold_2": 5})
    assert c.alert_threshold_3 == 2
    assert c.interval_stage3 == 30
    assert c.alert_op_3 == "<="


def test_third_tier_roundtrip_dict():
    c = _cfg(alert_threshold_3=4, interval_stage3=12)
    d = c.to_dict()
    assert d["alert_threshold_3"] == 4
    assert d["interval_stage3"] == 12
    assert core.Config.from_dict(d).alert_threshold_3 == 4