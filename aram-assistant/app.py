# -*- coding: utf-8 -*-
"""ARAM 海克斯大乱斗实时助手 —— 本地服务入口。

启动：python app.py   （或双击 start.bat）
控制台：http://127.0.0.1:8765/
"""

import copy
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# 由 pythonw.exe（无控制台）启动时 stdout 为 None，避免 print 报错
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import datafeed
import portguard  # noqa: E402
from datafeed import AramData  # noqa: E402
from engine import Engine  # noqa: E402
from league import LeagueClient  # noqa: E402
from vision import (  # noqa: E402
    detect as ocr_detect,
    detect_shop,
    detect_chat,
    evaluate_offer_lines,
    parse_chat_picks,
    normalize,
    screen_size,
    OFFER_MIN_SPREAD,
)
from window import OverlayWindow, COLLAPSED_W, COLLAPSED_H, is_game_foreground  # noqa: E402

PORT = 8765
CONFIG_FILE = ROOT / "data" / "config.json"
UI_DIR = ROOT / "ui"
UI_FILE = UI_DIR / "index.html"
SERVER = None

OFFER_MAX_CARDS = 4
OFFER_SLOT_MERGE = 0.04


def _dedupe_offer_slots(cands):
    """同一张卡只留一个候选：别名/模糊名可能对应多个 id，但横向位置相同。"""
    chosen = []
    for c in sorted(cands or [], key=lambda a: -(a.get("ocrScore") or 0)):
        cx = c.get("cx")
        if cx is not None and any(
            old.get("cx") is not None and abs(float(cx) - float(old["cx"])) <= OFFER_SLOT_MERGE + 1e-9
            for old in chosen
        ):
            continue
        chosen.append(c)
    return chosen


def _four_card_layout_ok(cands):
    """四选一额外要求同一行、足够分散，避免把横向计分板/列表当成四张卡。"""
    if len(cands) != OFFER_MAX_CARDS:
        return False
    cxs = [c.get("cx") for c in cands]
    if any(x is None for x in cxs) or max(cxs) - min(cxs) < 0.45:
        return False
    ys = [c.get("lineY") for c in cands]
    if all(y is not None for y in ys):
        heights = [c.get("lineH") or 0 for c in cands]
        if max(ys) - min(ys) > max(8.0, max(heights) * 0.75):
            return False
    return True


def ui_ver():
    """页面版本号（index.html 修改时间）：浮窗轮询发现版本变了就自动 reload 到新 UI。"""
    try:
        return str(int(UI_FILE.stat().st_mtime))
    except Exception:
        return "0"


def _pending_weak_slot(cands, accepted):
    """最新帧还有可能凑成第四张的次强卡位时，先等跨帧投票。"""
    for c in cands or []:
        score = c.get("ocrScore") or 0
        if not 0.8 <= score < 0.9:
            continue
        cx = c.get("cx")
        if cx is None or all(
            a.get("cx") is None
            or abs(float(cx) - float(a["cx"])) > OFFER_SLOT_MERGE + 1e-9
            for a in accepted
        ):
            return True
    return False


def offer_from(cands):
    """同一帧命中 2~4 个不同卡位、且每个都是短行近精确匹配（>=0.9）才算卡面。
    真实卡面可能是三张或四张；计分板/聊天里的名字要么只有一个、要么是一大片，
    模糊高分也不采纳，避免把已选海克斯展示误判成新的选择。"""
    strong = _dedupe_offer_slots([c for c in cands if (c.get("ocrScore") or 0) >= 0.9])
    if not 2 <= len(strong) <= OFFER_MAX_CARDS:
        return []
    if len(strong) == OFFER_MAX_CARDS and not _four_card_layout_ok(strong):
        return []
    if len(strong) < OFFER_MAX_CARDS and _pending_weak_slot(cands, strong):
        return []
    return strong


def _candidate_trace(c):
    return {k: c.get(k) for k in ("id", "name", "ocrScore", "cx", "lineH", "lineY") if c.get(k) is not None}


