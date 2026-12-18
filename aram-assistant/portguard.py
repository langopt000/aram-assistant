# -*- coding: utf-8 -*-
"""端口归属探测 + 独占绑定，防止 8765 被别的程序悄悄抢走。

背景（2026-12-18 实际踩到）：
    Python 的 HTTPServer 默认 `allow_reuse_address = 1`，在 Windows 上等于
    SO_REUSEADDR —— 允许**另一个进程同时绑定同一个端口而不报错**。
    结果：别的程序（比如某个 AI 工具随手起的 `python -m http.server 8765`）
    先占了 8765，助手 `app.py` 照样"启动成功"，但所有请求都被对方接走，
    浮窗里显示的是别人的页面；而 watcher / show_overlay 探测 `/api/health`
    拿到 404，又误判"服务没起来"，于是一直静默卡死、毫无提示。

这里做两件事：
1. probe()      —— 区分端口上是「空闲 / 自己的服务 / 别人的服务」。
2. make_server() —— 在 Windows 上用 SO_EXCLUSIVEADDRUSE **独占**端口，
   被占用时直接抛 PortBusy，而不是静默与对方共存。

注意 SO_EXCLUSIVEADDRUSE 与 SO_REUSEADDR 互斥，必须先把
allow_reuse_address 关掉；关闭后端口处于 TIME_WAIT 时 bind 可能失败，
所以对"探测为 free 但 bind 失败"的情况做几次退避重试。
"""

import json
import socket
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

APP_ID = "aram-assistant"
SO_EXCLUSIVEADDRUSE = getattr(socket, "SO_EXCLUSIVEADDRUSE", -5)

# 走本机直连，别被系统代理把 127.0.0.1 的请求转走
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

FREE = "free"
SELF = "self"
FOREIGN = "foreign"


class PortBusy(OSError):
    """端口被占用。kind 区分是自己的另一个实例还是别人的程序。"""

    def __init__(self, kind, port, detail=""):
        self.kind = kind
        self.port = port
        self.detail = detail
        super().__init__("端口 %d 已被%s占用%s" % (
            port, "其他程序" if kind == FOREIGN else "另一个助手实例",
            "（%s）" % detail if detail else ""))


def probe(port, timeout=1.5):
    """返回 FREE / SELF / FOREIGN。

    判定依据是 `/api/health` 的响应体里有没有本助手的身份标记，
    光看端口能不能连上、HTTP 状态码是不是 200 都不够 ——
    静态文件服务器对未知路径会回 404，别的 Web 服务也可能回 200。
    """
    try:
        with _opener.open("http://127.0.0.1:%d/api/health" % port, timeout=timeout) as r:
            body = r.read(8192)
    except urllib.error.HTTPError:
        # 有东西在应答，但不是我们的接口（静态服务器对未知路径就是 404）
        return FOREIGN
    except Exception:
        # 连不上：端口空闲（进程刚退出时可能还在 TIME_WAIT，不影响这里）
        return FREE

    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return FOREIGN
    if isinstance(data, dict) and data.get("app") == APP_ID:
        return SELF
    return FOREIGN


class ExclusiveHTTPServer(ThreadingHTTPServer):
    """Windows 上独占端口的 ThreadingHTTPServer。

    关闭 allow_reuse_address（否则会设 SO_REUSEADDR，与独占选项冲突且正是
    被抢占的根因），改设 SO_EXCLUSIVEADDRUSE：只要本进程握着端口，
    别的进程再 bind 同一端口就会直接失败，而不是悄悄共存。
    """

    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                # 个别环境不支持就退回默认行为，probe() 仍能兜住冲突
                pass
        ThreadingHTTPServer.server_bind(self)


def make_server(port, handler, host="127.0.0.1", retries=6, delay=1.0):
    """独占绑定端口。别人占着就抛 PortBusy，绝不静默共存。"""
    last = None
    for _ in range(max(1, retries)):
        try:
            return ExclusiveHTTPServer((host, port), handler)
        except OSError as exc:
            last = exc
            kind = probe(port)
            if kind == SELF:
                raise PortBusy(SELF, port, str(exc))
            if kind == FOREIGN:
                raise PortBusy(FOREIGN, port, str(exc))
            # 探测是空闲的却 bind 失败：多半是 TIME_WAIT，退避后重试
            time.sleep(delay)
    raise last
