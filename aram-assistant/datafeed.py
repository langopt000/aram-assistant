# -*- coding: utf-8 -*-
"""ARAMKit 官方 JSON 数据源。

站点 aramkit.cn 的前端直接消费 data.aramkit.cn 上的静态 JSON；
这里复用同一套公开数据（无需登录、无需 key），并做本地磁盘缓存。

可用数据：
  data/versions.json                         版本清单
  {resourcePath}/{locale}/resources/*.json   中文名称 / 图标 / 稀有度
  {dataPath}/stats/{dataset}/*-rankings.json 英雄、海克斯、装备排行
  {dataPath}/stats/{dataset}/champion-details/{id}.json                英雄详情
  {dataPath}/stats/{dataset}/champion-details/{id}-single-augments.json  按单个海克斯拆分的出装
  {dataPath}/stats/{dataset}/augment-details/{id}.json                 海克斯详情
"""

import gzip
import hashlib
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://data.aramkit.cn"
BASE_HOST = "data.aramkit.cn"
LOCALE = "zh-CN"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "data" / "cache"
CACHE.mkdir(parents=True, exist_ok=True)

_SSL = ssl.create_default_context()
_SSL.check_hostname = False
_SSL.verify_mode = ssl.CERT_NONE

_lock = threading.Lock()
_MEM = {}          # path -> (fetched_at, obj)  进程内解析缓存，避免每次轮询重读大 JSON
_MEM_LOCK = threading.Lock()

# 装备 categories -> 中文标签，用来说明「这件装备管什么」
CAT_CN = {
    "Armor": "护甲",
    "SpellBlock": "魔抗",
    "MagicResist": "魔抗",
    "Health": "生命",
    "Damage": "攻击",
    "SpellDamage": "法强",
    "AbilityHaste": "急速",
    "CooldownReduction": "急速",
    "AttackSpeed": "攻速",
    "CriticalStrike": "暴击",
    "LifeSteal": "吸血",
    "SpellVamp": "吸血",
    "ArmorPenetration": "穿甲",
    "MagicPenetration": "法穿",
    "Tenacity": "韧性",
    "Mana": "法力",
    "ManaRegen": "回蓝",
    "HealthRegen": "回血",
    "Boots": "鞋子",
    "OnHit": "命中",
    "Slow": "减速",
    "Aura": "光环",
    "Active": "主动",
    "Vision": "视野",
    "Consumable": "消耗品",
}


_HEADERS = {
    "User-Agent": UA,
    "Accept-Encoding": "gzip",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Origin": "https://aramkit.cn",
    "Referer": "https://aramkit.cn/",
}
_ICON_HEADERS = {"User-Agent": UA, "Accept-Encoding": "gzip", "Referer": "https://aramkit.cn/"}

# 系统代理（Windows「设置 → 代理」，Clash 等工具会写）不可达时，到这个时间点之前一律直连；到期后
# 重新按系统代理走，代理恢复了就自动切回去。
_DIRECT_TTL = 600
_direct_until = 0.0   # 0 = 没有在直连期；非 0 = 期间直连、到期后先探代理端口
_probe_lock = threading.Lock()
_net_lock = threading.Lock()
_net_events = []       # 最近的网络回退记录，给自检面板看
on_net_event = None    # 可选回调 fn(msg)，app 启动时接上自己的日志


def _note(msg):
    with _net_lock:
        _net_events.append("%s %s" % (time.strftime("%H:%M:%S"), msg))
        del _net_events[:-8]
    cb = on_net_event
    if cb:
        try:
            cb(msg)
        except Exception:
            pass


def _system_proxy():
    try:
        p = urllib.request.getproxies()
    except Exception:
        return ""
    return p.get("https") or p.get("http") or ""