class BadCaseRecorder:
    """只在本地保留最近识别帧；截图是已涂黑聊天区的 OCR 实际输入。"""

    MAX_FRAMES = 8
    MAX_AGE_SECONDS = 20.0
    MAX_BUFFER_BYTES = 24 * 1024 * 1024
    MAX_CASES = 5
    MAX_STORAGE_BYTES = 64 * 1024 * 1024

    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.enabled = False
        self.frames = []
        self.buffer_bytes = 0
        self.last_saved = ""
        self._next_token = 0
        self._stored_cases, self._stored_bytes = self._prune_storage()

    def _display_path(self, path):
        try:
            return str(path.relative_to(self.root.parent.parent))
        except Exception:
            return str(path)

    def _cases(self):
        if not self.root.exists():
            return []
        cases = []
        for manifest in self.root.glob("*/manifest.json"):
            case = manifest.parent
            if case.name.startswith("."):
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                created = float(data.get("createdAt") or manifest.stat().st_mtime)
                size = sum(p.stat().st_size for p in case.rglob("*") if p.is_file())
                cases.append({"path": case, "createdAt": created, "bytes": size})
            except Exception:
                continue
        cases.sort(key=lambda c: c["createdAt"])
        return cases

    def _prune_storage(self):
        cases = self._cases()
        total = sum(c["bytes"] for c in cases)
        while cases and (len(cases) > self.MAX_CASES or total > self.MAX_STORAGE_BYTES):
            oldest = cases.pop(0)
            shutil.rmtree(oldest["path"], ignore_errors=True)
            total -= oldest["bytes"]
        return cases, max(0, total)

    def set_enabled(self, enabled):
        with self.lock:
            self.enabled = bool(enabled)
            if not self.enabled:
                self.frames = []
                self.buffer_bytes = 0

    def _trim_locked(self, now):
        self.frames = [f for f in self.frames if now - f["capturedAt"] <= self.MAX_AGE_SECONDS]
        self.frames = self.frames[-self.MAX_FRAMES:]
        self.buffer_bytes = sum(len(f["_image"]) for f in self.frames)
        while self.frames and self.buffer_bytes > self.MAX_BUFFER_BYTES:
            self.buffer_bytes -= len(self.frames.pop(0)["_image"])

    def capture(self, payload, context):
        with self.lock:
            if not self.enabled:
                return None
            now = float(payload.get("capturedAt") or time.time())
            image = bytes(payload.get("image") or b"")
            self._next_token += 1
            frame = {
                "token": self._next_token,
                "finished": False,
                "capturedAt": now,
                "capturedAtText": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                "source": str(payload.get("source") or ""),
                "capture": {k: v for k, v in payload.items() if k not in ("image", "source")},
                "context": copy.deepcopy(context),
                "imageBytes": len(image),
                "imageSha256": hashlib.sha256(image).hexdigest() if image else "",
                "_image": image,
            }
            self._trim_locked(now)
            self.frames.append(frame)
            self._trim_locked(now)
            return frame

    def finish(self, frame, cands, offer, cleared, err, tracker_before, tracker_after, visible, meta):
        if frame is None:
            return
        with self.lock:
            if not self.enabled or not any(f["token"] == frame["token"] for f in self.frames):
                return
            frame.update({
                "finished": True,
                "outcome": "ocr_error" if err else (tracker_after or {}).get("lastReason", ""),
                "candidates": [_candidate_trace(c) for c in (cands or [])],
                "accepted": [_candidate_trace(c) for c in (offer or [])],
                "visibleCandidates": [_candidate_trace(c) for c in (visible or [])],
                "cleared": bool(cleared),
                "error": str(err or ""),
                "ocrMeta": copy.deepcopy(meta or {}),
                "trackerBefore": copy.deepcopy(tracker_before or {}),
                "trackerAfter": copy.deepcopy(tracker_after or {}),
            })

    def latest(self):
        with self.lock:
            return copy.deepcopy(self.frames[-1]) if self.frames else None

    def status(self):
        with self.lock:
            return {
                "enabled": self.enabled,
                "bufferedFrames": len(self.frames),
                "bufferedBytes": self.buffer_bytes,
                "maxFrames": self.MAX_FRAMES,
                "maxAgeSeconds": self.MAX_AGE_SECONDS,
                "maxBufferBytes": self.MAX_BUFFER_BYTES,
                "savedCases": len(self._stored_cases),
                "storageBytes": self._stored_bytes,
                "maxCases": self.MAX_CASES,
                "maxStorageBytes": self.MAX_STORAGE_BYTES,
                "lastSaved": self.last_saved,
                "path": self._display_path(self.root),
            }

    def save(self, context, note="", analysis=None):
        with self.lock:
            if not self.enabled:
                return {"ok": False, "error": "请先开启识别采集"}
            if not self.frames:
                return {"ok": False, "error": "还没有采集到识别帧，请保持游戏在前台稍等"}
            frames = copy.deepcopy(self.frames)
            now = time.time()
            name = "%s_%06d" % (time.strftime("%Y%m%d_%H%M%S", time.localtime(now)), int((now % 1) * 1000000))
            tmp = self.root / (".tmp-" + name)
            final = self.root / name
            try:
                tmp.mkdir(parents=True, exist_ok=False)
                manifest = {
                    "schemaVersion": 1,
                    "createdAt": now,
                    "createdAtText": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                    "note": str(note or "")[:500],
                    "context": copy.deepcopy(context),
                    "analysisFile": "analysis.json" if analysis else "",
                    "limits": {
                        "maxFrames": self.MAX_FRAMES,
                        "maxAgeSeconds": self.MAX_AGE_SECONDS,
                        "maxCases": self.MAX_CASES,
                        "maxStorageBytes": self.MAX_STORAGE_BYTES,
                    },
                    "frames": [],
                }
                for index, frame in enumerate(frames, 1):
                    image = frame.pop("_image", b"")
                    image_file = "frame-%02d.png" % index
                    if image:
                        (tmp / image_file).write_bytes(image)
                    else:
                        image_file = ""
                    frame["imageFile"] = image_file
                    manifest["frames"].append(frame)
                (tmp / "manifest.json").write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                if analysis:
                    (tmp / "analysis.json").write_text(
                        json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                tmp.replace(final)
            except Exception as exc:
                shutil.rmtree(tmp, ignore_errors=True)
                return {"ok": False, "error": "保存失败：%s" % str(exc)[:160]}
            self.frames = []
            self.buffer_bytes = 0
            self.last_saved = self._display_path(final)
            self._stored_cases, self._stored_bytes = self._prune_storage()
            return {
                "ok": True,
                "path": self.last_saved,
                "frames": len(frames),
                "savedCases": len(self._stored_cases),
                "storageBytes": self._stored_bytes,
            }


class BadCaseAnalyzer:
    """从已采集证据生成本地诊断，并寻找可回放验证的安全修复。"""

    @staticmethod
    def signature(frame):
        ocr = (frame.get("capture") or {}).get("ocr") or {}
        lines = "|".join(normalize(ln.get("text")) for ln in (ocr.get("lines") or []))
        dropped = "|".join(
            "%s:%s" % (g.get("why"), g.get("name"))
            for g in ((frame.get("ocrMeta") or {}).get("dropped") or [])
        )
        raw = "%s|%s|%s|%s" % (
            frame.get("outcome") or "",
            frame.get("error") or "",
            ",".join(str(c.get("id")) for c in (frame.get("candidates") or [])),
            lines + "#" + dropped,
        )
        return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:20]

    def analyze(self, frame, augment_index):
        capture = frame.get("capture") or {}
        ocr = capture.get("ocr") or {}
        lines = ocr.get("lines") or []
        meta = frame.get("ocrMeta") or {}
        reason = str(frame.get("outcome") or "")
        candidates = frame.get("candidates") or []
        report = {
            "schemaVersion": 1,
            "analyzedAt": time.time(),
            "code": "unknown",
            "summary": "已留存证据，等待进一步排查",
            "evidence": {},
            "fix": None,
        }
        report["evidence"] = {
            "outcome": reason,
            "lineCount": len(lines),
            "candidates": [_candidate_trace(c) for c in candidates],
            "dropped": copy.deepcopy(meta.get("dropped") or []),
            "ocrError": str(frame.get("error") or ""),
        }

        if frame.get("error"):
            report["code"] = "ocr_error"
            report["summary"] = "OCR 执行失败，下一帧会自动重试"
            return report
        if reason == "too_many_strong":
            report["code"] = "too_many_strong"
            report["summary"] = "一帧出现 5 个以上不同卡位的强命中，已按计分板或列表拒绝"
            return report
        if reason == "narrow_spread" or meta.get("stack"):
            report["code"] = "narrow_spread"
            report["summary"] = "海克斯名字集中在同一列，已按聊天或计分板拒绝"
            return report
        if reason == "mixed_round_rejected":
            report["code"] = "mixed_round_rejected"
            report["summary"] = "新旧轮次候选混在一起，已拒绝本次采纳"
            return report
        if reason == "four_card_layout_rejected":
            report["code"] = "four_card_layout_rejected"
            report["summary"] = "四个候选没有横向排成同一行，已按非卡面拒绝"
            return report
        if not lines:
            report["code"] = "no_ocr_text"
            report["summary"] = "OCR 没读到文字，可能卡面尚未加载或识别区域不对"
            return report

        current_min = float(capture.get("minTextH") or meta.get("minH") or 0)
        screen_h = float((capture.get("screenSize") or [0, 1080])[1] or 1080)
        region_w = float((capture.get("crop") or [0, 0, 0, 0])[2] or 0)
        if not region_w:
            region = capture.get("region") or [0, 0, 1, 1]
            region_w = float(region[2]) * float((capture.get("screenSize") or [1920, 1080])[0])
        current_ratio = float((frame.get("context") or {}).get("config", {}).get("offerMinTextH") or 0.011)

        if not candidates:
            report["code"] = "small_text_filtered" if any(
                g.get("why") == "small" for g in (meta.get("dropped") or [])
            ) else "no_known_augment"
            report["summary"] = "OCR 有文字，但当前门槛下没有组成本轮卡面"
        else:
            report["code"] = "insufficient_offer"
            report["summary"] = "读到了部分卡名，但票数或置信度还不足以组成本轮卡面"

        if current_min > 0 and current_ratio > 0.006:
            for factor in (0.85, 0.70, 0.55, 0.40):
                threshold = max(6.0, current_min * factor)
                replay_cands, _text, replay_meta = evaluate_offer_lines(
                    lines, augment_index, region_w, threshold
                )
                strong = _dedupe_offer_slots([c for c in replay_cands if (c.get("ocrScore") or 0) >= 0.9])
                if not 2 <= len(strong) <= OFFER_MAX_CARDS:
                    continue
                new_ratio = max(0.006, min(0.02, threshold / screen_h))
                if new_ratio >= current_ratio - 0.0005:
                    continue
                report["code"] = "text_height_too_high"
                report["summary"] = "回放确认字高门槛过高，已找到可组成本轮卡面的较低门槛"
                report["evidence"]["replay"] = {
                    "minTextH": round(threshold, 1),
                    "kept": replay_meta.get("kept"),
                    "candidates": [_candidate_trace(c) for c in strong],
                }
                report["fix"] = {
                    "type": "lower_offer_min_text_h",
                    "from": round(current_ratio, 6),
                    "to": round(new_ratio, 6),
                    "fromPx": round(current_min, 1),
                    "toPx": round(threshold, 1),
                }
                break
        return report


class OfferTracker:
    """海克斯多帧投票。

    OCR 单帧经常只读清 1~2 张卡（错一字得分就掉到 0.9 以下），单帧口径会漏弹；
    这里把最近几帧的命中跨帧合并提高召回，同时保住防误弹口径：

    - 单帧快路径：一轮的首帧 2~4 个不同卡位强命中（>=0.9）→ 立即采纳
    - 跨帧合并：强命中任一帧出现即算；次强命中需 >=2 帧复现；入选 id 还须在最近 2 帧内出现过
    - 同一卡位的别名/模糊名只保留一个；合并出 2~4 个才采纳
    - 一帧 5+ 个不同卡位强命中或合并 >4 个 → 按计分板/列表拒绝
    - 四选一额外要求四个名字同一行且横向足够分散
    - 换轮切断：新帧命中与历史帧完全不相交 → 历史作废，返回 cleared
    - 连续 2 个干净空帧 → 只清投票，卡面展示宽限仍由调用方控制
    """

    STRONG = 0.9
    WEAK = 0.8
    PROMOTE_FRAMES = 2   # 次强命中需复现的帧数
    RECENT_FRAMES = 2    # 入选 id 须在最近 N 帧内出现过
    WINDOW = 9.0         # 帧窗口（秒），约 3 个识别周期
    MAX_FRAMES = 4
    EMPTY_RESET = 2      # 连续空帧多少次清空投票

    def __init__(self):
        self.frames = []  # [(ts, {id: (score, cand)})] 时间升序
        self._empty_streak = 0
        self.last_reason = ""

    def reset(self):
        self.frames = []
        self._empty_streak = 0
        self.last_reason = "reset"

    def snapshot(self):
        return {
            "strong": self.STRONG,
            "weak": self.WEAK,
            "promoteFrames": self.PROMOTE_FRAMES,
            "recentFrames": self.RECENT_FRAMES,
            "windowSeconds": self.WINDOW,
            "maxFrames": self.MAX_FRAMES,
            "emptyStreak": self._empty_streak,
            "lastReason": self.last_reason,
            "frames": [
                {
                    "ts": ts,
                    "hits": [
                        _candidate_trace(c) | {"ocrScore": score}
                        for aid, (score, c) in hits.items()
                    ],
                }
                for ts, hits in self.frames
            ],
        }

    def feed(self, cands, ts=None):
        """喂一帧识别结果，返回 (offer, cleared)。

        offer：本轮可采纳的 2~4 张（带最优 ocrScore），空 = 尚不足或被拒；
        cleared：换轮已发生 → 调用方应立即丢弃陈旧候选（空帧清票不触发）。
        """
        ts = time.time() if ts is None else float(ts)
        # 过期帧先丢（识别暂停/切后台后回来，旧票不许再参与投票）
        self.frames = [(t, h) for (t, h) in self.frames if ts - t <= self.WINDOW]

        hits = {}
        for c in _dedupe_offer_slots(cands or []):
            s = float(c.get("ocrScore") or 0)
            if s >= self.WEAK and c.get("id"):
                hits[c["id"]] = (s, c)
        strong_ids = {i for i, (s, _) in hits.items() if s >= self.STRONG}

        # 一帧 5+ 个不同卡位近精确名：计分板/列表，整帧作废也不动历史
        if len(strong_ids) > OFFER_MAX_CARDS:
            self.last_reason = "too_many_strong"
            return [], False

        if not hits:
            self.last_reason = "no_hits"
            self._empty_streak += 1
            if self._empty_streak >= self.EMPTY_RESET:
                self.frames = []
            return [], False

        self._empty_streak = 0
        cleared = False
        # 换轮切断：新帧命中与历史命中完全不相交 → 换卡/重随/新一轮
        if self.frames:
            hist = set()
            for _, fh in self.frames:
                hist |= set(fh)
            if not (set(hits) & hist):
                self.frames = []
                cleared = True

        # 一轮首帧快路径：2~4 个不同卡位强命中立即采纳
        if not self.frames:
            offer = offer_from(cands)
            if offer:
                self.frames.append((ts, hits))
                self.last_reason = "accepted_fast"
                return offer, cleared

        self.frames.append((ts, hits))
        if len(self.frames) > self.MAX_FRAMES:
            self.frames = self.frames[-self.MAX_FRAMES:]

        merged = {}  # id -> [最优分, cand, 帧数, 曾强命中]
        for _, fh in self.frames:
            for i, (s, c) in fh.items():
                rec = merged.get(i)
                if rec is None:
                    merged[i] = [s, c, 1, s >= self.STRONG]
                else:
                    if s > rec[0]:
                        rec[0], rec[1] = s, c
                    if s >= self.STRONG:
                        rec[3] = True
                    rec[2] += 1
        recent = set()
        for _, fh in self.frames[-self.RECENT_FRAMES:]:
            recent |= set(fh)
        voted = []
        for i, (bs, c, n, ever_strong) in merged.items():
            if i in recent and (ever_strong or n >= self.PROMOTE_FRAMES):
                item = dict(c)
                item["ocrScore"] = round(bs, 3)
                voted.append(item)
        voted = _dedupe_offer_slots(voted)
        if len(voted) > OFFER_MAX_CARDS:
            # 新旧混杂（重随/换卡）只保留最新帧里仍有的；仍不像卡面就整轮拒绝
            newest = set(self.frames[-1][1])
            kept = [v for v in voted if v["id"] in newest]
            if 2 <= len(kept) <= OFFER_MAX_CARDS:
                voted = kept
            else:
                self.last_reason = "mixed_round_rejected"
                return [], cleared
        if len(voted) < OFFER_MAX_CARDS and _pending_weak_slot(
            [c for _score, c in self.frames[-1][1].values()], voted
        ):
            self.last_reason = "waiting_weak_slot"
            return [], cleared
        if 2 <= len(voted) <= OFFER_MAX_CARDS:
            # 跨帧也要横向离散：聊天/计分板竖排名字即使字号调大、被 OCR 拆成
            # 裸名字分到不同帧，合并后仍在同一列，不是并排的卡
            cxs = [v.get("cx") for v in voted]
            if all(x is not None for x in cxs) and max(cxs) - min(cxs) < OFFER_MIN_SPREAD:
                self.last_reason = "narrow_spread"
                return [], cleared
            if len(voted) == OFFER_MAX_CARDS and not _four_card_layout_ok(voted):
                self.last_reason = "four_card_layout_rejected"
                return [], cleared
            voted.sort(key=lambda a: -(a.get("ocrScore") or 0))
            self.last_reason = "accepted_merged"
            return voted, cleared
        self.last_reason = "insufficient_votes"
        return [], cleared

