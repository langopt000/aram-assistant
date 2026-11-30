# -*- coding: utf-8 -*-
"""纯外部屏幕识别：截取屏幕指定区域 -> Windows 自带 OCR -> 模糊匹配海克斯名称。

Riot 的 LCU / Live Client Data 接口都不暴露海克斯选取卡牌，
所以只能走「看屏幕」这条路（与市面上的商业插件原理一致）。
不读取游戏内存、不截图上传、不联网传输图像。
"""

import atexit
import ctypes
import ctypes.wintypes as wintypes
import difflib
import json
import os
import re
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OCR_SCRIPT = ROOT / "ocr.ps1"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

SRCCOPY = 0x00CC0020


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def screen_size():
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return (
            int(ctypes.windll.user32.GetSystemMetrics(0)),
            int(ctypes.windll.user32.GetSystemMetrics(1)),
        )
    except Exception:
        return (1920, 1080)


def _write_png(path, width, height, rgb):
    raw = bytearray()
    stride = width * 3
    for y in range(height):
        raw.append(0)  # filter type: none
        raw.extend(rgb[y * stride:(y + 1) * stride])

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6))
    png += chunk(b"IEND", b"")
    Path(path).write_bytes(png)


def grab_region(x, y, w, h, out_png, masks=()):
    """GDI BitBlt 抓屏，输出 PNG。坐标为物理像素。

    masks: 屏幕物理像素矩形 (x, y, w, h) 列表，抓到的对应区域涂黑。
    判卡时用它遮掉聊天框——聊天文字无论字号多大都不该参与三选一判定。
    """
    sw, sh = screen_size()
    x = max(0, min(int(x), sw - 10))
    y = max(0, min(int(y), sh - 10))
    w = max(16, min(int(w), sw - x))
    h = max(16, min(int(h), sh - y))

    # 必须用 64 位安全的句柄类型；默认 restype(c_int) 会在 x64 上截断 HDC
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    V = ctypes.c_void_p
    I = ctypes.c_int
    U = ctypes.c_uint
    user32.GetDC.argtypes = [V]
    user32.GetDC.restype = V
    user32.ReleaseDC.argtypes = [V, V]
    gdi32.CreateCompatibleDC.argtypes = [V]
    gdi32.CreateCompatibleDC.restype = V
    gdi32.CreateCompatibleBitmap.argtypes = [V, I, I]
    gdi32.CreateCompatibleBitmap.restype = V
    gdi32.SelectObject.argtypes = [V, V]
    gdi32.SelectObject.restype = V
    gdi32.BitBlt.argtypes = [V, I, I, I, I, V, I, I, ctypes.c_ulong]
    gdi32.BitBlt.restype = ctypes.c_bool
    gdi32.GetDIBits.argtypes = [
        V, V, U, U, V, ctypes.POINTER(BITMAPINFO), U,
    ]
    gdi32.GetDIBits.restype = I
    gdi32.DeleteObject.argtypes = [V]
    gdi32.DeleteDC.argtypes = [V]

    hdc = user32.GetDC(0)
    memdc = gdi32.CreateCompatibleDC(hdc)
    hbmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(memdc, hbmp)
    gdi32.BitBlt(memdc, 0, 0, w, h, hdc, x, y, SRCCOPY)

    bi = BITMAPINFO()
    bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.bmiHeader.biWidth = w
    bi.bmiHeader.biHeight = -h  # top-down
    bi.bmiHeader.biPlanes = 1
    bi.bmiHeader.biBitCount = 32
    bi.bmiHeader.biCompression = 0

    buf = (ctypes.c_ubyte * (w * h * 4))()
    gdi32.GetDIBits(
        memdc, hbmp, 0, h, ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(bi), 0
    )
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(memdc)
    user32.ReleaseDC(0, hdc)

    bgra = bytes(buf)
    rgb = bytearray(w * h * 3)
    rgb[0::3] = bgra[2::4]
    rgb[1::3] = bgra[1::4]
    rgb[2::3] = bgra[0::4]
    for mx, my, mw, mh in masks or ():
        x0 = max(int(mx) - x, 0)
        y0 = max(int(my) - y, 0)
        x1 = min(int(mx + mw) - x, w)
        y1 = min(int(my + mh) - y, h)
        if x1 <= x0 or y1 <= y0:
            continue
        blank = b"\x00" * ((x1 - x0) * 3)
        for yy in range(y0, y1):
            off = (yy * w + x0) * 3
            rgb[off:off + len(blank)] = blank
    _write_png(out_png, w, h, bytes(rgb))
    return (w, h)


