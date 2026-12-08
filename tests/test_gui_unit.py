# -*- coding: utf-8 -*-
"""GUI 自动化测试：秒/分钟切换必须同时改变数值与文字标签（v1.0.4）。

没有桌面环境（例如部分 CI）时自动跳过，不影响核心测试。
"""
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import squad_queue_watcher as core  # noqa: E402

INTERVAL_KEYS = ("interval_default", "interval_stage1",
                 "interval_stage2", "interval_retry", "queue_dead_recheck")


@pytest.fixture()
def gui_app(monkeypatch, tmp_path):
    pytest.importorskip("customtkinter")
    import app as gui

    monkeypatch.setattr(gui.core, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(gui.App, "_has_agreed", lambda self: True)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: True)

    # 连续创建/销毁 Tk 根窗口时，tkinter 的 _default_root 可能残留，
    # 导致下一次初始化找不到 tcl 库；这里先清掉再建。
    import tkinter as _tk
    _tk._default_root = None
    try:
        app = gui.App()
    except Exception as exc:                        # 无显示环境
        pytest.skip("Tk 不可用：%r" % (exc,))
    for _ in range(30):
        app.update()
        time.sleep(0.01)
    try:
        yield app
    finally:
        try:
            app.destroy()
        except Exception:
            pass
        try:
            import tkinter as _tk2
            _tk2._default_root = None
        except Exception:
            pass


def _pump(app, seconds=0.15):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.01)


def _values(app):
    return {k: str(app.vars[k].get()) for k in INTERVAL_KEYS}


def _labels(app):
    return [str(h.cget("text")) for h in getattr(app, "_unit_labels", [])]


def test_unit_switch_converts_values_and_labels(gui_app):
    app = gui_app
    # 先确保是秒
    app.unit_var.set("秒")
    app._on_unit_change("秒")
    _pump(app)
    sec_values = _values(app)
    labels_sec = _labels(app)
    assert labels_sec and all("秒" in x for x in labels_sec), labels_sec

    # 切到分钟：数值 /60，标签变「分钟」
    app.unit_var.set("分钟")
    app._on_unit_change("分钟")
    _pump(app)
    min_values = _values(app)
    labels_min = _labels(app)

    for key in INTERVAL_KEYS:
        expected = int(round(int(float(sec_values[key])) / 60.0))
        assert int(float(min_values[key])) == expected, (key, sec_values[key], min_values[key])
    assert all("分钟" in x for x in labels_min), labels_min
    assert not any("秒" in x.replace("分钟", "") for x in labels_min), labels_min

    # 第一/第二档确实变了（不是原样不动）
    assert min_values["interval_stage1"] != sec_values["interval_stage1"]
    assert min_values["interval_stage2"] != sec_values["interval_stage2"]

    # 切回秒：数值恢复
    app.unit_var.set("秒")
    app._on_unit_change("秒")
    _pump(app)
    assert _values(app) == sec_values, (_values(app), sec_values)
    assert all("秒" in x and "分钟" not in x for x in _labels(app)), _labels(app)


def test_threshold_inputs_are_editable(gui_app):
    """人数输入框必须能改（不被锁死）。"""
    app = gui_app
    for key, value in (("alert_threshold_1", "20"), ("alert_threshold_2", "8")):
        app.vars[key].set(value)
        _pump(app, 0.05)
        assert app.vars[key].get() == value
    cfg = app._form_to_config(require_area=False)
    assert cfg["alert_threshold_1"] == 20
    assert cfg["alert_threshold_2"] == 8


def test_unit_switch_does_not_change_stored_seconds(gui_app):
    """只切显示单位，不能改 config 里的秒数。"""
    app = gui_app
    app.unit_var.set("分钟")
    app._on_unit_change("分钟")
    _pump(app)
    cfg = app._form_to_config(require_area=False)
    default_sec = core.Config().interval_default
    assert cfg["interval_default"] == int(round(
        int(float(app.vars["interval_default"].get())) * 60))
    assert cfg["interval_default"] > 0
    # 切回秒后应与原始默认一致
    app.unit_var.set("秒")
    app._on_unit_change("秒")
    _pump(app)
    cfg2 = app._form_to_config(require_area=False)
    assert cfg2["interval_default"] == default_sec