DEFAULT_CONFIG = {
    "dataset": "high",
    "ocrEnabled": True,
    "ocrInterval": 2.0,
    "badCaseCapture": True,
    "region": [0.08, 0.14, 0.84, 0.60],  # 覆盖三/四张卡名；浮窗与聊天区在截屏时涂黑
    "opacity": 0.92,
    "clickThrough": False,
    "theme": "dark",
    "autoOpenBrowser": True,
    "autoOverlay": True,        # 进入英雄选择/对局时自动弹出浮窗
    "autoCloseOverlay": False,  # 默认不自动关，避免 LCU 抖动导致"弹一下就没了"
    "smartShow": True,          # 对局中只在商店打开/海克斯选取时展开，其余时间收成胶囊
    "shopRegion": [0.0, 0.02, 0.72, 0.18],  # 商店顶部标签/搜索栏（屏幕比例），用于判断商店是否打开
    "shopInterval": 2.0,        # 商店状态识别间隔（秒）
    "shopGrace": 4.5,           # 商店关闭后保持展开的宽限，避免识别抖动
    "offerGrace": 10.0,         # 海克斯卡面消失后保持展开的宽限
    "offerMinTextH": 0.011,     # 判卡最小字高（屏幕高度的比例）：挡住聊天/计分板小字误读
    "autoRecord": True,         # 聊天广播「已选择了X」自动记入已选海克斯
    "chatRegion": [0.0, 0.55, 0.32, 0.22],  # 左下聊天区（屏幕比例）
    "chatInterval": 3.0,        # 聊天识别间隔（秒）
    "overlayPosition": "right",  # right / left / center
    "overlayWidth": 400,
    "overlayHeight": 820,
    "overlayCollapsed": True,   # 默认收成小胶囊条，点击才展开
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_FILE.exists():
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    return cfg


def save_config(cfg):
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


class Assistant:
    def __init__(self):
        self.cfg = load_config()
        self.data = AramData(dataset=self.cfg.get("dataset", "high"))
        self.league = LeagueClient()
        self.engine = None
        self.overlay = OverlayWindow()
        self.lock = threading.RLock()
        self._bad_case = BadCaseRecorder(ROOT / "data" / "bad_cases")
        self._bad_case.set_enabled(self.cfg.get("badCaseCapture", True))
        self._bad_case_analyzer = BadCaseAnalyzer()
        self._bad_case_fix = None
        self._bad_case_auto = {
            "autoSaved": 0,
            "lastAutoSaved": "",
            "lastSignature": "",
            "lastSavedAt": 0.0,
            "lastFixAt": 0.0,
            "lastAnalysis": {},
            "lastFix": {},
        }
        self._offer_fail_streak = 0
        self.logs = []
        self.error = ""
        self.ready = False

        self.phase = "None"
        self.live = None
        self.champ_select = None
        self.detected_champion = ""
        self.manual_champion = ""
        self.archetype_override = ""   # 手动指定的出装流派 key，空=自动
        self.selected = []           # 已选海克斯 id
        self.selected_source = {}    # id -> auto / manual，浮窗标来源
        self._chat_done = set()      # 已处理过的聊天广播行，手动删除后不会被旧广播加回
        self.stage_override = 0      # 0 = 自动（按已选数量推断第几次海克斯）
        self.candidates = []         # OCR 识别到的三选一
        self.ocr_text = ""
        self.ocr_error = ""
        self.ocr_meta = {}           # 最近一帧的识别统计（行数/最大字高/被小字挡掉的名字）
        self._ocr_ghost_key = ""     # 上次记录的「小字命中」指纹，避免每帧重复刷日志
        self.ocr_busy = False
        self.last_ocr = 0
        self.last_card_seen = 0
        self.shop_open = False
        self.shop_hit = ""
        self.shop_text = ""
        self.shop_error = ""
        self.shop_epoch = 0          # 每次"关闭 -> 打开"加一，用来区分不同一次逛商店
        self.last_shop_seen = 0
        self.last_shop_ocr = 0
        self._shop_miss = 0
        self.chat_text = ""
        self.chat_error = ""
        self.last_chat_ocr = 0
        self._smart_token = None     # 当前决策标识（海克斯卡面 / 第几次商店），变了才动窗口
        self._smart_collapse = None  # 智能模式下的临时折叠态；None 表示跟随用户配置
        self._offer_tracker = OfferTracker()  # 海克斯选取多帧投票
        self.build_cache = {}
        self.build_cache_key = None
        self.build = {}
        self.started_at = time.time()
        self._overlay_busy = False
        self._auto_overlay_disabled = False
        self._none_since = 0.0
        datafeed.on_net_event = self.log  # 系统代理失效改直连这类事要进日志，否则排查时看不见

    # ---------- 工具 ----------
    def _bad_case_context(self):
        with self.lock:
            selected = []
            for aid in self.selected:
                item = self.engine.aug_by_id.get(aid, {}) if self.engine else {}
                selected.append({
                    "id": aid,
                    "name": item.get("name", aid),
                    "source": self.selected_source.get(aid, ""),
                })
            keys = ("ocrEnabled", "ocrInterval", "region", "offerMinTextH", "chatRegion", "badCaseCapture")
            return {
                "dataVersion": self.data.version,
                "dataDate": self.data.data_date,
                "dataset": self.data.dataset,
                "sampleSize": self.data.sample_size,
                "phase": self.phase,
                "gameTime": round((self.live or {}).get("gameTime", 0), 1),
                "championId": self.champion_id(),
                "championName": self.champion_name(),
                "stage": self.current_stage(),
                "selected": selected,
                "config": {k: copy.deepcopy(self.cfg.get(k, DEFAULT_CONFIG.get(k))) for k in keys},
            }

    def _begin_bad_case_capture(self, source):
        holder = {"frame": None}
        if not self.cfg.get("badCaseCapture", True):
            return None, holder

        def capture(payload):
            try:
                payload = dict(payload)
                payload["source"] = source
                holder["frame"] = self._bad_case.capture(payload, self._bad_case_context())
            except Exception:
                holder["frame"] = None

        return capture, holder

    def _bad_case_status(self):
        status = self._bad_case.status()
        with self.lock:
            status["auto"] = {
                "enabled": bool(self.cfg.get("badCaseCapture", True)),
                "autoSaved": self._bad_case_auto["autoSaved"],
                "lastAutoSaved": self._bad_case_auto["lastAutoSaved"],
                "lastAnalysis": copy.deepcopy(self._bad_case_auto["lastAnalysis"]),
                "lastFix": copy.deepcopy(self._bad_case_auto["lastFix"]),
                "observing": bool(self._bad_case_fix),
            }
        return status

    def _auto_bad_case(self, frame, cands, offer, err, meta, manual=False):
        if frame is None or not self.cfg.get("badCaseCapture", True):
            return
        reason = str((frame.get("trackerAfter") or {}).get("lastReason") or frame.get("outcome") or "")
        ghosts = (meta or {}).get("dropped") or []
        if offer:
            self._offer_fail_streak = 0
            return
        triggered = bool(err) or manual or reason in (
            "too_many_strong", "mixed_round_rejected", "narrow_spread",
            "four_card_layout_rejected",
        ) or any(g.get("why") in ("small", "stack") for g in ghosts)
        if not triggered and reason == "insufficient_votes" and cands:
            self._offer_fail_streak += 1
            triggered = self._offer_fail_streak >= 3
        if not triggered:
            if not cands:
                self._offer_fail_streak = 0
            return

        now = time.time()
        if now - self._bad_case_auto["lastSavedAt"] < 5:
            return
        signature = self._bad_case_analyzer.signature(frame)
        if signature == self._bad_case_auto["lastSignature"] and now - self._bad_case_auto["lastSavedAt"] < 45:
            return
        analysis = self._bad_case_analyzer.analyze(
            copy.deepcopy(frame), self.engine.augments if self.engine else []
        )
        result = self._bad_case.save(
            self._bad_case_context(),
            note="自动采集：" + analysis.get("summary", ""),
            analysis=analysis,
        )
        if not result.get("ok"):
            return
        self._bad_case_auto.update({
            "autoSaved": self._bad_case_auto["autoSaved"] + 1,
            "lastAutoSaved": result["path"],
            "lastSignature": signature,
            "lastSavedAt": now,
            "lastAnalysis": {
                "code": analysis.get("code", ""),
                "summary": analysis.get("summary", ""),
                "path": result["path"],
            },
        })
        self.log("自动采集识别问题：%s" % analysis.get("summary", ""))
        self._maybe_apply_auto_fix(analysis)

    def _maybe_apply_auto_fix(self, analysis):
        fix = (analysis or {}).get("fix") or {}
        if fix.get("type") != "lower_offer_min_text_h" or self._bad_case_fix:
            return
        now = time.time()
        if now - self._bad_case_auto["lastFixAt"] < 60:
            return
        try:
            old_ratio = float(self.cfg.get("offerMinTextH", DEFAULT_CONFIG["offerMinTextH"]))
            new_ratio = float(fix.get("to"))
        except Exception:
            return
        if not 0.006 <= new_ratio < old_ratio <= 0.02:
            return
        self._bad_case_fix = {
            "type": fix["type"],
            "oldRatio": old_ratio,
            "newRatio": new_ratio,
            "startedAt": now,
            "validFrames": 0,
            "successes": 0,
            "failures": 0,
        }
        self.cfg["offerMinTextH"] = new_ratio
        self._offer_tracker.reset()
        self.candidates = []
        self._bad_case_auto["lastFix"] = {
            "status": "observing",
            "from": round(old_ratio, 6),
            "to": round(new_ratio, 6),
            "startedAt": now,
        }
        self.log("自动修复：字高门槛 %.3f → %.3f，正在观察后续识别" % (old_ratio, new_ratio))

    def _observe_auto_fix(self, offer, err, meta):
        fix = self._bad_case_fix
        if not fix or err or not (meta or {}).get("lines"):
            return
        fix["validFrames"] += 1
        if offer:
            fix["successes"] += 1
        elif self._offer_tracker.last_reason in (
            "too_many_strong", "mixed_round_rejected", "narrow_spread",
            "four_card_layout_rejected",
        ):
            fix["failures"] += 1
        now = time.time()
        if fix["successes"] >= 2:
            self.cfg["offerMinTextH"] = fix["newRatio"]
            save_config(self.cfg)
            self._bad_case_fix = None
            self._bad_case_auto["lastFixAt"] = now
            self._bad_case_auto["lastFix"] = {
                "status": "committed",
                "from": round(fix["oldRatio"], 6),
                "to": round(fix["newRatio"], 6),
                "validFrames": fix["validFrames"],
            }
            self.log("自动修复已验证，保留新字高门槛 %.3f" % fix["newRatio"])
            return
        if fix["failures"] >= 2 or fix["validFrames"] >= 6 or now - fix["startedAt"] >= 35:
            self.cfg["offerMinTextH"] = fix["oldRatio"]
            self._offer_tracker.reset()
            self.candidates = []
            self._bad_case_fix = None
            self._bad_case_auto["lastFixAt"] = now
            self._bad_case_auto["lastFix"] = {
                "status": "rolled_back",
                "from": round(fix["oldRatio"], 6),
                "to": round(fix["newRatio"], 6),
                "validFrames": fix["validFrames"],
            }
            self.log("自动修复未通过后续验证，已回滚字高门槛 %.3f" % fix["oldRatio"])

    def log(self, msg):
        line = str(msg)[:220]
        with self.lock:
            self.logs.append({"t": time.strftime("%H:%M:%S"), "msg": line})
            self.logs = self.logs[-40:]
        # 落盘一份：服务重启后历史还在，也供外部监视
        try:
            p = ROOT / "data" / "assistant.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.exists() and p.stat().st_size > 200_000:
                p.write_text("", encoding="utf-8")
            with p.open("a", encoding="utf-8") as f:
                f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))
        except Exception:
            pass

    def init_data(self):
        try:
            self.log("正在同步 ARAMKit 数据 v%s ..." % self.data.version)
            self.engine = Engine(self.data)
            self.data.resource("archetypes")
            self.ready = True
            self.error = ""
            self.log("数据就绪：v%s / %s / %s 场样本" % (
                self.data.version,
                "高分段" if self.data.dataset == "high" else "全分段",
                format(self.data.sample_size, ","),
            ))
        except Exception as exc:
            self.error = "数据同步失败：%s" % str(exc)[:180]
            self.log(self.error)
            # 已有旧数据时保持就绪：同步失败不该让识别/评级整体瘫痪
            if self.engine is not None:
                self.ready = True

    def champion_id(self):
        if self.manual_champion:
            return str(self.manual_champion)
        return str(self.detected_champion or "")

    def champion_name(self):
        cid = self.champion_id()
        if not cid or not self.engine:
            return ""
        c = self.engine.champion_card(cid)
        return (c or {}).get("name", "")

    def current_stage(self):
        """第几次海克斯：手动指定优先，否则按已选数量推断（1~4）。"""
        if self.stage_override:
            return max(1, min(4, int(self.stage_override)))
        return max(1, min(4, len(self.selected) + 1))

    # ---------- 后台轮询 ----------
    def poll_loop(self):
        self.init_data()
        while True:
            try:
                self.poll_once()
            except Exception as exc:
                self.log("轮询异常：%s" % str(exc)[:120])
            time.sleep(1.2)

    GAME_PHASES = ("ChampSelect", "InProgress", "GameStart", "Reconnect")

    def on_phase_change(self, previous, current):
        """客户端一进入选人/对局就自动弹浮窗；空闲只做长宽限期判断，避免抖动误关。"""
        if current != "None":
            self._none_since = 0.0
        if current in self.GAME_PHASES:
            self._smart_token = None  # 阶段切换后重新判断该展开还是收胶囊
        if current == "None":
            self._auto_overlay_disabled = False  # 新一局重新允许自动弹出
            if not self._none_since:
                self._none_since = time.time()
            # LCU 探测偶发失败会让 phase 瞬间变 None，不能立刻关窗或清识别状态
            idle_ok = (
                self.cfg.get("autoCloseOverlay", False)
                and time.time() - self._none_since > 15
                and self.overlay.is_alive()
            )
            if idle_ok:
                with self.lock:
                    self.shop_open = False
                    self.shop_hit = ""
                    self._shop_miss = 0
                    self.candidates = []
                    self._offer_tracker.reset()
                self._smart_token = None
                self._smart_collapse = None
                threading.Thread(target=self.overlay.close, daemon=True).start()
        if not self.cfg.get("autoOverlay", True) or self._auto_overlay_disabled:
            return
        if current in self.GAME_PHASES and not self.overlay.is_alive():
            threading.Thread(target=self._open_overlay_guarded, daemon=True).start()

    def _open_overlay_guarded(self):
        """单飞：自动弹出 / 手动 launch / setCollapsed 共用，杜绝并发开出多个窗口。"""
        with self.lock:
            if self._overlay_busy:
                return True
            self._overlay_busy = True
        try:
            return self.open_overlay_sync()
        finally:
            with self.lock:
                self._overlay_busy = False

    def open_overlay_sync(self):
        """同步打开并返回是否成功（用于一键唤起时给明确反馈）。"""
        if self.overlay.is_alive():
            self.overlay.keep_on_top()
            return True
        collapsed = bool(self.cfg.get("overlayCollapsed", True))
        if self.cfg.get("smartShow", True) and self.phase == "ChampSelect":
            collapsed = False  # 选人就是要看备选席排行，别先弹个胶囊再展开
        if collapsed:
            width, height = COLLAPSED_W, COLLAPSED_H
        else:
            width = int(self.cfg.get("overlayWidth", 400))
            height = int(self.cfg.get("overlayHeight", 820))
        ok = self.overlay.launch(
            "http://127.0.0.1:%d/?overlay=1" % PORT,
            width=width, height=height,
            position=self.cfg.get("overlayPosition", "right"),
        )
        if ok:
            self.overlay.set_opacity(self.cfg.get("opacity", 0.92))
            self.overlay.set_click_through(bool(self.cfg.get("clickThrough")))
            self.overlay.keep_on_top()
            self.log("已弹出浮窗 · %s · 位置 %s · 矩形 %s" % (
                "收起态" if collapsed else "展开态",
                self.cfg.get("overlayPosition", "right"), self.overlay.bounds()))
        else:
            self.log(self.overlay.error)
            # 失败时确保下次点击能重新创建窗口，而不是被"已在运行"挡住
            self.overlay.close()
        return ok

    def poll_once(self):
        phase = self.league.gameflow_phase()
        if phase != self.phase:
            previous = self.phase
            self.phase = phase
            self.log("客户端状态：%s" % phase)
            self.on_phase_change(previous, phase)
        cs = None
        live = None
        if phase == "ChampSelect":
            cs = self.league.champ_select()
        if phase in ("InProgress", "GameStart", "Reconnect", "WaitingForStats", "PreEndOfGame"):
            live = self.league.live_game()
        with self.lock:
            self.champ_select = cs
            self.live = live

        # 解析当前英雄
        cid = ""
        if cs and cs.get("myChampion"):
            cid = str(cs["myChampion"])
        elif live and live.get("me"):
            me = live["me"]
            if self.engine:
                c = self.engine.champion_by_name(me.get("championName", ""))
                cid = c["id"] if c else ""
        if cid and cid != self.detected_champion:
            self.detected_champion = cid
            with self.lock:
                self.selected = []
                self.selected_source = {}
                self._chat_done = set()
                self.candidates = []
                self.build_cache_key = None
                self._offer_tracker.reset()
            self.log("识别到英雄：%s" % self.champion_name())

        self.refresh_state()
        self._apply_smart_visibility()
        # 全屏游戏会不断把自己提到 topmost，浮窗必须周期性重新置顶
        if self.overlay.hwnd:
            self.overlay.keep_on_top()

    def topmost_loop(self):
        """全屏游戏每帧都可能抢占顶层，浮窗需要持续重新置顶。"""
        while True:
            try:
                if self.overlay.hwnd:
                    self.overlay.keep_on_top()
            except Exception:
                pass
            time.sleep(0.3)

    def ocr_loop(self):
        while True:
            time.sleep(0.5)
            try:
                if not self.ready or self.ocr_busy:
                    continue
                aug_on = bool(self.cfg.get("ocrEnabled", True))
                smart_on = bool(self.cfg.get("smartShow", True))
                chat_on = bool(self.cfg.get("autoRecord", True))
                if not aug_on and not smart_on and not chat_on:
                    continue
                if self.phase not in ("InProgress", "GameStart", "Reconnect"):
                    continue
                if not is_game_foreground():
                    continue  # 只认游戏画面；切出去看网页/视频时不识别，也避免误读
                now = time.time()
                aug_due = aug_on and now - self.last_ocr >= float(self.cfg.get("ocrInterval", 2.0))
                shop_due = smart_on and now - self.last_shop_ocr >= float(self.cfg.get("shopInterval", 2.0))
                chat_due = chat_on and now - self.last_chat_ocr >= float(self.cfg.get("chatInterval", 3.0))
                if not aug_due and not shop_due and not chat_due:
                    continue
                self.ocr_busy = True
                try:
                    if aug_due:
                        self._run_augment_ocr()
                    if shop_due:
                        self._run_shop_ocr()
                    if chat_due:
                        self._run_chat_ocr()
                finally:
                    self.ocr_busy = False
                self._apply_smart_visibility()
            except Exception as exc:
                with self.lock:
                    self.ocr_error = str(exc)[:140]
                self.ocr_busy = False

    def _apply_offer_frame(self, cands, err, label, manual=False, capture_frame=None, meta=None):
        """多帧投票采纳/清空候选，自动识别与手动识别共用。返回采纳的 offer。"""
        offer, cleared = [], False
        with self.lock:
            tracker_before = self._offer_tracker.snapshot() if capture_frame is not None else {}
            if not err:
                offer, cleared = self._offer_tracker.feed(cands)
            if offer:
                # 同一组 id 重复采纳时不重排/不换对象，避免浮窗卡片抖动
                if {c.get("id") for c in self.candidates} != {c.get("id") for c in offer}:
                    self.candidates = offer
                self.last_card_seen = time.time()
            elif cleared:
                # 换轮/重随：陈旧卡面立即作废，不等 25s
                self.candidates = []
            elif manual and not err and not any(
                (c.get("ocrScore") or 0) >= 0.8 for c in (cands or [])
            ):
                # 手动识别且画面里连一个像卡名的命中都没有：以当前画面为准，清掉陈旧卡面
                self.candidates = []
                self._offer_tracker.reset()
            elif self.candidates and time.time() - self.last_card_seen > 25:
                self.candidates = []
                self._offer_tracker.reset()
            if capture_frame is not None:
                self._bad_case.finish(
                    capture_frame, cands, offer, cleared, err,
                    tracker_before, self._offer_tracker.snapshot(), self.candidates, meta,
                )
            self._observe_auto_fix(offer, err, meta)
            if capture_frame is not None:
                self._auto_bad_case(capture_frame, cands, offer, err, meta, manual=manual)
        if offer:
            self.log("%s：%s" % (label, " / ".join(x["name"] for x in offer)))
        return offer

    def _min_offer_text_h(self):
        """判卡字高门槛（原图像素）= 屏幕高度 × offerMinTextH。"""
        try:
            ratio = float(self.cfg.get("offerMinTextH", DEFAULT_CONFIG["offerMinTextH"]))
        except Exception:
            ratio = DEFAULT_CONFIG["offerMinTextH"]
        return max(6.0, ratio * screen_size()[1])

    def _offer_exclude(self):
        """判卡截屏涂黑聊天区和浮窗，避免把界面自己的文字读成卡牌。"""
        r = self.cfg.get("chatRegion", DEFAULT_CONFIG["chatRegion"])
        m = 0.01  # 外扩一点，盖住聊天框边缘与内边距
        areas = [(max(0.0, r[0] - m), max(0.0, r[1] - m), r[2] + 2 * m, r[3] + 2 * m)]
        if self.overlay.hwnd and self.overlay.is_alive():
            try:
                rect = self.overlay.bounds()
            except Exception:
                rect = None
            if rect:
                sw, sh = screen_size()
                left, top = max(0, rect[0]), max(0, rect[1])
                right, bottom = min(sw, rect[2]), min(sh, rect[3])
                if right > left and bottom > top:
                    areas.append((left / sw, top / sh, (right - left) / sw, (bottom - top) / sh))
        return areas

    def _apply_ocr_meta(self, meta):
        """记录识别统计，并把被字高/聊天挡掉的海克斯名写进日志（现场校准用）。"""
        with self.lock:
            self.ocr_meta = meta or {}
            ghosts = (meta or {}).get("dropped") or []
        if not ghosts:
            return
        key = "|".join("%s@%s" % (g.get("name"), g.get("h")) for g in ghosts)
        with self.lock:
            if key == self._ocr_ghost_key:
                return
            self._ocr_ghost_key = key
        names = []
        for g in ghosts:
            why = g.get("why")
            tag = {"chat": "聊天行", "stack": "同列竖排"}.get(why) or "小字 %spx" % g.get("h")
            names.append("%s（%s）" % (g.get("name"), tag))
        self.log(
            "忽略非卡面命中：%s，门槛 %.0fpx"
            % (" / ".join(names[:3]), float((meta or {}).get("minH") or 0))
        )

    def _run_augment_ocr(self):
        if not is_game_foreground():
            return
        self.last_ocr = time.time()
        capture, captured = self._begin_bad_case_capture("auto")
        cands, text, err, meta = ocr_detect(
            self.cfg.get("region", DEFAULT_CONFIG["region"]),
            self.engine.augments,
            min_text_h=self._min_offer_text_h(),
            exclude=self._offer_exclude(),
            capture=capture,
        )
        with self.lock:
            self.ocr_text = text[:500] if text else ""
            self.ocr_error = err
        self._apply_ocr_meta(meta)
        self._apply_offer_frame(
            cands, err, "识别到海克斯", capture_frame=captured["frame"], meta=meta
        )

    def _run_shop_ocr(self):
        if not is_game_foreground():
            return
        self.last_shop_ocr = time.time()
        hit, text, err = detect_shop(self.cfg.get("shopRegion", DEFAULT_CONFIG["shopRegion"]))
        with self.lock:
            self.shop_text = text[:400] if text else ""
            self.shop_error = err
            was_open = self.shop_open
            if hit:
                self._shop_miss = 0
                if not self.shop_open:
                    self.shop_epoch += 1
                self.shop_open = True
                self.shop_hit = hit
                self.last_shop_seen = time.time()
            elif not err:
                # 偶发一帧识别不到（动画/遮挡）不算关闭，连续两帧才算
                self._shop_miss += 1
                if self.shop_open and self._shop_miss >= 2:
                    self.shop_open = False
                    self.shop_hit = ""
        if hit and not was_open:
            self.log("检测到商店已打开（命中「%s」）" % hit)
        elif was_open and not self.shop_open:
            self.log("商店已关闭")

    def _run_chat_ocr(self, out_png=None):
        """读聊天里的「已选择了X」广播，把本人的选取自动记入已选。返回 (picks, text, err)。"""
        if not is_game_foreground():
            return [], "", "游戏窗口不在前台"
        self.last_chat_ocr = time.time()
        text, err = detect_chat(
            self.cfg.get("chatRegion", DEFAULT_CONFIG["chatRegion"]), out_png=out_png
        )
        with self.lock:
            self.chat_text = text[:400] if text else ""
            self.chat_error = err
        if err or not text or not self.engine:
            return [], text, err
        me = (self.live or {}).get("me") or {}
        who = [me.get("summonerName", "")]
        card = self.engine.champion_card(self.champion_id())
        if card:
            who += [card.get("name", ""), card.get("title", "")]
        # 同局其它玩家的名字：ARAM 可能同英雄对阵，聊天里出现别人的名字就不是我选的
        others = [
            p.get("summonerName", "")
            for p in ((self.live or {}).get("allies") or []) + ((self.live or {}).get("enemies") or [])
            if p.get("summonerName") and not p.get("self")
        ]
        picks = parse_chat_picks(text, self.engine.augments, who, others)
        added = []
        with self.lock:
            for p in picks:
                key = normalize(p["line"])
                if key in self._chat_done:
                    continue
                self._chat_done.add(key)
                if p["id"] not in self.selected:
                    self.selected.append(p["id"])
                    self.selected_source[p["id"]] = "auto"
                    added.append(p["name"])
            if added:
                self.build_cache_key = None
                # 选取落定即本轮三选一结束：清投票，防残留命中再弹（卡面展示宽限保留）
                self._offer_tracker.reset()
        for name in added:
            self.log("自动记录已选海克斯：%s（聊天广播）" % name)
        return picks, text, err

    def _effective_collapsed(self):
        if self._smart_collapse is not None:
            return bool(self._smart_collapse)
        return bool(self.cfg.get("overlayCollapsed", True))

    def _decision_token(self):
        """当前是否处于决策时刻：英雄选择 / 海克斯选取 / 商店打开。返回标识，空串表示无。"""
        if self.phase == "ChampSelect":
            return "bench"
        now = time.time()
        offer = bool(self.candidates) and now - self.last_card_seen <= float(self.cfg.get("offerGrace", 10))
        shop = self.shop_open and now - self.last_shop_seen <= float(self.cfg.get("shopGrace", 4.5))
        if offer:
            return "offer:" + ",".join(sorted(str(a.get("id")) for a in self.candidates))
        if shop:
            return "shop:%d" % self.shop_epoch
        return ""

    def _apply_smart_visibility(self):
        """智能模式：有决策就展开，没有就收成小胶囊。只在决策切换时动窗口，避免抖动。"""
        if not self.cfg.get("smartShow", True):
            return
        if not self.cfg.get("autoOverlay", True) or self._auto_overlay_disabled:
            return
        if self.phase not in ("ChampSelect", "InProgress", "GameStart", "Reconnect"):
            return
        if not is_game_foreground():
            return  # 游戏不在前台时保持现状：点浮窗/切窗口不会把面板收走
        if not self.overlay.is_alive():
            self._smart_token = None
            return
        token = self._decision_token()
        if token == self._smart_token:
            return
        self._smart_token = token
        collapsed = not token
        previous = self._smart_collapse
        self._smart_collapse = collapsed
        self.overlay.set_collapsed(
            collapsed,
            int(self.cfg.get("overlayWidth", 400)),
            int(self.cfg.get("overlayHeight", 820)),
        )
        if previous is not None and previous != collapsed:
            if token:
                label = {"bench": "英雄选择", "offer": "海克斯选取", "shop": "商店"}[token.split(":")[0]]
                self.log("进入决策时刻：展开浮窗（%s）" % label)
            else:
                self.log("离开商店/选择：浮窗收成小胶囊")

    def force_ocr(self):
        if not self.ready:
            self.log("手动识别失败：数据尚未就绪")
            return {"ok": False, "error": "数据尚未就绪"}
        deadline = time.time() + 3.0
        while self.ocr_busy and time.time() < deadline:
            time.sleep(0.1)  # 自动识别恰好在跑：稍等接手，避免「正在识别中」白点
        if self.ocr_busy:
            self.log("手动识别失败：自动识别占用中")
            return {"ok": False, "error": "正在识别中，请稍候再试"}
        self.ocr_busy = True
        try:
            self.last_ocr = time.time()
            capture, captured = self._begin_bad_case_capture("manual")
            cands, text, err, meta = ocr_detect(
                self.cfg.get("region", DEFAULT_CONFIG["region"]),
                self.engine.augments,
                keep_png=True,
                min_text_h=self._min_offer_text_h(),
                exclude=self._offer_exclude(),
                capture=capture,
            )
            with self.lock:
                self.ocr_text = text[:500] if text else ""
                self.ocr_error = err
            self._apply_ocr_meta(meta)
            offer = self._apply_offer_frame(
                cands, err, "手动识别", manual=True,
                capture_frame=captured["frame"], meta=meta,
            )
            if err:
                self.log("手动识别失败：%s" % err)
            elif not offer and not any((c.get("ocrScore") or 0) >= 0.8 for c in cands):
                n_lines = (meta or {}).get("lines", 0) if isinstance(meta, dict) else 0
                self.log("手动识别：没匹配到卡名（本次 OCR %d 行文字）" % n_lines)
            return {
                "ok": True,
                "candidates": cands,
                "accepted": offer,
                "text": text,
                "error": err,
                "meta": meta,
            }
        except Exception as exc:
            self.log("手动识别失败：%s" % str(exc)[:160])
            return {"ok": False, "error": str(exc)[:160]}
        finally:
            self.ocr_busy = False

    # ---------- 组装状态 ----------
    def refresh_state(self):
        if not self.ready:
            return
        cid = self.champion_id()
        live = self.live or {}
        my_items = tuple((live.get("me") or {}).get("items") or [])
        enemy_sig = tuple(
            (p.get("championName", ""), tuple(p.get("items") or [])) for p in (live.get("enemies") or [])
        )
        key = (cid, tuple(self.selected), self.data.dataset, self.data.version, self.current_stage(), my_items, enemy_sig, self.archetype_override)
        if key != self.build_cache_key:
            try:
                enemies = live.get("enemies") or []
                self.build = self.engine.build(cid, self.selected, enemies, my_items, archetype=self.archetype_override)
                self.build_cache_key = key
            except Exception as exc:
                self.build = {"steps": [], "order": [], "notes": ["出装计算失败：%s" % str(exc)[:100]], "source": ""}
                self.log("出装计算异常：%s" % str(exc)[:120])

    def state(self):
        with self.lock:
            cs = self.champ_select or {}
            live = self.live or {}
            bench_ids = cs.get("bench", [])
            my_id = cs.get("myChampion", 0)
            cid = self.champion_id()
            champions = []
            cards = []
            build = dict(self.build) if self.build else {}
            selected = list(self.selected)
            selected_source = dict(self.selected_source)
            candidates = list(self.candidates)
            phase = self.phase
            logs = list(self.logs[-12:])
            ocr_text = self.ocr_text
            ocr_error = self.ocr_error
        token = self._decision_token()

        result = {
            "ok": True,
            "ready": self.ready,
            "error": self.error,
            "serverTime": time.strftime("%H:%M:%S"),
            "version": self.data.version if self.ready else "",
            "dataDate": self.data.data_date if self.ready else "",
            "sampleSize": self.data.sample_size if self.ready else 0,
            "dataset": self.data.dataset,
            "phase": phase,
            "clientConnected": self.league.connected,
            "clientError": self.league.error,
            "gameTime": round(live.get("gameTime", 0), 0),
            "championId": cid,
            "championName": self.champion_name(),
            "myChampionId": my_id,
            "bench": [],
            "allies": live.get("allies", []),
            "enemies": live.get("enemies", []),
            "candidates": [],
            "selectedAugments": [],
            "build": build,
            "archetypeOverride": self.archetype_override,
            "ocrText": ocr_text,
            "ocrError": ocr_error,
            "ocrMeta": self.ocr_meta,
            "ocrAge": round(time.time() - self.last_ocr, 1) if self.last_ocr else None,
            "offerMinTextH": round(self._min_offer_text_h(), 1),
            "ocrEnabled": bool(self.cfg.get("ocrEnabled", True)),
            "badCaseCapture": self._bad_case_status(),
            "region": self.cfg.get("region", DEFAULT_CONFIG["region"]),
            "opacity": self.cfg.get("opacity", 0.96),
            "clickThrough": bool(self.cfg.get("clickThrough", False)),
            "autoOverlay": bool(self.cfg.get("autoOverlay", True)),
            "theme": self.cfg.get("theme", "dark"),
            "overlayActive": self.overlay.is_alive(),
            "overlayBounds": self.overlay.bounds(),
            "overlayPosition": self.cfg.get("overlayPosition", "right"),
            "overlayCollapsed": self._effective_collapsed(),
            "overlayCollapsedPref": bool(self.cfg.get("overlayCollapsed", True)),
            "overlayError": self.overlay.error,
            "smartShow": bool(self.cfg.get("smartShow", True)),
            "shopOpen": self.shop_open,
            "shopHit": self.shop_hit,
            "shopText": self.shop_text,
            "shopError": self.shop_error,
            "shopRegion": self.cfg.get("shopRegion", DEFAULT_CONFIG["shopRegion"]),
            "autoRecord": bool(self.cfg.get("autoRecord", True)),
            "chatText": self.chat_text,
            "chatError": self.chat_error,
            "chatRegion": self.cfg.get("chatRegion", DEFAULT_CONFIG["chatRegion"]),
            "decision": (
                "bench" if token == "bench" else
                ("offer" if token.startswith("offer") else ("shop" if token else ""))
            ),
            "uiVer": ui_ver(),
            "logs": logs,
            "config": self.cfg,
            "manualMode": bool(self.manual_champion),
            "stage": self.current_stage(),
            "stageMode": int(self.stage_override or 0),
        }
        if not self.ready:
            return result
        E = self.engine
        result["bench"] = [E.champion_card(i) for i in bench_ids if E.champion_card(i)]
        result["bench"].sort(key=lambda c: -(c.get("winRate") or 0))
        if cid:
            c = E.champion_card(cid)
            if c:
                result["champion"] = c
        result["candidates"] = [
            E.augment_card(a["id"], cid, stage=self.current_stage(), selected=selected)
            | {"ocrScore": a.get("ocrScore", 0)}
            for a in candidates
        ]
        result["selectedAugments"] = [
            E.augment_card(a, cid, selected=selected) | {"auto": selected_source.get(str(a)) == "auto"}
            for a in selected
        ]
        result["topChampions"] = E.champions[:12]
        result["topAugments"] = E.augments[:12]
        return result

    # ---------- 自检 ----------
    def _net_check(self):
        """数据源连接：不主动发请求，只报系统代理配置和近期有没有触发过直连回退。
        图标全部空白多半是这里出的问题（Clash 没开但系统代理还指向它）。"""
        try:
            st = datafeed.net_status()
        except Exception as exc:
            return {"key": "network", "label": "外网连接 (data.aramkit.cn)", "ok": False, "detail": str(exc)[:120]}
        detail = "已直连（系统代理不可达，%d 秒后再探测）" % st["directSecondsLeft"] if st["direct"] else (
            "经系统代理 %s" % st["systemProxy"] if st["systemProxy"] else "直连（未启用系统代理）")
        detail += " · 图标已缓存 %d 张" % st["cachedIcons"]
        return {
            "key": "network", "label": "外网连接 (data.aramkit.cn)",
            "ok": self.ready,
            "detail": detail,
            "events": st["events"],
        }

    def diagnose(self):
        import socket
        try:
            from watcher import client_running
        except Exception:
            client_running = lambda: False

        def busy(port):
            s = socket.socket()
            try:
                s.bind(("127.0.0.1", port))
                return False
            except OSError:
                return True
            finally:
                s.close()

        try:
            client_proc = client_running()
        except Exception:
            client_proc = False
        try:
            self.league.probe(force=True)
            lcu_ok = self.league.connected
            lcu_phase = self.league.gameflow_phase() if lcu_ok else "None"
            lcu_port = self.league.port
            lcu_source = self.league.source
        except Exception as exc:
            lcu_ok, lcu_phase, lcu_port, lcu_source = False, "None", None, str(exc)[:80]
        try:
            live = self.league.live_game()
            live_ok = bool(live)
        except Exception:
            live_ok = False

        checks = [
            {
                "key": "watcher", "label": "开机守护进程", "ok": busy(8766),
                "detail": "127.0.0.1:8766 已占用" if busy(8766) else "未运行；双击 setup_autostart.bat 启动",
            },
            {
                "key": "service", "label": "助手本地服务", "ok": busy(8765),
                "detail": "http://127.0.0.1:8765/ 可访问" if busy(8765) else "未运行",
            },
            {
                "key": "process", "label": "英雄联盟客户端进程", "ok": client_proc,
                "detail": "已检测到 LeagueClientUx.exe" if client_proc else "未检测到，请先启动并登录客户端",
            },
            {
                "key": "lcu", "label": "客户端数据接口 (LCU)", "ok": lcu_ok,
                "detail": ("已连接 · 端口 %s · 凭据来源 %s · 阶段 %s" % (lcu_port, lcu_source, lcu_phase))
                if lcu_ok else (self.league.error or "凭据获取失败"),
            },
            {
                "key": "live", "label": "对局内数据 (Live Client Data)", "ok": live_ok,
                "detail": "正在对局，可读取英雄与阵容" if live_ok else "当前不在对局中（选人阶段也正常）",
            },
            {
                "key": "overlay", "label": "置顶浮窗", "ok": self.overlay.is_alive(),
                "detail": "浮窗已打开" if self.overlay.is_alive() else ("未打开；进入选人/对局会自动弹出，或点下方按钮测试"
                                                          if lcu_phase in self.GAME_PHASES else "未打开；当前在大厅"),
            },
            self._net_check(),
        ]
        return {
            "ok": True,
            "ready": all(c["ok"] for c in checks[:4]),
            "phase": lcu_phase,
            "autoOverlay": bool(self.cfg.get("autoOverlay", True)),
            "checks": checks,
            "hint": (
                "当前阶段 %s：%s" % (
                    lcu_phase,
                    "应该自动弹浮窗了；若没看到，点「立即弹出浮窗」。" if lcu_phase in self.GAME_PHASES
                    else "大厅阶段按设计不弹浮窗，排队进选人后才会出现。",
                )
            ),
        }

    # ---------- 操作 ----------
    def control(self, body):
        action = body.get("action", "")
        value = body.get("value")
        if action == "setChampion":
            self.manual_champion = str(value or "")
            self.build_cache_key = None
            self.log("手动设定英雄：%s" % (self.champion_name() or "已清除"))
        elif action == "clearManual":
            self.manual_champion = ""
            self.build_cache_key = None
            self.log("恢复自动识别英雄")
        elif action == "addAugment":
            aid = str(value)
            if aid and aid not in self.selected:
                self.selected.append(aid)
                self.selected_source[aid] = "manual"
                self.build_cache_key = None
                self.log("已选海克斯：%s" % (self.engine.aug_by_id.get(aid, {}).get("name", aid) if self.engine else aid))
        elif action == "removeAugment":
            aid = str(value)
            if aid in self.selected:
                self.selected.remove(aid)
                self.selected_source.pop(aid, None)
                self.build_cache_key = None
        elif action == "clearAugments":
            self.selected = []
            self.selected_source = {}
            self.build_cache_key = None
        elif action == "setAutoRecord":
            self.cfg["autoRecord"] = bool(value)
            save_config(self.cfg)
            self.log("自动记录已选海克斯（聊天识别）：%s" % ("开启" if self.cfg["autoRecord"] else "关闭"))
        elif action == "setChatRegion":
            if isinstance(value, list) and len(value) == 4:
                self.cfg["chatRegion"] = [float(v) for v in value]
                save_config(self.cfg)
                self.log("已更新聊天识别区域")
        elif action == "testChat":
            if not self.ready:
                return {"ok": False, "error": "数据尚未就绪"}
            if not is_game_foreground():
                return {"ok": False, "error": "游戏窗口不在前台：请先切回游戏（聊天里有选取广播时）再点测试"}
            picks, text, err = self._run_chat_ocr(out_png=str(ROOT / "data" / "_chat_test.png"))
            return {"ok": True, "picks": picks, "text": text[:500], "error": err}
        elif action == "setDataset":
            if value in ("all", "high"):
                self.cfg["dataset"] = value
                self.data.set_dataset(value)
                self.build_cache_key = None
                save_config(self.cfg)
                self.log("切换数据集：%s" % ("高分段" if value == "high" else "全分段"))
        elif action == "setStage":
            try:
                self.stage_override = max(0, min(4, int(value or 0)))
            except Exception:
                self.stage_override = 0
            self.build_cache_key = None
            self.log("海克斯阶段：%s" % ("自动（第 %d 次）" % self.current_stage() if not self.stage_override else "第 %d 次" % self.stage_override))
        elif action == "setArchetype":
            self.archetype_override = str(value or "")
            self.build_cache_key = None
            name = self.engine.data.archetype_name(self.archetype_override) if self.engine and self.archetype_override else ""
            self.log("出装流派：%s" % (name or self.archetype_override or "自动"))
        elif action == "setOcr":
            self.cfg["ocrEnabled"] = bool(value)
            save_config(self.cfg)
        elif action == "setBadCaseCapture":
            enabled = bool(value)
            self.cfg["badCaseCapture"] = enabled
            self._bad_case.set_enabled(enabled)
            save_config(self.cfg)
            self.log("识别问题采集：%s" % ("开启" if enabled else "关闭"))
        elif action == "saveBadCase":
            frame = self._bad_case.latest()
            analysis = self._bad_case_analyzer.analyze(
                frame, self.engine.augments if self.engine else []
            ) if frame else {}
            result = self._bad_case.save(
                self._bad_case_context(), note=str(body.get("note") or "")[:500],
                analysis=analysis,
            )
            if result.get("ok"):
                self._bad_case_auto["lastAnalysis"] = {
                    "code": analysis.get("code", ""),
                    "summary": analysis.get("summary", ""),
                    "path": result["path"],
                }
                self.log("已保存识别问题：%s（%d 帧）" % (result["path"], result["frames"]))
                self._maybe_apply_auto_fix(analysis)
            return result
        elif action == "setSmartShow":
            self.cfg["smartShow"] = bool(value)
            self._smart_token = None
            self._smart_collapse = None
            save_config(self.cfg)
            self.log("智能模式（只在商店/海克斯时展开）：%s" % ("开启" if self.cfg["smartShow"] else "关闭"))
        elif action == "setShopRegion":
            if isinstance(value, list) and len(value) == 4:
                self.cfg["shopRegion"] = [float(v) for v in value]
                save_config(self.cfg)
                self.log("已更新商店识别区域")
        elif action == "testShop":
            if not is_game_foreground():
                return {"ok": False, "error": "游戏窗口不在前台：请先切回游戏、打开商店，再点测试"}
            hit, text, err = detect_shop(
                self.cfg.get("shopRegion", DEFAULT_CONFIG["shopRegion"]),
                out_png=str(ROOT / "data" / "_shop_test.png"),
            )
            with self.lock:
                self.shop_text = text[:400] if text else ""
                self.shop_error = err
                if hit:
                    self._shop_miss = 0
                    if not self.shop_open:
                        self.shop_epoch += 1
                    self.shop_open = True
                    self.shop_hit = hit
                    self.last_shop_seen = time.time()
                elif not err:
                    self.shop_open = False
                    self.shop_hit = ""
                    self._shop_miss = 0
            self._apply_smart_visibility()
            return {"ok": True, "open": bool(hit), "hit": hit, "text": text[:500], "error": err}
        elif action == "setRegion":
            if isinstance(value, list) and len(value) == 4:
                self.cfg["region"] = [float(v) for v in value]
                save_config(self.cfg)
                self.log("已更新识别区域")
        elif action == "setTheme":
            self.cfg["theme"] = "light" if value == "light" else "dark"
            save_config(self.cfg)
        elif action == "setOpacity":
            self.cfg["opacity"] = float(value)
            self.overlay.set_opacity(value)
            save_config(self.cfg)
        elif action == "setClickThrough":
            self.cfg["clickThrough"] = bool(value)
            self.overlay.set_click_through(bool(value))
            save_config(self.cfg)
        elif action == "setAutoOverlay":
            self.cfg["autoOverlay"] = bool(value)
            self._auto_overlay_disabled = False
            self._smart_token = None
            save_config(self.cfg)
            self.log("随对局自动弹浮窗：%s" % ("开启" if self.cfg["autoOverlay"] else "关闭"))
        elif action == "setOverlayPosition":
            if value in ("left", "center", "right"):
                self.cfg["overlayPosition"] = value
                if self.overlay.is_alive():
                    self.overlay.set_collapsed(
                        self._effective_collapsed(),
                        int(self.cfg.get("overlayWidth", 400)),
                        int(self.cfg.get("overlayHeight", 820)),
                    )
                    self.overlay.place(value)
                save_config(self.cfg)
                self.log("浮窗位置：%s" % value)
        elif action == "setCollapsed":
            collapsed = bool(value)
            self.cfg["overlayCollapsed"] = collapsed
            if self.cfg.get("smartShow", True) and self.phase in ("ChampSelect", "InProgress", "GameStart", "Reconnect"):
                # 用户手动收起/展开优先于智能模式，本决策时刻内不再自动改回去
                self._smart_collapse = collapsed
                self._smart_token = self._decision_token()
            save_config(self.cfg)
            if self.overlay.is_alive():
                self.overlay.set_collapsed(
                    collapsed,
                    int(self.cfg.get("overlayWidth", 400)),
                    int(self.cfg.get("overlayHeight", 820)),
                )
                self.overlay.keep_on_top()
            else:
                # 窗口不在：后台单飞打开（launch 会先收养已存在的窗口），立即返回不阻塞 UI
                threading.Thread(target=self._open_overlay_guarded, daemon=True).start()
            self.log("浮窗：%s" % ("收起" if collapsed else "展开"))
            self.refresh_state()
            return {"ok": True, "collapsed": collapsed}
        elif action in ("launchOverlay", "testOverlay"):
            if action == "testOverlay":
                self._auto_overlay_disabled = False
                # 一键唤起脚本要同步结果；同样走单飞锁，避免和自动弹出撞车
                ok = self._open_overlay_guarded()
                if not ok:
                    return {"ok": False, "error": self.overlay.error or "浮窗启动失败"}
            else:
                # 控制台按钮：异步打开，立即返回，UI 靠轮询看到窗口出现
                threading.Thread(target=self._open_overlay_guarded, daemon=True).start()
        elif action == "redetect":
            self.league.probe(force=True)
            phase = self.league.gameflow_phase()
            self.log("重新检测客户端：%s / %s" % (
                "已连接" if self.league.connected else "未连接", phase))
            self.on_phase_change("None", phase)
        elif action == "closeOverlay":
            self.overlay.close()
            # 用户手动关闭后，本局不再反复自动弹出
            if body.get("fromUser"):
                self._auto_overlay_disabled = True
            self.log("已关闭浮窗")
        elif action == "quit":
            self.overlay.close()
            self.log("收到退出指令，服务正在关闭")
            threading.Thread(target=_shutdown_server, daemon=True).start()
        elif action == "refresh":
            if not self.engine:
                self.ready = False
            self.build_cache_key = None

            def _resync():
                # 先识别再同步：识别不依赖新数据，网络慢/失败不该拖住识别
                try:
                    self.force_ocr()
                except Exception:
                    pass
                self.init_data()

            threading.Thread(target=_resync, daemon=True).start()
            self.log("正在重新识别并同步数据...")
        else:
            return {"ok": False, "error": "未知操作 %s" % action}
        self.refresh_state()
        return {"ok": True}


