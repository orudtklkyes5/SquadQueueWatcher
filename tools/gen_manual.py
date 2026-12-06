# -*- coding: utf-8 -*-
"""从 app.HELP_TEXTS 生成「使用说明.txt」（单一内容源，界面与文档保持一致）。

用法（在项目根目录）：
    python tools/gen_manual.py
"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import HELP_TEXTS, MANUAL_HEADER, MANUAL_FOOTER  # noqa: E402

SECTIONS = ("status", "controls", "push", "strategy", "area", "log")
RULE = "=" * 64


def build_text():
    parts = [MANUAL_HEADER]
    for key in SECTIONS:
        title, body = HELP_TEXTS[key]
        parts.append("\n\n%s\n%s\n%s\n\n" % (RULE, title, RULE))
        parts.append(body)
    parts.append(MANUAL_FOOTER)
    text = "".join(parts)
    # 统一换行，末尾补一个换行
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.endswith("\n"):
        text += "\n"
    return text


def main():
    target = os.path.join(BASE, "使用说明.txt")
    text = build_text().replace("\n", "\r\n")
    with open(target, "w", encoding="utf-8-sig", newline="") as fp:
        fp.write(text)
    print("已生成：%s（%d 行）" % (target, text.count("\r\n")))
    return 0


if __name__ == "__main__":
    sys.exit(main())