class _OcrWorker:
    """常驻 PowerShell OCR 进程：WinRT 与识别器只加载一次，省掉每帧冷启动。

    协议见 ocr.ps1 -Server：一行请求换一行 JSON。超时/崩溃自动重建；
    连续失败则暂停 60s 并回退一次性脚本，避免每帧白等进程启动。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._fails = 0
        self._disabled_until = 0.0

    def _kill(self):
        p, self._proc = self._proc, None
        if p is None:
            return
        try:
            p.kill()
        except Exception:
            pass
        for pipe in (p.stdin, p.stdout):
            try:
                pipe.close()
            except Exception:
                pass

    def _spawn(self):
        args = [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(OCR_SCRIPT), "-Server",
        ]
        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )

    def request(self, png_path, json_mode, timeout):
        """成功返回一行响应文本；worker 不可用返回 None（调用方回退一次性脚本）。"""
        if os.name != "nt" or not OCR_SCRIPT.exists():
            return None
        with self._lock:
            if time.time() < self._disabled_until:
                return None
            line = None
            for _ in range(2):
                if self._proc is None or self._proc.poll() is not None:
                    try:
                        self._spawn()
                    except Exception:
                        self._proc = None
                        break
                try:
                    req = "%s\t%s\n" % ("J" if json_mode else "T", png_path)
                    self._proc.stdin.write(req.encode("utf-8"))
                    self._proc.stdin.flush()
                except Exception:
                    self._kill()
                    continue
                box = {}
                proc = self._proc

                def _read():
                    try:
                        box["line"] = proc.stdout.readline()
                    except Exception:
                        box["line"] = b""

                th = threading.Thread(target=_read, daemon=True)
                th.start()
                th.join(timeout)
                if th.is_alive():
                    self._kill()  # 关管道让阻塞的读线程自行退出
                    continue
                raw = box.get("line") or b""
                if not raw.strip():
                    self._kill()
                    continue
                line = raw.decode("utf-8", errors="ignore").strip()
                break
            if line is None:
                self._fails += 1
                if self._fails >= 2:
                    self._disabled_until = time.time() + 60
                    self._fails = 0
                return None
            self._fails = 0
            return line

    def shutdown(self):
        with self._lock:
            self._kill()


_WORKER = _OcrWorker()
atexit.register(_WORKER.shutdown)


def _ocr_err_text(msg):
    if "__OCR_UNAVAILABLE__" in msg:
        return "系统未安装中文 OCR 语言包"
    return msg.replace("__OCR_ERROR__", "")[:160]


def run_ocr(png_path, timeout=8):
    """返回 (text, error)。"""
    raw = _WORKER.request(png_path, False, timeout)
    if raw is not None:
        try:
            data = json.loads(raw)
        except Exception:
            data = None
        if isinstance(data, dict):
            if "error" in data:
                return "", _ocr_err_text(str(data["error"]))
            if "text" in data:
                return str(data["text"]), ""
    return _run_ps(png_path, json_mode=False, timeout=timeout)


def _run_ps(png_path, json_mode=False, timeout=15):
    """调 ocr.ps1。json_mode=True 时返回 (原始 JSON 文本, 错误)。

    统一走 -ExecutionPolicy Bypass 的独立 powershell，机器策略禁止脚本时也能跑。
    """
    if os.name != "nt" or not OCR_SCRIPT.exists():
        return "", "OCR 仅在 Windows 可用"
    args = [
        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(OCR_SCRIPT), "-Path", str(png_path),
    ]
    if json_mode:
        args.append("-Json")
    try:
        p = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        text = p.stdout.decode("utf-8", errors="ignore").strip()
        if "__OCR_UNAVAILABLE__" in text:
            return "", "系统未安装中文 OCR 语言包"
        if "__OCR_ERROR__" in text:
            return "", text.replace("__OCR_ERROR__", "")[:160]
        if p.returncode != 0 and not text:
            # 脚本解析失败/策略拦截时 stdout 是空的，错误只在 stderr
            msg = p.stderr.decode("utf-8", errors="ignore").strip()
            return "", (msg or "OCR 进程异常退出(%s)" % p.returncode)[:160]
        return text, ""
    except subprocess.TimeoutExpired:
        return "", "OCR 超时"
    except Exception as exc:
        return "", "OCR 失败: %s" % str(exc)[:120]


def _parse_lines(data, details=None):
    if isinstance(data, list):  # 兼容只回数组的旧输出
        data = {"scale": 1, "lines": data}
    try:
        scale = float(data.get("scale") or 1) or 1.0
    except Exception:
        scale = 1.0
    if details is not None:
        details["scale"] = scale
        details["language"] = str(data.get("language") or "")
    items = data.get("lines") or []
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in items:
        text = str(it.get("text") or "").strip()
        if not text:
            continue
        try:
            h = float(it.get("h") or 0) / scale
            x = float(it.get("x") or 0) / scale
            y = float(it.get("y") or 0) / scale
            w = float(it.get("w") or 0) / scale
        except Exception:
            continue
        out.append({"text": text, "x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1)})
    return out


def run_ocr_lines(png_path, timeout=8, details=None):
    """带坐标的 OCR：返回 (lines, error)。

    lines: [{"text", "x", "y", "w", "h"}]，坐标已换算回**原图**像素。
    有了字高才能区分「卡牌大字」与「聊天/计分板小字」——两者的字号差一倍以上，
    这是把别人的聊天广播挡在三选一之外的唯一可靠依据（名字本身完全相同）。
    """
    raw = _WORKER.request(png_path, True, timeout)
    if raw is not None:
        try:
            data = json.loads(raw)
        except Exception:
            data = None
        if isinstance(data, dict) and "error" in data:
            return [], _ocr_err_text(str(data["error"]))
        if isinstance(data, (dict, list)):
            return _parse_lines(data, details), ""
    raw, err = _run_ps(png_path, json_mode=True, timeout=timeout)
    if err:
        return [], err
    try:
        data = json.loads(raw) if raw else {}
    except Exception:
        return [], "OCR 输出解析失败"
    return _parse_lines(data, details), ""


_PUNCT = re.compile(r"[\s\-—_·:：,，.。!！?？'\"“”‘’()（）\[\]【】/\\+]+")


def normalize(s):
    s = unicodedata.normalize("NFKC", str(s or ""))
    return _PUNCT.sub("", s).lower()


# 聊天 / 击杀播报 / 系统提示的特征词。海克斯名字出现在这些行里时是「别人的选取」，
# 不是我的三选一：卡面不会写「已选择了」。
CHAT_MARKERS = (
    "已选择了", "已阵亡", "击杀了", "摧毁了", "已摧毁", "已投降", "投降",
    "重新连接", "已断开", "离开了游戏", "已加入", "已标记", "请求支援", "正在路上",
)
# 行首时间戳（聊天记录、事件列表）
_TIME_HEAD = re.compile(r"^\s*\d{1,3}\s*[:：]\s*\d{2}")

# 卡牌名横向并排；命中行的横向跨度小于这个比例 → 是同一列竖排（聊天/计分板）
OFFER_MIN_SPREAD = 0.20


def is_chat_line(text):
    """像聊天/系统播报的行：本身或整段含「已选择了」等词、或行首是时间。"""
    s = str(text or "")
    if any(m in s for m in CHAT_MARKERS):
        return True
    return bool(_TIME_HEAD.match(s))


def split_offer_lines(lines, min_text_h=0.0):
    """把 OCR 行分给「可参与判卡」和「挡掉」两堆。返回 (kept, dropped)。

    dropped 每项是 (原因, 行)，原因 'chat' 或 'small'。真实卡面只有大字标题，
    聊天/计分板/击杀播报是小字，且往往含「已选择了」。
    """
    kept, dropped = [], []
    for ln in lines or []:
        if is_chat_line(ln.get("text")):
            dropped.append(("chat", ln))
        elif min_text_h and ln.get("h") and ln["h"] < min_text_h:
            dropped.append(("small", ln))
        else:
            kept.append(ln)
    return kept, dropped


def _one_edit_apart(a, b):
    """a 改/删一个字能否变成 b（b 比 a 最多多一个字）。OCR 错一字是最常见的错法。"""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(1 for x, y in zip(a, b) if x != y) <= 1
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = 0
    while i < la and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def match_augments(text, augment_index, limit=None, min_score=0.65):
    """把 OCR 文本模糊匹配到海克斯名称，返回按置信度排序的候选。

    精度约束（针对实测误报）：
    - 最长名称优先：「终极循环往复」不能被短名「循环往复」抢走（短名是长名子串时压制）。
    - 只在「像卡牌名」的短行上匹配：城邦贴纸/标语/描述等长行一律不参与，避免把贴纸认成海克斯。
      聊天/计分板里整段出现名字也不算精确命中——精确命中只认短行。
    - 模糊匹配提高门槛（覆盖率与相似度双下限）；差一字的近精确错读单独给 0.85~0.88，
      能进多帧投票但不够单帧采纳。是否构成三选一由调用方按
      「2~3 个不同海克斯且各自 >=0.9」判定，这里只负责打分。
    """
    raw_text = str(text or "")
    flat = normalize(raw_text)
    if len(flat) < 2:
        return []
    lines = [normalize(l) for l in raw_text.splitlines()]
    lines = [l for l in lines if l]
    all_names = set()
    for a in augment_index:
        for raw in [a.get("name", "")] + list(a.get("aliases") or []):
            n = normalize(raw)
            if len(n) >= 2:
                all_names.add(n)

    def shadowed(nm, hay):
        # 存在另一个更长、且同样出现在 hay 里的名称包含 nm → nm 是它的子串，应让位
        return any(n2 != nm and len(n2) > len(nm) and nm in n2 and n2 in hay for n2 in all_names)

    scored = []
    for a in augment_index:
        best = 0.0
        for raw in [a.get("name", "")] + list(a.get("aliases") or []):
            name = normalize(raw)
            if len(name) < 2:
                continue
            for ln in lines:
                if len(ln) > 12:
                    continue  # 卡牌名很短；长行是描述/标语/贴纸文案
                if name == ln:
                    s = 1.0
                elif name in ln:
                    if shadowed(name, ln):
                        continue
                    s = 0.95 if len(ln) <= len(name) + 3 else 0.5
                else:
                    if abs(len(ln) - len(name)) <= 1 and _one_edit_apart(name, ln):
                        # 错一字给次强分进多帧投票；旧 gram/ratio 混合只有 ~0.71，
                        # 够不到 0.8 门槛，4 字短名错一字就永远不弹
                        s = 0.88 if len(ln) == len(name) else 0.85
                    else:
                        if len(ln) > len(name) * 3:
                            continue
                        grams = [name[i:i + 2] for i in range(len(name) - 1)] or [name]
                        cover = sum(1 for g in grams if g in ln) / len(grams)
                        if cover < 0.5:
                            continue
                        ratio = difflib.SequenceMatcher(None, name, ln).ratio()
                        if ratio < 0.5:
                            continue
                        s = 0.45 * cover + 0.55 * ratio
                if s > best:
                    best = s
        if best >= min_score:
            scored.append((best, a))
    scored.sort(key=lambda t: -t[0])
    out, seen = [], set()
    for score, a in scored:
        if a["id"] in seen:
            continue
        seen.add(a["id"])
        item = dict(a)
        item["ocrScore"] = round(score, 3)
        out.append(item)
        if limit is not None and len(out) >= limit:
            break
    return out


def evaluate_offer_lines(lines, augment_index, region_w, min_text_h=0.0):
    """对同一组 OCR 行按指定字高门槛评估，供实时识别与坏例回放共用。"""
    kept, dropped = split_offer_lines(lines, min_text_h)
    text = "\n".join(ln["text"] for ln in lines)

    best = {}
    for ln in kept:
        cx = (ln["x"] + ln["w"] / 2.0) / max(1.0, region_w)
        hits = match_augments(ln["text"], augment_index)
        if not hits:
            continue
        # 一行只对应一张卡；同一文本命中“罪恶快感 / 罪恶快感！”等别名时，
        # 不能把不同数据 id 当成不同卡。优先精确原名，再按分数和排名取舍。
        raw = normalize(ln["text"])
        visible = "".join(str(ln["text"] or "").split()).casefold()
        hits.sort(key=lambda a: (
            -("".join(str(a.get("name") or "").split()).casefold() == visible),
            -(normalize(a.get("name")) == raw),
            -(a.get("ocrScore") or 0),
            a.get("rank") or 9999,
        ))
        hit = hits[0]
        cur = best.get(hit["id"])
        if cur is None or hit["ocrScore"] > cur["ocrScore"]:
            item = dict(hit)
            item["cx"] = round(min(1.0, max(0.0, cx)), 3)
            item["lineH"] = ln["h"]
            item["lineY"] = ln["y"]
            best[hit["id"]] = item
    cands = sorted(best.values(), key=lambda a: -(a.get("ocrScore") or 0))

    strong = [c for c in cands if (c.get("ocrScore") or 0) >= 0.8]
    if len(strong) >= 2:
        spread = max(c["cx"] for c in strong) - min(c["cx"] for c in strong)
        if spread < OFFER_MIN_SPREAD:
            for c in strong:
                dropped.append(("stack", {"text": c["name"], "h": c.get("lineH") or 0}))
            cands = [c for c in cands if c not in strong]

    ghosts = []
    for kind, ln in dropped:
        hit = match_augments(ln["text"], augment_index, limit=1, min_score=0.8)
        if hit:
            ghosts.append(
                {
                    "name": hit[0]["name"],
                    "h": ln.get("h") or 0,
                    "why": kind,
                    "text": str(ln.get("text") or "")[:24],
                }
            )
    meta = {
        "lines": len(lines),
        "kept": len(kept),
        "chat": sum(1 for k, _ in dropped if k == "chat"),
        "stack": sum(1 for k, _ in dropped if k == "stack"),
        "minH": round(float(min_text_h or 0), 1),
        "maxH": round(max((ln["h"] for ln in lines), default=0), 1),
        "dropped": ghosts[:6],
    }
    return cands, text, meta


def detect(region, augment_index, keep_png=False, out_png=None, min_text_h=0.0, exclude=(), capture=None):
    """region: 屏幕比例 (x, y, w, h)，各为 0~1。exclude: 要涂黑的屏幕比例矩形列表（聊天区）。

    返回 (candidates, text, error, meta)。capture 可接收实际送 OCR 的截图与原始行，供本地坏例回放。

    第十一轮把「聊天框里别人的海克斯被当成我的三选一」治住，靠两道判据：
    1. 字高门槛 `min_text_h`（原图像素）：三选一卡牌名是大字，聊天/计分板/击杀播报是小字。
    2. 横向离散：真卡面三张名字是横向并排的；聊天、计分板、事件列表的名字都在同一列竖排。
    第十二轮再加一道：聊天区直接在截屏上涂黑（exclude），字号调大也读不到。
    """
    sw, sh = screen_size()
    x, y, w, h = region
    region_w = max(1.0, w * sw)
    tmp = Path(out_png) if out_png else (Path(tempfile.gettempdir()) / "aram_assistant_capture.png")
    lines, err, ocr_details, image_size = [], "", {}, (0, 0)
    ocr_started = None
    captured = False

    def capture_input():
        nonlocal captured
        if capture is None or captured:
            return
        captured = True
        try:
            image = tmp.read_bytes() if tmp.exists() else b""
            crop_x = max(0, min(int(x * sw), sw - 10))
            crop_y = max(0, min(int(y * sh), sh - 10))
            capture({
                "capturedAt": time.time(),
                "screenSize": [sw, sh],
                "crop": [crop_x, crop_y, image_size[0], image_size[1]],
                "region": list(region),
                "exclude": [list(r) for r in (exclude or ())],
                "minTextH": float(min_text_h or 0),
                "image": image,
                "ocr": dict(ocr_details) | {
                    "lines": lines,
                    "error": err,
                    "durationMs": round((time.perf_counter() - ocr_started) * 1000, 1) if ocr_started else 0,
                },
            })
        except Exception:
            pass

    try:
        masks = [(ex * sw, ey * sh, ew * sw, eh * sh) for ex, ey, ew, eh in (exclude or ())]
        image_size = grab_region(x * sw, y * sh, w * sw, h * sh, tmp, masks=masks)
        ocr_started = time.perf_counter()
        lines, err = run_ocr_lines(tmp, details=ocr_details)
        capture_input()
        if err:
            return [], "", err, {}

        cands, text, meta = evaluate_offer_lines(lines, augment_index, region_w, min_text_h)
        return cands, text, "", meta
    except Exception as exc:
        lines, err = [], "截屏失败: %s" % str(exc)[:120]
        capture_input()
        return [], "", err, {}
    finally:
        if not keep_png and not out_png and tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


# 商店面板独有的强信号：命中任一即视为打开。
SHOP_STRONG = ("商店", "推荐装备", "全部装备", "已购装备", "已购买", "recommended", "all items")
# 弱信号聊天/死亡回放里也可能出现（实测「搜索」单独命中过），须两个以上同时出现才算。
# 刻意不收录「装备」等通用词，避免把浮窗自己的「出装与顺序」误判成商店。
SHOP_HINTS = SHOP_STRONG + (
    "已购", "购买", "出售", "搜索",
    "shop", "owned", "purchase", "sell", "search",
)


def shop_hits(text):
    """返回去重后的命中关键词（短词被长词包含时只算长词）。"""
    flat = normalize(text)
    if len(flat) < 2:
        return []
    hits = [h for h in SHOP_HINTS if normalize(h) in flat]
    return [h for h in hits if not any(h != o and normalize(h) in normalize(o) for o in hits)]


def shop_hit(text):
    """商店打开判定：强信号任一，或弱信号 >=2 个。返回命中描述，未打开返回空串。"""
    hits = shop_hits(text)
    if not hits:
        return ""
    if any(h in SHOP_STRONG for h in hits) or len(hits) >= 2:
        return "/".join(hits)
    return ""


def detect_chat(region, keep_png=False, out_png=None):
    """识别聊天区文字。返回 (text, error)。"""
    sw, sh = screen_size()
    x, y, w, h = region
    tmp = Path(out_png) if out_png else (Path(tempfile.gettempdir()) / "aram_assistant_chat.png")
    try:
        grab_region(x * sw, y * sh, w * sw, h * sh, tmp)
        return run_ocr(tmp)
    except Exception as exc:
        return "", "截屏失败: %s" % str(exc)[:120]
    finally:
        if not keep_png and not out_png and tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


# 聊天里的选取广播：「04:49 名字 (英雄) 已选择了沃格勒特的巫师帽.」
CHAT_PICK_RE = re.compile(r"已选择了\s*([^。.!！?？\n]+)")


def parse_chat_picks(text, augment_index, who=(), others=(), min_score=0.75):
    """从聊天原文里挑出「who 已选择了X」的广播，按屏幕顺序返回。

    who 为本人召唤师名 / 英雄名 / 称号；聊天会广播所有人的选取，
    必须归属到本人，空 who 时不记录任何行。

    others 为同局**其它玩家**的召唤师名（Live Client Data 可得）：行里出现别人的名字
    一律不算我选的——ARAM 可能同英雄对阵，只靠英雄名归属会把对手的选取记成我的。
    """
    who_n = [normalize(w) for w in who if w]
    who_n = [w for w in who_n if len(w) >= 2]
    if not who_n:
        return []
    other_n = [normalize(w) for w in others if w]
    other_n = [w for w in other_n if len(w) >= 3]
    # 别人名字和我的名字互相包含时（例如「小王」与「小王子」）不做排除，免得误伤自己
    other_n = [w for w in other_n if not any(w in mine or mine in w for mine in who_n)]
    out, seen = [], set()
    for raw in str(text or "").splitlines():
        m = CHAT_PICK_RE.search(raw)
        if not m:
            continue
        line_n = normalize(raw)
        if any(o in line_n for o in other_n):
            continue
        if not any(w in line_n for w in who_n):
            continue
        hits = match_augments(m.group(1), augment_index, limit=1, min_score=min_score)
        if not hits or hits[0]["id"] in seen:
            continue
        seen.add(hits[0]["id"])
        out.append(
            {
                "id": hits[0]["id"],
                "name": hits[0]["name"],
                "ocrScore": hits[0]["ocrScore"],
                "line": raw.strip(),
            }
        )
    return out


def detect_shop(region, keep_png=False, out_png=None):
    """识别商店是否打开。返回 (hit, text, error)，hit 非空即视为打开。"""
    sw, sh = screen_size()
    x, y, w, h = region
    tmp = Path(out_png) if out_png else (Path(tempfile.gettempdir()) / "aram_assistant_shop.png")
    try:
        grab_region(x * sw, y * sh, w * sw, h * sh, tmp)
        text, err = run_ocr(tmp)
        if err:
            return "", "", err
        return shop_hit(text), text, ""
    except Exception as exc:
        return "", "", "截屏失败: %s" % str(exc)[:120]
    finally:
        if not keep_png and not out_png and tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass
