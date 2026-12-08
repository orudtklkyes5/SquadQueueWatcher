# -*- coding: utf-8 -*-
"""v1.0.6：排队动态（前进/被插队）+ 节点/区间双模式。"""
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


CFG = dict(alert_threshold_1=10, alert_threshold_2=5, alert_threshold_3=1,
           node_enable_1=True, node_enable_2=True, node_enable_3=True,
           node_attach_dynamics=True,
           zone_boundary_n=10, zone_boundary_m=5,
           interval_default=900, interval_stage1=180, interval_stage2=60,
           interval_retry=45, cooldown_zone1=300, cooldown_zone2=120,
           notify_title_t1="A{count}", notify_content_t1="A{count}{direction}{delta}",
           notify_title_t2="B{count}", notify_content_t2="B{count}",
           notify_title_1="C{count}", notify_content_1="C{count}",
           notify_title="Z{count}", notify_content="Z{count}{direction}{delta}")


def _cfg(**kw):
    data = dict(CFG)
    data.update(kw)
    return core.Config(**data)


# ----------------------------- 区间划分 -----------------------------
def _expected_zone(count):
    if count is None:
        return "retry"
    if count == 1:
        return "final"
    if count > 10:
        return "default"
    if count >= 5:
        return "zone1"
    return "zone2"


@pytest.mark.parametrize("count", list(range(1, 21)) + [None, 50, 100])
def test_zone_for_count_matrix(count):
    stage, interval = core.zone_for_count(count, _cfg())
    assert stage == _expected_zone(count)
    assert interval > 0


@pytest.mark.parametrize("n,upper2,count,expected", [
    (10, 4, 10, "zone1"), (10, 4, 6, "zone1"), (10, 4, 5, "zone1"),
    (10, 4, 4, "zone2"), (10, 4, 2, "zone2"),
    (8, 2, 9, "default"), (8, 2, 8, "zone1"), (8, 2, 3, "zone1"),
    (8, 2, 2, "zone2"), (20, 9, 11, "zone1"), (20, 9, 9, "zone2"),
])
def test_zone_custom_boundaries(n, upper2, count, expected):
    stage, _interval = core.zone_for_count(
        count, _cfg(zone_boundary_n=n, zone2_upper=upper2,
                    zone1_low=upper2 + 1, zone2_low=2))
    assert stage == expected


# ----------------------------- 模板变量 -----------------------------
@pytest.mark.parametrize("content,count,delta,direction,expected", [
    ("{count}", 8, 2, "前进", "8"),
    ("{delta}", 8, 2, "前进", "2"),
    ("{direction}", 8, 2, "前进", "前进"),
    ("{direction}了{delta}名", 8, -3, "后退", "后退了3名"),
    ("当前{count}，前进{delta}", 11, 5, "前进", "当前11，前进5"),
    ("{count}/{delta}/{direction}", 5, 0, "", "5/0/持平"),
    ("无变量", 5, 0, "", "无变量"),
    ("{count}{count}", 7, 1, "前进", "77"),
    ("{delta}", None, 0, "", "0"),
])
def test_render_text_variables(content, count, delta, direction, expected):
    _t, out = core.render_text("t", content, count, delta, direction)
    assert out == expected


def test_render_text_negative_delta_uses_absolute():
    _t, out = core.render_text("t", "{delta}", 11, -4, "后退")
    assert out == "4"


# ----------------------------- 动态日志 -----------------------------
def _run(monkeypatch, seq, cfg, logs=None):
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
    if logs is not None:
        monkeypatch.setattr(core, "log", lambda m: logs.append(str(m)))

    mon = core.Monitor((0, 0, 10, 10), no_notify=True, config=cfg)
    mon.run()
    return sent


def test_dynamics_forward_log(monkeypatch):
    logs = []
    _run(monkeypatch, [(core.STATUS_OK, 12), (core.STATUS_OK, 10)], _cfg(), logs)
    assert any("前进 (-2)" in m and "10" in m for m in logs), logs


def test_dynamics_backward_log(monkeypatch):
    logs = []
    _run(monkeypatch, [(core.STATUS_OK, 8), (core.STATUS_OK, 11)], _cfg(), logs)
    assert any("被插队 (+3)" in m and "11" in m for m in logs), logs


def test_dynamics_no_log_when_unchanged(monkeypatch):
    logs = []
    _run(monkeypatch, [(core.STATUS_OK, 12), (core.STATUS_OK, 12)], _cfg(), logs)
    assert not any("[动态]" in m for m in logs), logs


@pytest.mark.parametrize("prev,now,word,num", [
    (20, 18, "前进", 2), (18, 20, "被插队", 2),
    (10, 9, "前进", 1), (9, 10, "被插队", 1),
    (6, 2, "前进", 4), (2, 6, "被插队", 4),
])
def test_dynamics_words(monkeypatch, prev, now, word, num):
    logs = []
    _run(monkeypatch, [(core.STATUS_OK, prev), (core.STATUS_OK, now)],
         _cfg(node_enable_1=False, node_enable_2=False, node_enable_3=False),
         logs)
    assert any(word in m and str(num) in m for m in logs), logs