ASSISTANT = Assistant()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _icon(self, url):
        """图标转发：见 datafeed「图标本地缓存」。命中磁盘缓存的请求不碰网络。"""
        if not datafeed.is_icon_url(url):
            return self._send(404, {"ok": False, "error": "not an icon url"})
        cf = datafeed.icon_cache_path(url)
        if cf.is_file():
            return self._send(200, cf.read_bytes(), datafeed.ICON_TYPES.get(cf.suffix, "application/octet-stream"),
                              cache="max-age=604800")
        try:
            raw, ctype = datafeed.fetch_icon(url)
        except Exception as exc:
            return self._send(502, {"ok": False, "error": "icon unavailable: %s" % str(exc)[:120]},
                              cache="no-store")
        return self._send(200, raw, ctype or "application/octet-stream", cache="max-age=604800")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                html = UI_FILE.read_bytes().replace(b"__UI_VER__", ui_ver().encode("ascii"))
                return self._send(200, html, "text/html; charset=utf-8")
            if path == "/api/state":
                return self._send(200, ASSISTANT.state())
            if path == "/api/search":
                q = qs.get("q", [""])[0]
                kind = qs.get("kind", ["all"])[0]
                if not ASSISTANT.engine:
                    return self._send(200, {"ok": True, "results": []})
                return self._send(200, {"ok": True, "results": ASSISTANT.engine.search(q, kind)})
            if path == "/api/health":
                # app 字段是端口归属标记：别的程序占了 8765 时，
                # portguard.probe() 靠它区分「自己人」和「外来户」
                return self._send(200, {"ok": True, "app": portguard.APP_ID})
            if path == "/api/diagnose":
                return self._send(200, ASSISTANT.diagnose())
            if path == "/api/icon":
                return self._icon(qs.get("u", [""])[0])
            if path.startswith("/ui/"):
                f = UI_DIR / path[4:]
                if f.is_file():
                    import mimetypes

                    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                        ctype += "; charset=utf-8"
                    return self._send(200, f.read_bytes(), ctype)
            return self._send(404, {"ok": False, "error": "not found"})
        except Exception as exc:
            return self._send(500, {"ok": False, "error": str(exc)[:200]})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw or b"{}")
        except Exception:
            body = {}
        try:
            if parsed.path == "/api/control":
                return self._send(200, ASSISTANT.control(body))
            if parsed.path == "/api/ocr":
                return self._send(200, ASSISTANT.force_ocr())
            if parsed.path == "/api/refresh":
                ASSISTANT.control({"action": "refresh"})
                return self._send(200, {"ok": True})
            return self._send(404, {"ok": False, "error": "not found"})
        except Exception as exc:
            traceback.print_exc()
            return self._send(500, {"ok": False, "error": str(exc)[:200]})


