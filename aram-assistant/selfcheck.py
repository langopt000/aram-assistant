# -*- coding: utf-8 -*-
"""一键体检：把「能不能用」讲成人话，不用看日志、不用自己 debug。

双击「体检.bat」即可。全程只读：不改配置、不启动服务、不碰游戏。
检查项：助手服务 / 数据 / 浮窗浏览器 / 中文 OCR 语言包 / 英雄联盟客户端 /
        游戏显示模式 / 浮窗 / 浮窗层级 / 联网。
每项不通过都会附一行「怎么办」；结尾提示把窗口截图发回去。

只依赖标准库，也不 import 项目模块（入口脚本带副作用，import 不得）。
"""

import ctypes
import ctypes.wintypes as wintypes
import json
import os
import platform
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import portguard  # noqa: E402

BROWSERS = [
    (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge"),
    (r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge"),
    (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Google Chrome"),
    (r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe", "Google Chrome"),
    (os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"), "Google Chrome"),
]

OK_MARK = "√"
BAD_MARK = "×"

# 浮窗页面标题（与 window.py 的 PAGE_TITLES 保持一致），用来在 Z 序里认出浮窗窗口
OVERLAY_TITLES = ("ARAM 助手浮窗", "ARAM 海克斯大乱斗实时助手")

WS_CAPTION = 0x00C00000
WS_EX_NOREDIRECTIONBITMAP = 0x00200000


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


def probe_env():
    """系统版本 / 缩放 / 显示器数量。

    朋友机器和你机器的差异往往就在这三项：Win10 与 Win11 的窗口非客户区行为不同，
    缩放不是 100% 时标题栏高度和 Chromium 的逻辑像素换算都会变，多屏则会让浮窗
    被摆到没在看的那块屏上。全部只读。
    """
    info = {
        "os": "未知",
        "build": "",
        "scale": 1.0,
        "monitors": 1,
        "virtual": None,
        "dpi_mode": "",
    }
    try:
        info["build"] = platform.version() or ""
    except Exception:
        pass
    # 不能用 platform.release()：Python 3.11 对 Win11 也返回 "10"
    # （它读 RtlGetVersion，Win11 内部版本号仍以 10.0 开头），会把 Win11 误报成 Win10。
    # 官方口径：build >= 22000 是 Windows 11。
    build_no = 0
    try:
        parts = (info["build"] or "").split(".")
        if len(parts) >= 3:
            build_no = int(parts[2])
    except Exception:
        build_no = 0
    if build_no >= 22000:
        info["os"] = "Windows 11"
    elif build_no >= 10240:
        info["os"] = "Windows 10"
    elif build_no:
        info["os"] = "Windows（内部版本 %d）" % build_no
    else:
        info["os"] = "Windows（版本未知）"
    if os.name != "nt":
        return info
    try:
        user32 = ctypes.windll.user32
        # 体检是独立进程，先设 DPI 感知再量，否则拿到的是被系统虚拟化过的值
        try:
            fn = user32.SetProcessDpiAwarenessContext
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = wintypes.BOOL
            if fn(ctypes.c_void_p(-4)):
                info["dpi_mode"] = "v2"
        except Exception:
            pass
        if not info["dpi_mode"]:
            try:
                user32.SetProcessDPIAware()
                info["dpi_mode"] = "system"
            except Exception:
                pass
        hdc = user32.GetDC(0)
        lpx = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        user32.ReleaseDC(0, hdc)
        info["scale"] = (lpx or 96) / 96.0
        info["monitors"] = int(user32.GetSystemMetrics(80))  # SM_CMONITORS
        # SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77, SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79
        info["virtual"] = (
            int(user32.GetSystemMetrics(76)), int(user32.GetSystemMetrics(77)),
            int(user32.GetSystemMetrics(78)), int(user32.GetSystemMetrics(79)),
        )
    except Exception:
        pass
    return info


def probe_windows():
    """按 Z 序（最顶→最底）枚举窗口，找出游戏窗口和浮窗窗口。

    返回 {"game": {...}, "overlay": {...}, "screen": (w, h)}；拿不到就返回 {}。
    游戏窗口 / 浮窗窗口各自的 idx 越小说明越靠上层。
    """
    if os.name != "nt":
        return {}
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.c_void_p]
        user32.GetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN]
        user32.GetWindowRgn.restype = ctypes.c_int
        gdi32.CreateRectRgn.argtypes = [ctypes.c_int] * 4
        gdi32.CreateRectRgn.restype = wintypes.HRGN
        gdi32.GetRgnBox.argtypes = [wintypes.HRGN, ctypes.c_void_p]
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        order = []
        hwnd = user32.GetTopWindow(0)
        guard = 0
        while hwnd and guard < 3000:
            guard += 1
            order.append(hwnd)
            hwnd = user32.GetWindow(hwnd, 2)  # GW_HWNDNEXT

        game = overlay = None
        for idx, hw in enumerate(order):
            if not user32.IsWindowVisible(hw):
                continue
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hw, cls, 128)
            title = ""
            n = user32.GetWindowTextLengthW(hw)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hw, buf, n + 1)
                title = buf.value
            is_game = cls.value == "RiotWindowClass" or "League of Legends" in title
            if not is_game and title not in OVERLAY_TITLES:
                continue
            r = _RECT()
            user32.GetWindowRect(hw, ctypes.byref(r))
            style = user32.GetWindowLongW(hw, -16)      # GWL_STYLE
            ex = user32.GetWindowLongW(hw, -20)         # GWL_EXSTYLE
            w, h = r.right - r.left, r.bottom - r.top
            info = {
                "idx": idx,
                "title": title,
                "full": w >= sw * 0.9 and h >= sh * 0.9,
                "caption": bool(style & WS_CAPTION),
                "noredir": bool(ex & WS_EX_NOREDIRECTIONBITMAP),
            }
            # 标题栏裁剪情况：区域是否生效、裁了多少、真实非客户区多高
            try:
                pt = _POINT(0, 0)
                user32.ClientToScreen(hw, ctypes.byref(pt))
                info["nc_top"] = max(0, int(pt.y - r.top))
                hrgn = gdi32.CreateRectRgn(0, 0, 0, 0)
                ret = user32.GetWindowRgn(hw, hrgn)
                box = _RECT()
                gdi32.GetRgnBox(hrgn, ctypes.byref(box))
                info["region"] = int(ret)
                info["region_top"] = int(box.top) if ret in (2, 3) else 0
            except Exception:
                info["nc_top"] = 0
                info["region"] = 0
                info["region_top"] = 0
            # 与 window.py 的 find_existing 同口径：标题精确匹配 + 尺寸约束，
            # 免得把用户自己开的控制台标签页（标题带「 - Edge」后缀）误认成浮窗
            if is_game and game is None:
                game = info
            elif title in OVERLAY_TITLES and 180 <= w <= 560 and h >= 24 and overlay is None:
                overlay = info
        return {"game": game, "overlay": overlay, "screen": (sw, sh)}
    except Exception:
        return {}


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

    # ⓪ 系统环境（Win10/Win11、缩放、显示器数量——朋友机器和你机器的差异都在这）
    env = probe_env()
    scale = env.get("scale") or 1.0
    mon_n = env.get("monitors") or 1
    virt = env.get("virtual")
    os_txt = env.get("os") or "未知"
    if env.get("build"):
        os_txt += "（内部版本 %s）" % env["build"].split(".")[-1]
    if scale == 1.0:
        line(OK_MARK, "系统环境", "%s · 缩放 100%% · %d 个显示器" % (os_txt, mon_n))
    else:
        line("-", "系统环境", "%s · 缩放 %d%% · %d 个显示器" % (
            os_txt, int(round(scale * 100)), mon_n))
    if mon_n > 1:
        print("      （多屏：浮窗会跟着游戏所在的那块屏走；若游戏在副屏请确认浮窗也在副屏）")
        if virt:
            print("      （虚拟桌面范围 (%d,%d) 起 %dx%d）" % (virt[0], virt[1], virt[2], virt[3]))

    # ① 助手服务
    # 用 portguard 区分"自己的服务 / 别人的程序 / 没在跑"：
    # 以前只判断端口能不能 bind，别的工具占了 8765 时会误报"助手正在运行"。
    try:
        kind = portguard.probe(8765, timeout=3)
    except Exception:
        kind = portguard.FREE
    online = kind == portguard.SELF

    if online:
        line(OK_MARK, "助手服务", "正在运行")
    elif kind == portguard.FOREIGN:
        line(BAD_MARK, "助手服务", "8765 端口被别的程序占着，助手起不来",
             "关掉占端口的软件（常见是别的工具起的 python -m http.server 8765），"
             "再双击「启动助手.bat」")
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

    # ⑥ 游戏显示模式 + 浮窗层级（诊断「桌面上有、一进游戏就没」的关键两项）
    win = probe_windows()
    game = win.get("game")
    ov = win.get("overlay")

    if not game:
        line("-", "游戏显示模式", "没检测到游戏窗口（进到对局里再体检一次）")
    elif not game["full"]:
        line(OK_MARK, "游戏显示模式", "窗口化（浮窗可以盖在上面）")
    elif game["caption"]:
        line(OK_MARK, "游戏显示模式", "窗口化（拉满全屏，浮窗可以盖在上面）")
    elif game["noredir"]:
        line(BAD_MARK, "游戏显示模式", "疑似独占全屏，浮窗必然被盖住",
             "游戏里按 Esc → 设置 → 视频 → 窗口模式，改成「无边框窗口」或「窗口化」，再重进对局")
        problems.append("游戏全屏模式")
    else:
        line(OK_MARK, "游戏显示模式", "无边框窗口（浮窗可以盖在上面）")

    if not game:
        line("-", "浮窗层级", "（没检测到游戏窗口，先跳过）")
    elif not ov:
        line(BAD_MARK, "浮窗层级", "没找到浮窗窗口",
             "浮窗没开或被关掉了：双击一次「启动助手.bat」")
        problems.append("浮窗层级")
    elif ov["idx"] < game["idx"]:
        if game["noredir"]:
            line(BAD_MARK, "浮窗层级", "浮窗已置顶，但游戏是独占全屏，所以看不见",
                 "同上：把游戏窗口模式改成「无边框窗口」或「窗口化」")
        else:
            line(OK_MARK, "浮窗层级", "浮窗在游戏之上（置顶已生效）")
            if game["full"] and not game["caption"]:
                print("      （若进游戏后仍看不到浮窗：把游戏窗口模式改成「无边框窗口」或「窗口化」即可）")
    else:
        line(BAD_MARK, "浮窗层级", "浮窗被游戏压在下面，置顶没生效",
             "先双击「退出助手.bat」再双击「启动助手.bat」重启一次；"
             "仍不行就把这个窗口截图发我")
        problems.append("浮窗层级")

    # 浮窗标题栏是否裁掉（朋友机器上「能看到浏览器标题」就是这里出问题）
    if not ov:
        line("-", "浮窗标题栏", "（没找到浮窗窗口，先跳过）")
    else:
        reg, top, nc = ov.get("region", 0), ov.get("region_top", 0), ov.get("nc_top", 0)
        if reg in (2, 3) and top > 0:
            if nc > top:
                line(BAD_MARK, "浮窗标题栏",
                     "裁少了：标题栏实际 %dpx，只裁了 %dpx" % (nc, top),
                     "双击「退出助手.bat」再双击「启动助手.bat」重启，新版会按实际高度重裁")
                problems.append("标题栏")
            else:
                line(OK_MARK, "浮窗标题栏", "已裁掉（裁 %dpx）" % top)
        elif not ov.get("caption"):
            line(OK_MARK, "浮窗标题栏", "已去掉标题栏样式")
        else:
            line(BAD_MARK, "浮窗标题栏", "标题栏没裁掉（窗口区域没生效）",
                 "双击「退出助手.bat」再双击「启动助手.bat」重启；仍不行把这个窗口截图发我")
            problems.append("标题栏")

    # 浮窗位置是否在屏幕内（多屏 / 分辨率不同会把浮窗摆到屏幕外，看着就像「没了」）
    bounds = state.get("overlayBounds") if online else None
    scr = win.get("screen")
    if not bounds or not scr:
        line("-", "浮窗位置", "（没有浮窗矩形，先跳过）")
    else:
        l, t, r, b = (list(bounds) + [0, 0, 0, 0])[:4]
        sw, sh = scr
        # 多屏时浮窗本来就不该在主屏上：按虚拟桌面范围判断，避免误报
        if virt and mon_n > 1:
            ok = (l >= virt[0] - 50 and t >= virt[1] - 50
                  and r <= virt[0] + virt[2] + 50 and b <= virt[1] + virt[3] + 50)
            scope = "虚拟桌面"
        else:
            ok = l >= -50 and t >= -50 and r <= sw + 50 and b <= sh + 50
            scope = "屏幕"
        if ok:
            line(OK_MARK, "浮窗位置", "在%s内 (%d,%d)-(%d,%d)" % (scope, l, t, r, b))
        else:
            line(BAD_MARK, "浮窗位置",
                 "跑到%s外了 (%d,%d)-(%d,%d)，屏幕 %dx%d" % (scope, l, t, r, b, sw, sh),
                 "浏览器打开 http://127.0.0.1:8765/ 把浮窗位置改一下；"
                 "或双击「退出助手.bat」后重新启动")
            problems.append("浮窗位置")

    # ⑦ 浮窗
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

    # ⑧ 联网（取自检接口里的网络项，只讲人话）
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