def _opener(direct):
    handlers = [urllib.request.HTTPSHandler(context=_SSL)]
    if direct:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _proxy_alive(proxy, timeout=1.5):
    """只探系统代理的端口能不能建立 TCP 连接，不发包。

    Clash 一类的本地代理在运行时就接受连接；端口没人听会立刻被拒；指向不可达地址的黑洞型代理
    会挂住，所以必须带短超时。地址解析不出来时按「活着」处理，交给正常请求路径去判断。
    """
    try:
        p = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
        host, port = p.hostname, p.port or (443 if p.scheme == "https" else 80)
        if not host:
            return True
    except Exception:
        return True
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _window_expired():
    """直连期到期时判断接下来走哪条路（可能顺手续期）。只有第一个到这里的线程做探测，其余等结果。"""
    global _direct_until
    if not _direct_until or time.time() < _direct_until:
        return  # 从没回退过，或还在直连期内
    with _probe_lock:
        if not _direct_until or time.time() < _direct_until:
            return
        proxy = _system_proxy()
        if not proxy:
            _direct_until = 0.0  # 用户把系统代理关了：直连本来就是现在的系统配置，不用再记着
            return
        if not _proxy_alive(proxy):
            _direct_until = time.time() + _DIRECT_TTL
            _note("系统代理 %s 仍不可达，继续直连 %d 分钟" % (proxy, _DIRECT_TTL // 60))
        else:
            _direct_until = 0.0
            _note("系统代理 %s 已恢复，恢复经代理访问" % proxy)


def _open(url, headers, timeout):
    """请求 url 并返回响应。

    Python 在 Windows 上会沿用系统代理；Clash 没开（或已退出但代理开关还开着）时，带代理的请求在
    连接层直接被拒。实测这种状态下数据同步要重试到超时才回落旧缓存，启动要等 68 秒。
    所以连接层失败且本机确实配了系统代理时，改为直连再试一次；直连通了就在 _DIRECT_TTL 内直连，
    到期后先探一下代理端口（见 _window_expired）再决定走哪边。

    每次尝试都新建请求对象：代理处理器会原地改写它（host 换成代理、补隧道目标），复用的话
    第二次「直连」仍然会连到那个坏代理上。
    """
    global _direct_until
    _window_expired()
    direct = time.time() < _direct_until
    if direct:
        try:
            return _opener(True).open(urllib.request.Request(url, headers=headers), timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except Exception:
            _direct_until = 0.0  # 直连也不通了（比如换了网络）：下一个请求重新两边都试
            raise
    try:
        return _opener(False).open(urllib.request.Request(url, headers=headers), timeout=timeout)
    except urllib.error.HTTPError:
        raise  # 连上了但对端返回错误状态：与代理无关，按原样抛出
    except Exception as first:
        if not _system_proxy():
            raise
        try:
            resp = _opener(True).open(urllib.request.Request(url, headers=headers), timeout=timeout)
        except Exception:
            raise first  # 直连也不通：抛最初那个错，别把真实原因（比如断网）吞掉
        _direct_until = time.time() + _DIRECT_TTL
        _note("系统代理 %s 不可达（%s），改为直连，%d 分钟后再探测" % (
            _system_proxy(), type(first).__name__, _DIRECT_TTL // 60))
        return resp


def _http(path, timeout=25):
    url = BASE + "/" + path.lstrip("/")
    with _open(url, _HEADERS, timeout) as resp:
        raw = resp.read()
        enc = (resp.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip":
            raw = gzip.decompress(raw)
        elif enc == "zstd":
            raw = _zstd_decompress(raw)
        elif enc == "br":
            raw = _brotli_decompress(raw)
    return raw


def _zstd_decompress(raw):
    """上游 CDN 现在无视 Accept-Encoding 强制返回 zstd（2026-12 起），必须本地解压。

    优先用 zstandard；没有就退到 Python 3.14+ 标准库 compression.zstd；再没有就明确报错，
    免得把二进制当 UTF-8 解出「'utf-8' codec can't decode byte 0xb5」这种看不出原因的错。
    """
    try:
        import zstandard
    except ImportError:
        pass
    else:
        import io
        # 流式读取：CDN 给的是完整帧，zstandard 也能直接解；用流式接口兼容多帧拼接
        with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw)) as r:
            return r.read()
    try:
        from compression import zstd as _stdlib_zstd
    except ImportError:
        pass
    else:
        return _stdlib_zstd.decompress(raw)
    raise RuntimeError(
        "上游返回 zstd 压缩内容，但本机没有 zstd 解压库；请执行 python -m pip install zstandard"
    )


def _brotli_decompress(raw):
    """上游对部分文件（英雄单海克斯详情等）返回 br 压缩，同样需要本地解压。"""
    try:
        import brotli
    except ImportError:
        pass
    else:
        return brotli.decompress(raw)
    try:
        from compression import brotli as _stdlib_brotli
    except ImportError:
        pass
    else:
        return _stdlib_brotli.decompress(raw)
    raise RuntimeError(
        "上游返回 brotli 压缩内容，但本机没有 brotli 解压库；请执行 python -m pip install brotli"
    )


def net_status():
    """自检面板用：系统代理配置、当前是否在直连、图标缓存数量。"""
    proxy = _system_proxy()
    left = _direct_until - time.time()
    return {
        "systemProxy": proxy,
        "direct": left > 0,
        "directSecondsLeft": max(0, int(left)) if left > 0 else 0,
        "cachedIcons": icon_cache_count(),
        "events": list(_net_events),
    }


def _cache_path(key):
    return CACHE / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")


# ---------- 图标本地缓存 ----------
# 浮窗里的图片地址都在 data.aramkit.cn 上。浮窗用的是每次启动都重建的浏览器配置，没有缓存，
# 每局都要重新下几十张；系统代理一出问题就整面空白。所以统一由本地服务转发并落盘：
# 图片地址带内容哈希，内容不会变，缓存永久有效。
ICON_CACHE = CACHE / "icons"
ICON_TYPES = {
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}


def is_icon_url(url):
    """只接受数据源站 /assets/ 下的图片，别让这个口子变成通用代理。"""
    try:
        p = urllib.parse.urlparse(url)
    except Exception:
        return False
    return p.scheme == "https" and p.netloc == BASE_HOST and p.path.startswith("/assets/")


def icon_cache_path(url):
    ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if ext not in ICON_TYPES:
        ext = ".img"
    return ICON_CACHE / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ext)


def icon_cache_count():
    try:
        return sum(1 for _ in ICON_CACHE.iterdir())
    except Exception:
        return 0


def fetch_icon(url, timeout=10):
    """取一张图标，返回 (内容, Content-Type)。上游失败但有旧缓存时返回旧缓存；都没有则抛异常。"""
    if not is_icon_url(url):
        raise ValueError("not an icon url")
    cf = icon_cache_path(url)
    try:
        with _open(url, _ICON_HEADERS, timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ctype or ctype == "application/octet-stream":
            ctype = ICON_TYPES.get(cf.suffix, "application/octet-stream")
        if raw:
            try:
                ICON_CACHE.mkdir(parents=True, exist_ok=True)
                tmp = cf.with_suffix(cf.suffix + ".tmp")
                tmp.write_bytes(raw)
                tmp.replace(cf)
            except Exception:
                pass  # 缓存写不进去不影响显示
            return raw, ctype
    except Exception:
        if cf.is_file():
            return cf.read_bytes(), ICON_TYPES.get(cf.suffix, "application/octet-stream")
        raise


def fetch_json(path, ttl=21600, force=False):
    """下载并缓存 JSON。ttl 单位秒；离线时返回过期缓存。"""
    path = path.lstrip("/")
    cf = _cache_path(path)
    now = time.time()
    if not force:
        with _MEM_LOCK:
            hit = _MEM.get(path)
        if hit and now - hit[0] < ttl:
            return hit[1]
    with _lock:
        if not force and cf.exists():
            age = now - cf.stat().st_mtime
            if age < ttl:
                try:
                    data = json.loads(cf.read_text(encoding="utf-8"))
                    with _MEM_LOCK:
                        _MEM[path] = (now, data)
                    return data
                except Exception:
                    pass
        last_error = None
        for attempt in range(3):
            try:
                raw = _http(path, timeout=25 if attempt == 0 else 15)
                data = json.loads(raw)
                tmp = cf.with_suffix(".tmp")
                tmp.write_bytes(raw)
                tmp.replace(cf)
                with _MEM_LOCK:
                    _MEM[path] = (now, data)
                return data
            except Exception as exc:  # 网络抖动 / TLS / 限流
                last_error = exc
                time.sleep(0.6 * (attempt + 1))
        if cf.exists():
            try:
                data = json.loads(cf.read_text(encoding="utf-8"))
                # 断网时也放进内存：否则每 1.2s 轮询都会重试网络
                with _MEM_LOCK:
                    _MEM[path] = (now, data)
                return data
            except Exception:
                pass
        raise RuntimeError("无法获取 %s: %s" % (path, last_error))


def _tooltip_text(meta):
    """把 tooltip 的富文本 blocks 拍平成纯文本（保留原文，不翻译）。"""
    parts = []
    for block in (meta.get("tooltip") or {}).get("blocks") or []:
        line = "".join(str(s.get("text", "")) for s in (block.get("spans") or []))
        line = line.strip()
        if line:
            parts.append(line)
    return " ".join(parts)


class AramData:
    def __init__(self, dataset="high", locale=LOCALE):
        self.dataset = dataset if dataset in ("all", "high") else "high"
        self.locale = locale
        self._versions = None
        self._version_row = None
        self._res = {}
        self._detail = {}
        self._single = {}
        self._aug_detail = {}

    # ---------- 版本 ----------
    @property
    def versions(self):
        if self._versions is None:
            self._versions = fetch_json("data/versions.json", ttl=43200)
        return self._versions

    @property
    def version_row(self):
        if self._version_row is None:
            latest = self.versions.get("latest")
            rows = self.versions.get("versions", [])
            self._version_row = next(
                (v for v in rows if v.get("version") == latest), rows[0] if rows else {}
            )
        return self._version_row

    @property
    def version(self):
        return self.version_row.get("version", "?")

    @property
    def data_date(self):
        return self.version_row.get("dataDate", "")

    @property
    def sample_size(self):
        key = "highMatches" if self.dataset == "high" else "allMatches"
        return self.version_row.get(key, 0)

    def set_dataset(self, dataset):
        if dataset in ("all", "high") and dataset != self.dataset:
            self.dataset = dataset
            self._detail.clear()
            self._single.clear()
            self._aug_detail.clear()

    # ---------- 资源（名称 / 图标） ----------
    def resource(self, kind):
        if kind not in self._res:
            path = "%s/%s/resources/%s.json" % (
                self.version_row.get("resourcePath", ""),
                self.locale,
                kind,
            )
            self._res[kind] = fetch_json(path, ttl=86400)
        return self._res[kind]

    def asset_url(self, rel):
        if not rel:
            return ""
        if rel.startswith("http"):
            return rel
        return BASE + "/" + rel.lstrip("/")

    def name_of(self, kind, rid):
        row = self.resource(kind).get(str(rid))
        if not row:
            return str(rid)
        return row.get("name") or row.get("title") or str(rid)

    def icon_of(self, kind, rid):
        row = self.resource(kind).get(str(rid))
        return self.asset_url(row.get("icon")) if row else ""

    def augment_meta(self, rid):
        return self.resource("augments").get(str(rid), {})

    def champion_meta(self, rid):
        return self.resource("champions").get(str(rid), {})

    def item_meta(self, rid):
        return self.resource("items").get(str(rid), {})

    def item_text(self, rid):
        """装备说明纯文本，用于识别「重伤」这类没有 category 的效果。"""
        return _tooltip_text(self.item_meta(rid))

    def augment_text(self, rid):
        """海克斯说明纯文本，用于三选一时解释「这个到底做什么」。"""
        return _tooltip_text(self.augment_meta(rid))

    def archetype_name(self, key):
        return self.resource("archetypes").get(key, {}).get("name", key)

    # ---------- 统计数据 ----------
    def stats(self, rel, ttl=21600):
        return fetch_json(
            "%s/stats/%s/%s" % (self.version_row.get("dataPath", ""), self.dataset, rel),
            ttl=ttl,
        )

    def champion_rankings(self):
        return self.stats("champion-rankings.json").get("rows", [])

    def augment_rankings(self):
        return self.stats("augment-rankings.json")

    def item_rankings(self):
        return self.stats("item-rankings.json")

    def champion_detail(self, cid):
        cid = str(cid)
        if cid not in self._detail:
            try:
                self._detail[cid] = self.stats("champion-details/%s.json" % cid, ttl=86400)
            except Exception:
                self._detail[cid] = {}
        return self._detail[cid]

    def champion_single_augments(self, cid):
        cid = str(cid)
        if cid not in self._single:
            try:
                self._single[cid] = self.stats(
                    "champion-details/%s-single-augments.json" % cid, ttl=86400
                )
            except Exception:
                self._single[cid] = {"items": [], "builds": []}
        return self._single[cid]

    def augment_detail(self, aid):
        aid = str(aid)
        if aid not in self._aug_detail:
            try:
                self._aug_detail[aid] = self.stats("augment-details/%s.json" % aid, ttl=86400)
            except Exception:
                self._aug_detail[aid] = {}
        return self._aug_detail[aid]

    # ---------- 便于 UI 消费的索引 ----------
    def champion_index(self):
        ranks = {str(r["id"]): r for r in self.champion_rankings()}
        out = []
        for rid, meta in self.resource("champions").items():
            r = ranks.get(str(rid), {})
            out.append(
                {
                    "id": rid,
                    "name": meta.get("title") or meta.get("name") or rid,
                    "title": meta.get("name", ""),
                    "slug": meta.get("slug", ""),
                    "riotId": meta.get("riotId", ""),
                    "icon": self.asset_url(meta.get("icon")),
                    "roles": meta.get("roles", []),
                    "tier": r.get("tier", ""),
                    "rank": r.get("rank", 0),
                    "winRate": r.get("winRate", 0),
                    "pickRate": r.get("pickRate", 0),
                    "sampleCount": r.get("sampleCount", 0),
                }
            )
        out.sort(key=lambda x: (x["rank"] or 9999))
        return out

    def augment_index(self):
        ranks = {str(r["id"]): r for r in self.augment_rankings().get("all", [])}
        try:
            en = fetch_json(
                "%s/en-US/resources/augments.json" % self.version_row.get("resourcePath", ""),
                ttl=86400,
            )
        except Exception:
            en = {}
        out = []
        for rid, meta in self.resource("augments").items():
            r = ranks.get(str(rid), {})
            en_name = (en.get(str(rid)) or {}).get("name", "")
            out.append(
                {
                    "id": rid,
                    "name": meta.get("name", rid),
                    "aliases": [x for x in (en_name, meta.get("slug", "")) if x],
                    "slug": meta.get("slug", ""),
                    "icon": self.asset_url(meta.get("icon")),
                    "rarity": meta.get("rarity", ""),
                    "tier": r.get("tier", ""),
                    "rank": r.get("rank", 0),
                    "winRate": r.get("winRate", 0),
                    "pickRate": r.get("pickRate", 0),
                    "sampleCount": r.get("sampleCount", 0),
                    "availableStages": r.get("availableStages", []),
                }
            )
        out.sort(key=lambda x: (x["rank"] or 9999))
        return out

    def item_index(self):
        out = {}
        for rid, meta in self.resource("items").items():
            cats = list(meta.get("categories") or [])
            tags = []
            for c in cats:
                label = CAT_CN.get(c)
                if label and label not in tags:
                    tags.append(label)
            text = _tooltip_text(meta)
            # 「重伤」在数据里没有独立 category，只能从说明文本判断
            if "重伤" in text and "重伤" not in tags:
                tags.append("重伤")
            out[str(rid)] = {
                "id": rid,
                "name": meta.get("name", rid),
                "icon": self.asset_url(meta.get("icon")),
                "price": meta.get("priceTotal", 0),
                "cats": cats,
                "tags": tags,
                "final": bool(meta.get("isFinal")),
                "acq": meta.get("acquisition", ""),
            }
        return out
