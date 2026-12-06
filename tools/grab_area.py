# -*- coding: utf-8 -*-
"""
grab_area.py —— 采样配置区 AREA 的画面，用来检查框选范围准不准

用法：
    双击 采样区域.bat
    运行后提示倒计时，本窗口会**自动最小化**，把游戏切到前台即可；
    倒计时结束自动截图，窗口再弹回来，同目录生成：
        _area.png       原样截图
        _area_big.png   放大 4 倍的版本，方便看清框住了什么
    命令行还会打印这一块被 OCR 识别成什么文本、解析成多少名次。

    截完可以按回车再截一次，输入 q 退出——不用反复重新打开。

定位问题用：如果 _area_big.png 里带了"队列："、"/ 总人数"或者别的东西，
说明框选范围偏大或偏了，重新用 框选区域.bat 只框住名次数字本身。
"""

import ctypes
import os
import sys
import time

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(TOOLS_DIR)      # 项目根目录（tools 的上一级）
sys.path.insert(0, BASE_DIR)

import squad_queue_watcher as w

SW_MINIMIZE = 6
SW_RESTORE = 9


def console_window():
    try:
        return ctypes.windll.kernel32.GetConsoleWindow()
    except Exception:
        return 0


def minimize_console(hwnd):
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, SW_MINIMIZE)


def restore_console(hwnd):
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, SW_RESTORE)
        try:
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass


def looks_blank(img):
    """截图几乎是纯色，说明没截到游戏（没在前台 / 独占全屏 / 被遮挡）。"""
    from PIL import ImageStat
    stat = ImageStat.Stat(img.convert("L"))
    return stat.stddev[0] < 3.0


def window_title_at(x, y):
    """返回屏幕坐标 (x, y) 处最上层窗口的 (标题, 进程名)。"""
    return w.window_info_at(x, y)


def grab_once():
    from PIL import Image

    x1, y1, x2, y2 = w.AREA
    hwnd = console_window()
    print("请把游戏切到前台、停在排队界面。本窗口 3 秒后自动最小化……")
    for i in (3, 2, 1):
        print("  %d" % i, flush=True)
        time.sleep(1)

    minimize_console(hwnd)
    time.sleep(0.6)                      # 等窗口真的让开
    try:
        img = w.capture(w.AREA)
        covered_by = window_title_at((x1 + x2) // 2, (y1 + y2) // 2)
    finally:
        restore_console(hwnd)

    raw_path = os.path.join(BASE_DIR, "_area.png")
    big_path = os.path.join(BASE_DIR, "_area_big.png")
    img.save(raw_path)
    img.resize((img.width * 4, img.height * 4), Image.LANCZOS).save(big_path)

    print("")
    print("已保存：")
    print("  %s" % raw_path)
    print("  %s" % big_path)

    print("")
    title, proc = covered_by
    print("该区域当前窗口：%r（进程 %r）" % (title or "(未知)", proc or "(未知)"))
    if not w.game_window_on_top(w.AREA):
        print("!! 这块被上面的窗口挡住了，截图里不一定是游戏画面。")

    if looks_blank(img):
        print("")
        print("!! 截图几乎是纯色，多半没截到游戏：游戏不在前台、用了独占全屏，或被别的窗口挡住。")

    try:
        up = img.resize((img.width * 2, img.height * 2), Image.LANCZOS)
        texts = w.ocr_once(up)
        joined = "".join(t.strip() for t in texts)
        print("")
        print("OCR 文本：%r" % (joined,))
        print("解析人数：%r" % (w.extract_number(joined),))
    except Exception as exc:
        print("OCR 失败：%r" % (exc,))


def main():
    w.enable_dpi_awareness()

    x1, y1, x2, y2 = w.AREA
    if x2 <= x1 or y2 <= y1:
        raise SystemExit("AREA 还没填：%r，先运行 框选区域.bat" % (w.AREA,))

    print("当前 AREA = %r（宽 %d，高 %d）" % (w.AREA, x2 - x1, y2 - y1))

    while True:
        grab_once()
        print("")
        answer = input("回车再截一次，输入 q 退出：").strip().lower()
        if answer in ("q", "quit", "exit"):
            break
        print("")


if __name__ == "__main__":
    main()