# ----------------------------- 节点触发 -----------------------------
def test_node_a_fires(monkeypatch):
    sent = _run(monkeypatch, [(core.STATUS_OK, 10)], _cfg())
    assert sent and sent[0][0] == "A10", sent


def test_node_b_fires(monkeypatch):
    sent = _run(monkeypatch, [(core.STATUS_OK, 5)], _cfg())
    assert sent and sent[0][0] == "B5", sent


def test_node_c_stops(monkeypatch):
    sent = _run(monkeypatch, [(core.STATUS_OK, 1)], _cfg())
    assert sent and sent[0][0] == "C1", sent


def test_node_attaches_dynamics(monkeypatch):
    sent = _run(monkeypatch, [(core.STATUS_OK, 12), (core.STATUS_OK, 10)], _cfg())
    body = [c for t, c in sent if t == "A10"]
    assert body and "前进" in body[0] and "2" in body[0], sent


def test_node_without_dynamics(monkeypatch):
    sent = _run(monkeypatch, [(core.STATUS_OK, 12), (core.STATUS_OK, 10)],
                _cfg(node_attach_dynamics=False))
    body = [c for t, c in sent if t == "A10"]
    assert body and "前进" not in body[0], sent


def test_node_resets_after_leaving(monkeypatch):
    sent = _run(monkeypatch, [(core.STATUS_OK, 10), (core.STATUS_OK, 12),
                              (core.STATUS_OK, 10)], _cfg())
    assert len([t for t, _c in sent if t == "A10"]) == 2, sent


def test_disabled_nodes_silent(monkeypatch):
    """关掉节点只影响节点推送；区间推送属于模式 B，仍然有效。"""
    sent = _run(monkeypatch, [(core.STATUS_OK, 10), (core.STATUS_OK, 5)],
                _cfg(node_enable_1=False, node_enable_2=False,
                     node_enable_3=False, cooldown_zone1=9999,
                     cooldown_zone2=9999))
    assert not [t for t, _c in sent if t[:1] in ("A", "B", "C")], sent
    assert len(sent) == 1, sent          # 只剩一条区间推送


# ----------------------------- 区间冷却 -----------------------------
def test_zone_push_once_within_cooldown(monkeypatch):
    cfg = _cfg(node_enable_1=False, node_enable_2=False, node_enable_3=False,
               cooldown_zone2=9999)
    sent = _run(monkeypatch, [(core.STATUS_OK, 4), (core.STATUS_OK, 3)], cfg)
    assert len(sent) == 1, sent


def test_zone_push_repeats_after_cooldown(monkeypatch):
    cfg = _cfg(node_enable_1=False, node_enable_2=False, node_enable_3=False,
               cooldown_zone2=0)
    sent = _run(monkeypatch, [(core.STATUS_OK, 4), (core.STATUS_OK, 3)], cfg)
    assert len(sent) == 2, sent


def test_zone_push_includes_dynamics(monkeypatch):
    cfg = _cfg(node_enable_1=False, node_enable_2=False, node_enable_3=False,
               cooldown_zone2=0)
    sent = _run(monkeypatch, [(core.STATUS_OK, 4), (core.STATUS_OK, 3)], cfg)
    assert any("前进" in c and "1" in c for _t, c in sent), sent


# ----------------------------- 配置与迁移 -----------------------------
def test_new_config_defaults():
    c = core.Config()
    assert c.node_enable_1 and c.node_enable_2 and c.node_enable_3
    assert c.node_attach_dynamics is True
    assert (c.zone_boundary_n, c.zone_boundary_m) == (10, 5)
    assert (c.cooldown_zone1, c.cooldown_zone2) == (300, 120)


def test_old_config_migrates_boundaries():
    c = core.Config.from_dict({"alert_threshold_1": 12, "alert_threshold_2": 6})
    assert c.zone_boundary_n == 12
    assert c.zone_boundary_m == 6


def test_config_roundtrip_new_fields():
    c = _cfg(zone_boundary_n=15, zone_boundary_m=7, cooldown_zone1=60)
    d = c.to_dict()
    assert d["zone_boundary_n"] == 15 and d["zone_boundary_m"] == 7
    assert d["cooldown_zone1"] == 60
    again = core.Config.from_dict(d)
    assert again.zone_boundary_n == 15 and again.cooldown_zone2 == 120


def test_cooldown_bounds():
    c = core.Config.from_dict({"cooldown_zone1": -5, "cooldown_zone2": "abc"})
    assert c.cooldown_zone1 == 300
    assert c.cooldown_zone2 == 120


@pytest.mark.parametrize("count", [2, 3, 4, 5, 6, 7, 8, 9, 10])
def test_zone_intervals_positive(count):
    _stage, interval = core.zone_for_count(count, _cfg())
    assert interval in (180, 60)