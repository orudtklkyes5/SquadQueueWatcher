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
    return [str(h.cget("text")) for h in app.unit_hints]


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