def _shutdown_server():
    if SERVER is not None:
        SERVER.shutdown()


def _port_conflict_report(kind):
    """端口被占时把原因落到日志 + 控制台。

    服务常由 pythonw 无窗口拉起，stdout 已被重定向到 devnull，
    所以必须写文件，否则冲突会完全静默（这正是今天排查半天的主因）。
    """
    who = "其他程序" if kind == portguard.FOREIGN else "另一个助手实例"
    msg = (
        "端口 %d 已被%s占用，助手无法启动。\n"
        "占用方不是 ARAM 助手（常见元凶：别的工具起的 `python -m http.server %d`）。\n"
        "处理：关掉那个程序（或在任务管理器结束它），再重新双击「启动助手.bat」。\n"
    ) % (PORT, who, PORT)
    print(msg)
    try:
        log = ROOT / "data" / "port_conflict.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), msg.replace("\n", " ")))
    except Exception:
        pass


def _open_existing_console(url):
    print("助手已在运行，直接打开控制台：%s" % url)
    if not os.environ.get("ARAM_NO_BROWSER"):
        webbrowser.open(url)
    return 0


def main():
    global SERVER
    os.chdir(ROOT)
    url = "http://127.0.0.1:%d/" % PORT

    # 先探测端口归属：自己的另一个实例 -> 直接开控制台；
    # 别人的程序 -> 明确报错退出，绝不静默共存（共存时请求会被对方接走）
    kind = portguard.probe(PORT)
    if kind == portguard.SELF:
        return _open_existing_console(url)
    if kind == portguard.FOREIGN:
        _port_conflict_report(portguard.FOREIGN)
        return 3

    try:
        server = portguard.make_server(PORT, Handler)
    except portguard.PortBusy as exc:
        if exc.kind == portguard.SELF:
            return _open_existing_console(url)
        _port_conflict_report(exc.kind)
        return 3
    except OSError as exc:
        kind = portguard.probe(PORT)
        if kind == portguard.SELF:
            return _open_existing_console(url)
        print("启动本地服务失败：%s" % exc)
        return 1
    SERVER = server
    threading.Thread(target=ASSISTANT.poll_loop, daemon=True).start()
    threading.Thread(target=ASSISTANT.ocr_loop, daemon=True).start()
    threading.Thread(target=ASSISTANT.topmost_loop, daemon=True).start()
    print("=" * 58)
    print("  ARAM 海克斯大乱斗实时助手")
    print("  控制台: " + url)
    print("  数据源: ARAMKit (data.aramkit.cn) 官方公开统计 JSON")
    print("  关闭: 在本窗口按 Ctrl+C")
    print("=" * 58)
    if ASSISTANT.cfg.get("autoOpenBrowser", True) and not os.environ.get("ARAM_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")
    finally:
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main() or 0)