def test_odd_seconds_roundtrip_without_drift(tmp_path, monkeypatch):
    """111 秒 -> 1.9 分钟 -> 111 秒，切单位不能把秒数改掉。"""
    import io as _io
    import json as _json

    pytest.importorskip("customtkinter")
    import app as gui

    cfg_path = tmp_path / "config.json"
    core.CONFIG_FILE = str(cfg_path)
    monkeypatch.setattr(gui.core, "CONFIG_FILE", str(cfg_path))
    monkeypatch.setattr(gui.App, "_has_agreed", lambda self: True)

    data = core.Config().to_dict()
    data.update({"interval_default": 111, "interval_stage1": 7,
                 "interval_stage2": 5, "interval_retry": 5})
    _io.open(str(cfg_path), "w", encoding="utf-8").write(
        _json.dumps(data, ensure_ascii=False))

    import tkinter as _tk3
    _tk3._default_root = None
    try:
        app = gui.App()
    except Exception as exc:
        pytest.skip("Tk 不可用：%r" % (exc,))
    try:
        _pump(app)
        assert app.vars["interval_default"].get() == "111"

        app.unit_var.set("分钟")
        app._on_unit_change("分钟")
        _pump(app)
        assert app.vars["interval_default"].get() == "1.9"
        assert app.vars["interval_stage2"].get() == "0.1"

        app.unit_var.set("秒")
        app._on_unit_change("秒")
        _pump(app)
        assert app.vars["interval_default"].get() == "111"
        assert app.vars["interval_stage2"].get() == "5"

        cfg = app._form_to_config(require_area=False)
        assert cfg["interval_default"] == 111
        assert cfg["interval_stage1"] == 7
        assert cfg["interval_stage2"] == 5
    finally:
        try:
            app.destroy()
        except Exception:
            pass


def test_all_time_fields_have_unit_label(gui_app):
    """每个时间字段都要有独立的「秒/分钟」后缀标签，漏一个就失败。"""
    app = gui_app
    keys = [k for k in app.INTERVAL_KEYS]
    labels = getattr(app, "_unit_labels", [])
    assert keys, "没有时间字段"
    assert len(labels) == len(keys), (
        "时间字段 %d 个，但只注册了 %d 个单位标签：%s"
        % (len(keys), len(labels), keys))
    for key in keys:
        assert key in app.vars, "字段 %s 没有输入框" % key


def test_unit_labels_switch_both_ways(gui_app):
    """切分钟：所有单位标签必须是「分/分钟」；切回秒：必须全是「秒」。"""
    app = gui_app
    labels = getattr(app, "_unit_labels", [])
    assert labels, "没有注册单位标签"

    app.unit_var.set("秒")
    app._on_unit_change("秒")
    _pump(app)
    for lbl in labels:
        assert lbl.cget("text") == "秒", "切到秒后仍有非秒标签：%r" % lbl.cget("text")

    app.unit_var.set("分钟")
    app._on_unit_change("分钟")
    _pump(app)
    for lbl in labels:
        text = str(lbl.cget("text"))
        assert text in ("分", "分钟"), "切到分钟后标签没变：%r" % text

    app.unit_var.set("秒")
    app._on_unit_change("秒")
    _pump(app)
    for lbl in labels:
        assert lbl.cget("text") == "秒", "切回秒后标签没复原：%r" % lbl.cget("text")


def test_unit_values_and_labels_move_together(gui_app):
    """数值换算与标签必须同时发生（防止只变数字或只变标签）。"""
    app = gui_app
    app.unit_var.set("秒")
    app._on_unit_change("秒")
    _pump(app)
    sec = {k: app.vars[k].get() for k in app.INTERVAL_KEYS}

    app.unit_var.set("分钟")
    app._on_unit_change("分钟")
    _pump(app)
    for key in app.INTERVAL_KEYS:
        showed = app.vars[key].get()
        expected = int(float(sec[key])) / 60.0
        assert abs(float(showed) - expected) < 0.05, (
            "%s 数值没跟着换算：%s -> %s" % (key, sec[key], showed))
    for lbl in app._unit_labels:
        assert str(lbl.cget("text")) in ("分", "分钟")


