# -*- coding: utf-8 -*-
"""一键体检：把「能不能用」讲成人话，不用看日志、不用自己 debug。

双击「体检.bat」即可。全程只读：不改配置、不启动服务、不碰游戏。
检查项：助手服务 / 数据 / 浮窗浏览器 / 中文 OCR 语言包 / 英雄联盟客户端 / 浮窗 / 联网。
每项不通过都会附一行「怎么办」；结尾提示把窗口截图发回去。

只依赖标准库，也不 import 项目模块（入口脚本带副作用，import 不得）。
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

URL = "http://127.0.0.1:8765"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

BROWSERS = [
    (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge"),
    (r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge"),
    (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Google Chrome"),
    (r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe", "Google Chrome"),
    (os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"), "Google Chrome"),
]

OK_MARK = "√"
BAD_MARK = "×"

# 每项：(标题, 是否关键, 通过文案)
# 关键项不通过才算「需要处理」；浮窗/联网属于提示项。
ITEMS = []


def api(path, timeout=5):
    return json.load(_opener.open(URL + path, timeout=timeout))


def port_busy(port):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def find_browser():
    for path, name in BROWSERS:
        if path and os.path.isfile(path):
            return name
    for exe, name in (("msedge.exe", "Microsoft Edge"), ("chrome.exe", "Google Chrome")):
        if shutil.which(exe):
            return name
    return ""


def _decode(raw):
    """外部命令输出可能是 UTF-8 也可能是 GBK（tasklist），逐个试，别让解码异常吞掉结果。"""
    if not raw:
        return ""
    for enc in ("utf-8", "cp936"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def ocr_probe():
    """返回 ZH（中文识别器可用）/ OTHER（只有非中文）/ NONE（一个都没有）/ ERR（探测失败）。"""
    ps = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime;"
        "[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null;"
        "$l = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages;"
        "if ($null -eq $l -or $l.Count -eq 0) { 'NONE' }"
        "elseif ($l | Where-Object { $_.LanguageTag -like 'zh*' }) { 'ZH' }"
        "else { 'OTHER' }"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=60,
        )
        out = _decode(r.stdout).strip().upper()
        return out if out in ("ZH", "OTHER", "NONE") else "ERR"
    except Exception:
        return "ERR"


def client_running():
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq LeagueClientUx.exe"],
            capture_output=True, timeout=20,
        )
        return "LeagueClientUx.exe" in _decode(r.stdout)
    except Exception:
        return False


def line(mark, title, text, fix=None):
    print("  %s %s：%s" % (mark, title, text))
    if fix:
        print("      → 怎么办：%s" % fix)


def main():
    print()
    print("ARAM 海克斯助手 · 一键体检")
    print("（只做检查，不改动任何东西）")
    print("-" * 52)

    problems = []
    online = False
    state = {}
    diag = {}

    # ① 助手服务
    try:
        api("/api/health", timeout=3)
        online = True
    except Exception:
        online = False

    if online:
        line(OK_MARK, "助手服务", "正在运行")
    elif port_busy(8765):
        line(BAD_MARK, "助手服务", "8765 端口被别的程序占着，助手起不来",
             "关掉占端口的软件（常见是另一个助手实例），再双击「启动助手.bat」")
        problems.append("服务")
    else:
        line(BAD_MARK, "助手服务", "没在运行",
             "双击「启动助手.bat」，等它显示「完成」后再回来重新体检")
        problems.append("服务")

    if online:
        try:
            state = api("/api/state", timeout=5)
        except Exception:
            state = {}
        try:
            diag = api("/api/diagnose", timeout=20)
        except Exception:
            diag = {}

    # ② 数据
    if not online:
        line("-", "数据", "（服务没起来，先跳过）")
    elif state.get("ready"):
        ds = "高分段" if state.get("dataset") == "high" else "全分段"
        line(OK_MARK, "数据", "已就绪（v%s · %s · %s）" % (
            state.get("version") or "?", ds, state.get("dataDate") or "?"))
    else:
        err = (state.get("error") or "").strip()
        if err:
            line(BAD_MARK, "数据", "下载失败：%s" % err[:70],
                 "检查网络；开着加速器/代理软件就先关掉，再双击「启动助手.bat」")
        else:
            line(BAD_MARK, "数据", "还在下载中",
                 "第一次启动要联网下 100 多 MB，等 3~5 分钟再体检一次")
        problems.append("数据")

    # ③ 浮窗浏览器
    browser = find_browser()
    if browser:
        line(OK_MARK, "浮窗浏览器", "%s 可用" % browser)
    else:
        line(BAD_MARK, "浮窗浏览器", "没找到 Edge 或 Chrome",
             "装一下 Edge；或直接用浏览器打开 http://127.0.0.1:8765/ 用控制台")
        problems.append("浏览器")

    # ④ 中文 OCR 语言包
    ocr = ocr_probe()
    if ocr == "ZH":
        line(OK_MARK, "中文识别(OCR)", "已安装")
    elif ocr == "ERR":
        line("-", "中文识别(OCR)", "探测失败（不影响其它功能）")
    else:
        tip = "只有非中文识别器" if ocr == "OTHER" else "一个识别器都没有"
        line(BAD_MARK, "中文识别(OCR)", "没装中文语言包（%s），海克斯会识别不到" % tip,
             "设置 → 时间和语言 → 语言和区域 → 中文(简体) → 语言选项 → 添加「光学字符识别」；"
             "不想装也行，在控制台手动点选已选海克斯")
        problems.append("OCR")

    # ⑤ 英雄联盟客户端
    if client_running():
        line(OK_MARK, "游戏客户端", "正在运行")
    else:
        line(BAD_MARK, "游戏客户端", "没启动",
             "先打开并登录英雄联盟，再重新体检")
        problems.append("客户端")

    # ⑥ 浮窗
    if not online:
        line("-", "浮窗", "（服务没起来，先跳过）")
    elif state.get("overlayBounds"):
        line(OK_MARK, "浮窗", "已打开")
    else:
        phase = state.get("phase") or ""
        if phase in ("ChampSelect", "InProgress"):
            line(BAD_MARK, "浮窗", "该弹没弹（当前阶段 %s）" % phase,
                 "再双击一次「启动助手.bat」；或浏览器打开 http://127.0.0.1:8765/ 点「重新检测」")
            problems.append("浮窗")
        else:
            line("-", "浮窗", "未打开（现在是大厅/不在对局，进选人后会自动弹）")

    # ⑦ 联网（取自检接口里的网络项，只讲人话）
    if online:
        net = None
        for c in (diag.get("checks") or []):
            if c.get("key") == "network":
                net = c
                break
        if net is None:
            line("-", "联网", "（没拿到自检结果）")
        else:
            detail = net.get("detail") or ""
            cached = ""
            if "图标已缓存" in detail:
                cached = " · " + detail.split("·")[-1].strip()
            line(OK_MARK if net.get("ok") else BAD_MARK, "联网",
                 ("正常" if net.get("ok") else "数据没同步上") + cached)
            if not net.get("ok"):
                problems.append("联网")

    print("-" * 52)
    if not problems:
        print("结论：一切正常，直接开游戏就行。")
    else:
        print("结论：有 %d 项要处理（%s）。" % (len(problems), "、".join(problems)))
        print("照上面每项的「怎么办」做即可。")
    print()
    print("还是搞不定？把这个窗口整屏截图发给我，不用自己看日志。")
    print()
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
