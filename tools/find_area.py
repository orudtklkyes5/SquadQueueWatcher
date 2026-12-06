# -*- coding: utf-8 -*-
"""
find_area.py —— 全屏半透明鼠标框选工具

用途：
    进入《战术小队》排队界面，运行本脚本，用鼠标框住"排队位置数字"那一小块，
    松开鼠标后会在控制台打印 (x1, y1, x2, y2) 四个坐标。
    把这四个数字填到 squad_queue_watcher.py 顶部的 AREA 变量即可。

用法：
    双击 框选区域.bat
    或 D:\\SquadQueueWatcher\\venv\\Scripts\\python.exe find_area.py

操作：
    按住鼠标左键拖动 -> 松开完成框选
    按 Esc 或点鼠标右键 -> 取消退出

注意：
    游戏请使用"无边框窗口化 / 窗口化"模式，独占全屏下 Windows 不会绘制这个覆盖层。
    若使用多显示器，本工具会覆盖整个虚拟桌面，坐标自动换算为屏幕绝对坐标，
    与 mss 截图使用的坐标系一致。
"""

import ctypes
import sys
import tkinter as tk


def enable_dpi_awareness():
    """让程序按物理像素工作，避免 Windows 缩放导致框选坐标与截图坐标错位。"""
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_MUTEX_HANDLE = None


def single_instance_guard():
    """同一时间只允许一个覆盖层，避免点多次框选叠出多个黑窗。"""
    global _MUTEX_HANDLE
    try:
        kernel32 = ctypes.windll.kernel32
        ERROR_ALREADY_EXISTS = 183
        handle = kernel32.CreateMutexW(None, False, "Local\\SquadQueuePicker")
        if not handle:
            return True
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


def virtual_screen_rect():
    """返回整个虚拟桌面（含所有显示器）的 (left, top, width, height)。"""
    user32 = ctypes.windll.user32
    SM_XVIRTUALSCREEN = 76
    SM_YVIRTUALSCREEN = 77
    SM_CXVIRTUALSCREEN = 78
    SM_CYVIRTUALSCREEN = 79
    left = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    top = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    width = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    height = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if width <= 0 or height <= 0:  # 兜底，极少数环境拿不到虚拟桌面尺寸
        width = user32.GetSystemMetrics(0)
        height = user32.GetSystemMetrics(1)
        left, top = 0, 0
    return left, top, width, height


class AreaSelector(object):
    def __init__(self, root, origin_x, origin_y):
        self.root = root
        self.origin_x = origin_x
        self.origin_y = origin_y
        self.start = None          # (canvas_x, canvas_y)
        self.rect_id = None
        self.result = None         # 最终 (x1, y1, x2, y2)

        self.canvas = tk.Canvas(root, bg="black", highlightthickness=0,
                                cursor="crosshair", bd=0)
        self.canvas.pack(fill="both", expand=True)

        self._draw_hint()

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<ButtonPress-3>", lambda e: self.cancel())
        # Esc 同时绑在根窗口和画布上，焦点在哪都能退出
        root.bind("<Escape>", lambda e: self.cancel())
        self.canvas.bind("<Escape>", lambda e: self.cancel())
        self.canvas.bind("<Alt-F4>", lambda e: self.cancel())
        try:
            root.protocol("WM_DELETE_WINDOW", self.cancel)
        except Exception:
            pass
        self.canvas.focus_set()

    def _draw_hint(self):
        w = self.root.winfo_screenwidth()
        h = self.root.winfo_screenheight()
        cx = max(w // 2, 200)
        cy = max(h // 2, 120)
        self.canvas.create_text(
            cx, cy - 40,
            text="按住鼠标左键框住「排队位置数字」区域",
            fill="#FFFFFF", font=("Microsoft YaHei UI", 24, "bold"),
        )
        self.canvas.create_text(
            cx, cy + 10,
            text="松开鼠标完成  ·  Esc / 右键 取消",
            fill="#CCCCCC", font=("Microsoft YaHei UI", 14),
        )

    def on_press(self, event):
        self.start = (event.x, event.y)
        if self.rect_id is not None:
            self.canvas.delete(self.rect_id)
            self.rect_id = None

    def on_drag(self, event):
        if self.start is None:
            return
        x0, y0 = self.start
        if self.rect_id is None:
            self.rect_id = self.canvas.create_rectangle(
                x0, y0, event.x, event.y,
                outline="#00FF66", width=2, fill="")
        else:
            self.canvas.coords(self.rect_id, x0, y0, event.x, event.y)

    def on_release(self, event):
        if self.start is None:
            return
        x0, y0 = self.start
        x1, y1 = event.x, event.y

        # 换算到屏幕绝对坐标并规范化顺序
        left = self.origin_x + min(x0, x1)
        top = self.origin_y + min(y0, y1)
        right = self.origin_x + max(x0, x1)
        bottom = self.origin_y + max(y0, y1)

        self.start = None
        if abs(right - left) < 3 or abs(bottom - top) < 3:
            # 误点击，不退出，让用户重新框
            if self.rect_id is not None:
                self.canvas.delete(self.rect_id)
                self.rect_id = None
            return

        self.result = (left, top, right, bottom)
        self._safe_destroy()

    def cancel(self):
        self.result = None
        self._safe_destroy()

    def _safe_destroy(self):
        try:
            self.root.quit()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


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


def main():
    enable_dpi_awareness()
    if not single_instance_guard():
        print("已有一个框选窗口在运行，本次忽略。")
        return 1

    left, top, width, height = virtual_screen_rect()

    root = tk.Tk()
    root.title("框选排队人数区域")
    root.overrideredirect(True)          # 去掉标题栏，铺满屏幕
    root.geometry("%dx%d+%d+%d" % (width, height, left, top))
    root.attributes("-topmost", True)
    try:
        root.attributes("-alpha", 0.35)  # 半透明，能看见游戏画面
    except tk.TclError:
        pass

    selector = None
    hwnd = console_window()
    try:
        selector = AreaSelector(root, left, top)

        # 兜底：万一用户忘了，5 分钟后自动关闭覆盖层，绝不留一个关不掉的黑窗
        root.after(300000, selector.cancel)

        # 让覆盖层先画出来，然后把黑色控制台窗口最小化，
        # 否则控制台会挡在游戏上面，透过半透明层看到的是一片黑底。
        root.update()
        minimize_console(hwnd)

        root.focus_force()
        root.mainloop()
    except Exception as exc:
        print("框选异常：%r" % (exc,))
        try:
            root.destroy()
        except Exception:
            pass
    finally:
        try:
            root.destroy()
        except Exception:
            pass
        restore_console(hwnd)

    if selector is None:
        return 1

    if selector.result is None:
        print("已取消，没有框选任何区域。")
        return 1

    x1, y1, x2, y2 = selector.result
    width_px, height_px = x2 - x1, y2 - y1

    print("")
    print("=" * 56)
    print("框选完成，屏幕绝对坐标：")
    print("")
    print("(%d, %d, %d, %d)" % (x1, y1, x2, y2))
    print("")
    print("区域宽 %d 像素，高 %d 像素。" % (width_px, height_px))
    print("")
    print("请把上面这一行填到 squad_queue_watcher.py 顶部配置区的 AREA：")
    print("    AREA = (%d, %d, %d, %d)" % (x1, y1, x2, y2))
    print("=" * 56)
    print("")
    return 0


if __name__ == "__main__":
    sys.exit(main())