def test_dynamics_label_sign_and_color(gui_app):
    """名次变小=前进=绿色负数；变大=被插队=红色正数。"""
    app = gui_app
    import app as gui_mod

    app._handle_event("dynamics", {"delta": -1, "direction": "前进"})
    _pump(app)
    assert app.delta_label.cget("text") == "(-1)"
    assert str(app.delta_label.cget("text_color")) == str(gui_mod.COLOR_GREEN)

    app._handle_event("dynamics", {"delta": 1, "direction": "后退"})
    _pump(app)
    assert app.delta_label.cget("text") == "(+1)"
    assert str(app.delta_label.cget("text_color")) == str(gui_mod.COLOR_RED)

    app._handle_event("dynamics", {"delta": 0, "direction": ""})
    _pump(app)
    assert app.delta_label.cget("text") == ""


def test_boundary_autofill_when_empty(gui_app):
    """区间边界为空时必须自动补全，不能把 0 传进核心逻辑。"""
    app = gui_app
    app.vars["zone_boundary_n"].set("")
    app.vars["zone_boundary_m"].set("")
    cfg = app._form_to_config(require_area=False)
    assert cfg["zone_boundary_n"] >= 2
    assert cfg["zone_boundary_m"] >= 2
    assert cfg["zone_boundary_n"] > cfg["zone_boundary_m"]


def test_boundary_autofill_when_inverted(gui_app):
    """上界填得比下界还小，保存时应自动纠正。"""
    app = gui_app
    app.vars["zone_boundary_n"].set("4")
    app.vars["zone_boundary_m"].set("9")
    cfg = app._form_to_config(require_area=False)
    assert cfg["zone_boundary_n"] > cfg["zone_boundary_m"]


def test_control_buttons_text(gui_app):
    """控制栏按钮文案：框选队列 / 框选继续按钮。"""
    app = gui_app

    def buttons(w, out=None):
        out = out if out is not None else []
        for ch in w.winfo_children():
            try:
                if ch.__class__.__name__ == "CTkButton":
                    out.append(str(ch.cget("text")))
            except Exception:
                pass
            buttons(ch, out)
        return out

    texts = buttons(app)
    assert any("框选队列" in t for t in texts), texts
    assert any("框选继续按钮" in t for t in texts), texts
    assert not any("框选名次" in t for t in texts), texts


def test_boundary_entries_not_empty(gui_app):
    """默认区间的「大于」和区间 1 的上限共用变量，都必须有值。"""
    app = gui_app
    value = str(app.vars["zone_boundary_n"].get()).strip()
    low = str(app.vars["zone_boundary_m"].get()).strip()
    assert value not in ("", "0"), "默认区间上限为空：%r" % value
    assert low not in ("", "0"), "区间下限为空：%r" % low

    cfg = app._form_to_config(require_area=False)
    assert cfg["zone_boundary_n"] >= 2
    assert cfg["zone_boundary_m"] >= 2
    assert cfg["zone_boundary_n"] > cfg["zone_boundary_m"]


def test_strategy_card_has_ingame_hint(gui_app):
    """策略卡里要有「进服检测」说明与「读到0/0复查间隔」文案。"""
    app = gui_app

    def labels(w, out=None):
        out = out if out is not None else []
        for ch in w.winfo_children():
            try:
                if ch.__class__.__name__ == "CTkLabel":
                    v = str(ch.cget("text"))
                    if v:
                        out.append(v)
            except Exception:
                pass
            labels(ch, out)
        return out

    texts = labels(app.cfg_scroll)
    assert any("进服检测" in t for t in texts), texts[-10:]
    assert any("读到0/0复查间隔" in t for t in texts), texts[-10:]
