#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local Bilibili API relay backed by a Clash/mihomo listener.

The userscript posts Bilibili PGC API requests here.  Each request is sent to
api.bilibili.com through the configured Clash local listener, optionally
selecting a region node in the dedicated Clash group first.

Python 3.9 compatible (also works with the bundled python_embed).
"""

import argparse
import base64
import collections
import copy
import gzip
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:
    from urllib.parse import unquote
except Exception:  # pragma: no cover
    unquote = lambda value: value

APP_NAME = "BiliClashRelay"
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "bili_relay_config.json"
UI_PATH = BASE_DIR / "bili_relay_ui.html"
PID_PATH = BASE_DIR / "bili_relay.pid"
LOG_PATH = BASE_DIR / "bili_relay.log"
STARTUP_NAME = "BiliClashRelay.vbs"
CONTROL_TOKEN = ""
CURRENT_LISTEN = ("127.0.0.1", 7899)

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/153.0.0.0 Safari/537.36"
)

DEFAULT_CONFIG = {
    "listen": {"host": "127.0.0.1", "port": 7899},
    "upstream_base": "https://api.bilibili.com",
    "proxy": {
        "url": "http://192.168.50.1:23459",
        "timeout_sec": 30,
    },
    "clash": {
        "api": "http://192.168.50.1:9990",
        "secret": "clash",
        "group": "📺 Bilibili API Unlock",
        "auto_select_node": True,
        "restore_selection": True,
        "protected_groups": ["📺 Bilibili"],
        "nodes": {
            "default": "🇹🇼 台湾节点",
            "tw": "🇹🇼 台湾节点",
            "hk": "🇭🇰 香港节点",
            "sg": "🇸🇬 新加坡节点",
            "th": "🇸🇬 新加坡节点",
            "cn": "DIRECT",
        },
    },
    "verify_upstream_tls": True,
    "log_level": "INFO",
}

AREA_ALIASES = {"hk", "tw", "cn", "th", "sg", "default"}

logger = logging.getLogger("bili_relay")


class RelayError(Exception):
    pass


class ConfigError(RelayError):
    pass


class UpstreamError(RelayError):
    pass


def deep_merge(base, override):
    if not isinstance(base, dict) or not isinstance(override, dict):
        return copy.deepcopy(override)
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def write_json_atomic(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(str(tmp), str(path))


def load_config(path):
    path = Path(path)
    if not path.exists():
        write_json_atomic(path, DEFAULT_CONFIG)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            loaded = json.load(handle)
    except Exception as exc:
        raise ConfigError("无法读取配置文件 {}: {}".format(path, exc))
    if not isinstance(loaded, dict):
        raise ConfigError("配置文件根节点必须是 JSON 对象: {}".format(path))
    config = deep_merge(DEFAULT_CONFIG, loaded)
    try:
        config["listen"]["port"] = int(config["listen"]["port"])
    except Exception:
        raise ConfigError("listen.port 必须是整数")
    config["listen"]["host"] = str(config["listen"]["host"])
    proxy = config.get("proxy") or {}
    proxy_url = str(proxy.get("url") or "").strip()
    if proxy_url and urllib.parse.urlsplit(proxy_url).scheme != "http":
        raise ConfigError("proxy.url 只支持 http:// 代理（Clash 的 mixed/HTTP 端口）")
    try:
        float(proxy.get("timeout_sec", 30))
    except Exception:
        raise ConfigError("proxy.timeout_sec 必须是数字")
    upstream = urllib.parse.urlsplit(str(config.get("upstream_base") or ""))
    if upstream.scheme not in ("http", "https") or not upstream.hostname:
        raise ConfigError("upstream_base 必须是 http(s) URL，例如 https://api.bilibili.com")
    clash = config.get("clash") or {}
    if clash.get("auto_select_node") and not str(clash.get("group") or "").strip():
        raise ConfigError("clash.auto_select_node=true 时必须填写 clash.group")
    protected = set(str(x) for x in (clash.get("protected_groups") or []))
    if clash.get("auto_select_node") and str(clash.get("group") or "") in protected:
        raise ConfigError(
            "拒绝启动：clash.group 位于 protected_groups 中（{}）。请使用单独的新策略组。".format(
                clash.get("group")
            )
        )
    return config


def setup_logging(level_name):
    level = getattr(logging, str(level_name or "INFO").upper(), logging.INFO)
    logger.setLevel(level)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    try:
        file_handler = RotatingFileHandler(
            str(LOG_PATH), maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except Exception:
        pass
    if sys.stdout is not None:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())


def detect_area(path, query):
    for value in query.get("area") or []:
        area = str(value).strip().lower()
        if area in AREA_ALIASES:
            return area
    lower_path = (path or "").lower()
    if lower_path.startswith("/intl/"):
        return "th"
    locale = (query.get("s_locale") or [""])[0].lower()
    if "zh_sg" in locale or "zh_th" in locale:
        return "th"
    if (query.get("mobi_app") or [""])[0] == "bstar_a":
        return "th"
    return "default"


def first_query_value(query, *names):
    for name in names:
        values = query.get(name)
        if values:
            return values[0]
    return ""


class ClashController:
    def __init__(self, config, log):
        self.log = log
        self.api = str(config.get("api") or "").rstrip("/")
        self.secret = str(config.get("secret") or "")
        self.group = str(config.get("group") or "")
        self.nodes = dict(config.get("nodes") or {})
        self.restore_selection = bool(config.get("restore_selection", True))
        self.protected = set(str(x) for x in (config.get("protected_groups") or []))
        self.auto = bool(config.get("auto_select_node"))
        self.enabled = bool(self.auto and self.api and self.group)
        if self.enabled and self.group in self.protected:
            raise ConfigError("拒绝使用受保护的策略组: {}".format(self.group))

    def _request(self, method, path, payload=None):
        url = self.api + path
        data = None
        headers = {}
        if self.secret:
            headers["Authorization"] = "Bearer " + self.secret
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            raise RelayError("Clash API {} {} -> HTTP {} {}".format(method, path, exc.code, body))
        except Exception as exc:
            raise RelayError("Clash API {} {} 失败: {}".format(method, path, exc))

    def get_group(self):
        status, body = self._request("GET", "/proxies/" + urllib.parse.quote(self.group, safe=""))
        try:
            return json.loads(body.decode("utf-8"))
        except Exception as exc:
            raise RelayError("Clash 策略组响应不是 JSON: {}".format(exc))

    def target_node(self, area):
        if not self.nodes:
            return None
        return self.nodes.get(area) or self.nodes.get("default")

    def switch_for(self, area):
        """Select node for area.  Returns (switched, original_node, error)."""
        if not self.enabled:
            return False, None, None
        node = self.target_node(area)
        if not node:
            return False, None, None
        try:
            info = self.get_group()
            if info.get("type") != "Selector":
                return False, None, "策略组 {} 不是 Selector（type={}）".format(
                    self.group, info.get("type")
                )
            all_nodes = info.get("all") or []
            if node not in all_nodes:
                return False, None, "策略组 {} 中找不到节点 {}".format(self.group, node)
            original = info.get("now")
            if node == original:
                return False, original, None
            self._request(
                "PUT",
                "/proxies/" + urllib.parse.quote(self.group, safe=""),
                {"name": node},
            )
            return True, original, None
        except RelayError as exc:
            return False, None, str(exc)

    def restore(self, original):
        if not self.enabled or original is None or not self.restore_selection:
            return
        try:
            self._request(
                "PUT",
                "/proxies/" + urllib.parse.quote(self.group, safe=""),
                {"name": original},
            )
        except RelayError as exc:
            self.log.warning("恢复策略组选择失败: %s", exc)


class ProxyEndpoint:
    def __init__(self, url):
        self.raw = str(url or "").strip()
        self.enabled = bool(self.raw)
        self.scheme = ""
        self.host = ""
        self.port = 0
        self.auth_header = None
        if not self.enabled:
            return
        parts = urllib.parse.urlsplit(self.raw)
        self.scheme = parts.scheme.lower()
        self.host = parts.hostname or ""
        self.port = parts.port or (443 if self.scheme == "https" else 80)
        if not self.host:
            raise ConfigError("proxy.url 缺少主机名")
        if parts.username is not None:
            user = unquote(parts.username or "")
            password = unquote(parts.password or "")
            token = base64.b64encode((user + ":" + password).encode("utf-8")).decode("ascii")
            self.auth_header = "Basic " + token


class RelayService:
    def __init__(self, config, log):
        self.config = config
        self.log = log
        self.clash = ClashController(config.get("clash") or {}, log)
        self.proxy = ProxyEndpoint((config.get("proxy") or {}).get("url"))
        self.timeout = float((config.get("proxy") or {}).get("timeout_sec", 30))
        upstream = urllib.parse.urlsplit(str(config.get("upstream_base")))
        self.upstream_scheme = upstream.scheme.lower()
        self.upstream_host = upstream.hostname
        self.upstream_port = upstream.port or (443 if self.upstream_scheme == "https" else 80)
        self.upstream_path_prefix = upstream.path.rstrip("/")
        self.verify_tls = bool(config.get("verify_upstream_tls", True))
        self.lock = threading.Lock()
        self.records_lock = threading.Lock()
        self.records = collections.deque(maxlen=100)
        self.started_at = time.time()

    def _client_headers(self, incoming_headers, method, body):
        headers = {
            "User-Agent": incoming_headers.get("User-Agent") or DEFAULT_UA,
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": incoming_headers.get("Accept-Language")
            or "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "identity",
            "Connection": "close",
        }
        cookie = incoming_headers.get("Cookie")
        if cookie:
            headers["Cookie"] = cookie
        content_type = incoming_headers.get("Content-Type")
        if content_type and body:
            headers["Content-Type"] = content_type
        return headers

    def _open_connection(self):
        context = ssl.create_default_context()
        if not self.verify_tls:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE

        if self.proxy.enabled:
            if self.upstream_scheme != "https":
                raise UpstreamError("经由代理访问时，upstream_base 必须是 https")
            if self.proxy.scheme not in ("http", "https"):
                raise UpstreamError("不支持的代理协议: {}".format(self.proxy.scheme))
            conn = http.client.HTTPSConnection(
                self.proxy.host, self.proxy.port, timeout=self.timeout, context=context
            )
            tunnel_headers = {}
            if self.proxy.auth_header:
                tunnel_headers["Proxy-Authorization"] = self.proxy.auth_header
            conn.set_tunnel(self.upstream_host, self.upstream_port, headers=tunnel_headers)
            return conn

        if self.upstream_scheme == "https":
            return http.client.HTTPSConnection(
                self.upstream_host, self.upstream_port, timeout=self.timeout, context=context
            )
        return http.client.HTTPConnection(
            self.upstream_host, self.upstream_port, timeout=self.timeout
        )

    @staticmethod
    def _decode_body(body, encoding):
        encoding = (encoding or "").lower().strip()
        if not encoding:
            return body
        if encoding in ("gzip", "x-gzip"):
            try:
                return gzip.decompress(body)
            except Exception:
                return body
        if encoding == "deflate":
            try:
                return zlib.decompress(body)
            except Exception:
                try:
                    return zlib.decompress(body, -zlib.MAX_WBITS)
                except Exception:
                    return body
        return body

    def _http_request(self, method, raw_path, incoming_headers, body):
        headers = self._client_headers(incoming_headers, method, body)
        conn = self._open_connection()
        try:
            conn.request(method, raw_path, body=body, headers=headers)
            response = conn.getresponse()
            data = response.read()
            content_type = response.getheader("Content-Type") or "application/json; charset=utf-8"
            content_encoding = response.getheader("Content-Encoding") or ""
            data = self._decode_body(data, content_encoding)
            return {
                "status": response.status,
                "headers": response.getheaders(),
                "body": data,
                "content_type": content_type,
            }
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def forward(self, method, raw_path, incoming_headers, area=None, record_path=None, record_tag="api", body=None):
        parsed = urllib.parse.urlsplit(raw_path)
        path = parsed.path or "/"
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if area is None:
            area = detect_area(path, query)
        record_path = record_path or path
        started = time.time()
        target = self.clash.target_node(area) if self.clash.enabled else None
        original = None
        switched = False
        error = None
        status = 0
        try:
            with self.lock:
                if self.clash.enabled:
                    switched, original, error = self.clash.switch_for(area)
                    if error:
                        self.log.warning("选择节点失败 area=%s: %s", area, error)
                try:
                    response = self._http_request(method, raw_path, incoming_headers, body)
                    status = response["status"]
                    return response
                finally:
                    if switched:
                        self.clash.restore(original)
        except Exception as exc:
            if isinstance(exc, UpstreamError):
                error = str(exc)
                raise
            error = str(exc)
            raise UpstreamError("请求上游失败: {}".format(exc))
        finally:
            elapsed = (time.time() - started) * 1000.0
            record = {
                "time": time.strftime("%H:%M:%S"),
                "area": area,
                "target": target,
                "switched": switched,
                "status": status or "ERR",
                "ms": round(elapsed, 1),
                "path": record_path,
                "tag": record_tag,
            }
            if error:
                record["error"] = error[:300]
            with self.records_lock:
                self.records.append(record)
            if error:
                self.log.warning(
                    "REQ[%s] area=%s node=%s %s %s -> %s %.0fms error=%s",
                    record_tag,
                    area,
                    target or "-",
                    method,
                    record_path,
                    status or "ERR",
                    elapsed,
                    error,
                )
            else:
                self.log.info(
                    "REQ[%s] area=%s node=%s %s %s -> %s %.0fms",
                    record_tag,
                    area,
                    target or "-",
                    method,
                    record_path,
                    status,
                    elapsed,
                )

    def recent_records(self):
        with self.records_lock:
            return list(self.records)[-40:]

    def status_payload(self):
        group_info = None
        group_error = None
        if self.clash.enabled:
            try:
                info = self.clash.get_group()
                group_info = {
                    "name": info.get("name"),
                    "type": info.get("type"),
                    "now": info.get("now"),
                    "all": info.get("all") or [],
                }
            except Exception as exc:
                group_error = str(exc)
        clash_cfg = (self.config.get("clash") or {})
        return {
            "ok": True,
            "app": APP_NAME,
            "pid": os.getpid(),
            "uptime_sec": int(time.time() - self.started_at),
            "listen": "{}:{}".format(self.config["listen"]["host"], self.config["listen"]["port"]),
            "config_path": str(getattr(self, "config_path", DEFAULT_CONFIG_PATH)),
            "upstream": str(self.config.get("upstream_base")),
            "proxy": self.proxy.raw,
            "clash": {
                "api": clash_cfg.get("api"),
                "group": clash_cfg.get("group"),
                "auto_select_node": self.clash.enabled,
                "restore_selection": self.clash.restore_selection,
                "nodes": self.clash.nodes,
                "protected_groups": sorted(self.clash.protected),
                "current": group_info,
                "error": group_error,
            },
            "requests": self.recent_records(),
        }

    def test_area(self, area):
        area = (area or "default").strip().lower()
        if area not in AREA_ALIASES:
            area = "default"
        started = time.time()
        try:
            response = self.forward(
                "GET",
                "/x/web-interface/nav",
                {"User-Agent": DEFAULT_UA},
                area=area,
                record_path="/__test",
                record_tag="test",
            )
            data = {}
            try:
                data = json.loads(response["body"].decode("utf-8", "replace"))
            except Exception:
                pass
            region = (data.get("data") or {}).get("ip_region") if isinstance(data, dict) else None
            return {
                "ok": True,
                "area": area,
                "target": self.clash.target_node(area) if self.clash.enabled else None,
                "ip_region": region,
                "upstream_status": response["status"],
                "message": (data.get("message") if isinstance(data, dict) else None),
                "ms": round((time.time() - started) * 1000.0, 1),
            }
        except Exception as exc:
            return {
                "ok": False,
                "area": area,
                "error": str(exc),
                "ms": round((time.time() - started) * 1000.0, 1),
            }


def biliplus_enrich_season(result):
    if not isinstance(result, dict):
        return result
    if not result.get("title"):
        result["title"] = result.get("season_title") or ""
    episodes = result.get("episodes")
    if isinstance(episodes, list):
        for episode in episodes:
            if not isinstance(episode, dict):
                continue
            ep_id = episode.get("ep_id") or episode.get("id") or episode.get("episode_id")
            if ep_id is not None:
                episode.setdefault("episode_id", ep_id)
            if episode.get("aid") is not None:
                episode.setdefault("av_id", episode.get("aid"))
            if episode.get("cid") is not None:
                episode.setdefault("danmaku", episode.get("cid"))
            title = episode.get("title")
            long_title = episode.get("long_title")
            if title is not None:
                episode.setdefault("index", title)
            if long_title is not None:
                episode.setdefault("index_title", long_title)
            elif title is not None:
                episode.setdefault("index_title", title)
            if episode.get("status") is not None:
                episode.setdefault("episode_status", episode.get("status"))
            if episode.get("cover") is not None:
                episode.setdefault("pic", episode.get("cover"))
    seasons = result.get("seasons")
    if not isinstance(seasons, list) or not seasons:
        result["seasons"] = [
            {
                "season_id": result.get("season_id"),
                "title": result.get("title") or result.get("season_title") or "",
                "cover": result.get("cover") or "",
            }
        ]
    stats = result.get("stat") if isinstance(result.get("stat"), dict) else {}
    for target, source in (
        ("play_count", "play"),
        ("favorites", "favorite"),
        ("danmaku_count", "danmaku"),
        ("follow_count", "follow"),
        ("evaluate", "evaluate"),
    ):
        if result.get(target) is None and stats.get(source) is not None:
            result[target] = stats.get(source)
    return result


def biliplus_build_view(data):
    data = data if isinstance(data, dict) else {}
    out = {
        "code": 0,
        "message": "success",
        "aid": data.get("aid"),
        "title": data.get("title") or "",
        "list": [],
    }
    for page in data.get("pages") or []:
        if not isinstance(page, dict):
            continue
        out["list"].append(
            {
                "cid": page.get("cid"),
                "page": page.get("page"),
                "part": page.get("part"),
                "duration": page.get("duration"),
                "type": "vupload",
            }
        )
    redirect = data.get("redirect_url")
    if redirect:
        bangumi = {"ogv_play_url": redirect}
        match = re.search(r"/bangumi/play/ep(\d+)", redirect)
        if match:
            try:
                bangumi["newest_ep_id"] = int(match.group(1))
            except ValueError:
                pass
        match = re.search(r"/bangumi/play/ss(\d+)", redirect)
        if match:
            try:
                bangumi["season_id"] = int(match.group(1))
            except ValueError:
                pass
        out["bangumi"] = bangumi
    return out


class RelayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BiliClashRelay/1.0"
    sys_version = ""

    def log_message(self, fmt, *args):
        parsed = urllib.parse.urlsplit(self.path)
        logger.debug("HTTP %s %s %s", self.address_string(), self.command, parsed.path or "/")

    @property
    def service(self):
        return self.server.service

    @staticmethod
    def is_bilibili_origin(origin):
        if not origin:
            return False
        try:
            parsed = urllib.parse.urlsplit(origin)
        except Exception:
            return False
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (host == "bilibili.com" or host.endswith(".bilibili.com"))

    def _origin_allowed(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return self.is_bilibili_origin(origin)

    def _cors_headers(self):
        origin = self.headers.get("Origin")
        headers = [
            ("Access-Control-Allow-Private-Network", "true"),
            ("Access-Control-Allow-Local-Network-Access", "true"),
        ]
        if self.is_bilibili_origin(origin):
            headers.extend(
                [
                    ("Access-Control-Allow-Origin", origin),
                    ("Access-Control-Allow-Credentials", "true"),
                    ("Vary", "Origin"),
                ]
            )
        return headers

    def _send(self, status, body=b"", content_type="application/json; charset=utf-8", extra_headers=None, cors=False):
        if isinstance(body, str):
            body = body.encode("utf-8")
        body = body or b""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        try:
            self.send_header("X-Content-Type-Options", "nosniff")
        except Exception:
            pass
        if cors:
            for key, value in self._cors_headers():
                self.send_header(key, value)
        for key, value in (extra_headers or []):
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status, payload, cors=False, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(
            status,
            body,
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
            cors=cors,
        )

    def _send_text(self, status, text, content_type="text/plain; charset=utf-8", cors=False):
        self._send(status, text.encode("utf-8"), content_type, cors=cors)

    def _serve_ui(self):
        try:
            body = UI_PATH.read_bytes()
        except Exception:
            body = (
                "<!doctype html><meta charset='utf-8'><title>BiliClashRelay</title>"
                "<h2>BiliClashRelay</h2><p>Status page not found, but relay is running.</p>"
            ).encode("utf-8")
        self._send(200, body, "text/html; charset=utf-8")

    def do_OPTIONS(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path.startswith("/__") or parsed.path == "/":
            self._send(204, b"")
            return
        origin = self.headers.get("Origin")
        if origin and not self.is_bilibili_origin(origin):
            self._send_json(403, {"code": -1, "message": "origin not allowed"})
            return
        requested_headers = self.headers.get("Access-Control-Request-Headers") or ""
        extra = [("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")]
        if requested_headers:
            extra.append(("Access-Control-Allow-Headers", requested_headers))
        else:
            extra.append(("Access-Control-Allow-Headers", "Content-Type, Authorization"))
        extra.append(("Access-Control-Max-Age", "600"))
        self._send(204, b"", extra_headers=extra, cors=True)

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if not length:
            return None
        try:
            size = int(length)
        except ValueError:
            return None
        if size <= 0:
            return None
        if size > 8 * 1024 * 1024:
            raise UpstreamError("请求体过大")
        return self.rfile.read(size)

    def _dispatch(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path or "/"
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if path in ("/", "/index.html"):
            if method == "HEAD":
                self._send(200, b"", "text/html; charset=utf-8")
            else:
                self._serve_ui()
            return
        if path == "/favicon.ico":
            self._send(204, b"")
            return
        if path == "/health":
            self._send_json(200, {"ok": True, "app": APP_NAME})
            return
        if path == "/__status":
            if method != "GET":
                self._send_json(405, {"ok": False, "error": "method not allowed"})
                return
            self._send_json(200, self.service.status_payload())
            return
        if path == "/__test":
            if method != "GET":
                self._send_json(405, {"ok": False, "error": "method not allowed"})
                return
            area = (query.get("area") or ["default"])[0]
            self._send_json(200, self.service.test_area(area))
            return
        if path == "/__shutdown":
            token = self.headers.get("X-Relay-Control") or ""
            if method != "POST" or not hmac.compare_digest(token, getattr(self.server, "control_token", "")):
                self._send_json(403, {"ok": False, "error": "forbidden"})
                return
            self._send_json(200, {"ok": True, "stopping": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if path.startswith("/__"):
            self._send_json(404, {"ok": False, "error": "not found"})
            return

        origin = self.headers.get("Origin")
        if origin and not self.is_bilibili_origin(origin):
            self._send_json(403, {"code": -1, "message": "origin not allowed"}, cors=False)
            return

        try:
            body = self._read_body()
        except Exception as exc:
            self._send_json(500, {"code": -500, "message": str(exc)}, cors=True)
            return

        if path == "/api/bangumi":
            self._handle_api_bangumi(method)
            return
        if path == "/api/view":
            self._handle_api_view(method)
            return
        if path == "/BPplayurl.php":
            self._handle_bp_playurl(method)
            return
        if path == "/api/h5play.php":
            self._handle_h5play(method)
            return

        area = detect_area(path, query)
        try:
            response = self.service.forward(
                method,
                self.path,
                self.headers,
                area=area,
                record_path=path,
                record_tag="api",
                body=body,
            )
        except Exception as exc:
            self._send_json(
                502,
                {"code": -500, "message": "relay upstream error: {}".format(exc)},
                cors=True,
            )
            return
        self._send(
            response["status"],
            response["body"],
            response["content_type"],
            cors=True,
        )

    def _upstream_json(self, raw_path, area, record_path, tag="compat"):
        response = self.service.forward(
            "GET",
            raw_path,
            self.headers,
            area=area,
            record_path=record_path,
            record_tag=tag,
        )
        try:
            data = json.loads(response["body"].decode("utf-8", "replace"))
        except Exception:
            raise RelayError("上游返回非 JSON: HTTP {}".format(response["status"]))
        return data

    def _handle_api_bangumi(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        season = first_query_value(query, "season", "season_id")
        if not season:
            self._send_json(200, {"code": -400, "message": "season is required"}, cors=True)
            return
        params = {"season_id": season}
        access_key = first_query_value(query, "access_key")
        if access_key:
            params["access_key"] = access_key
        upstream_path = "/pgc/view/web/season?" + urllib.parse.urlencode(params)
        area = detect_area(parsed.path, query)
        try:
            upstream = self._upstream_json(upstream_path, area, "/api/bangumi")
            if upstream.get("code") == 0 and isinstance(upstream.get("result"), dict):
                result = biliplus_enrich_season(upstream["result"])
                payload = {"code": 0, "message": upstream.get("message") or "success", "result": result}
            else:
                payload = {
                    "code": upstream.get("code", -1),
                    "message": upstream.get("message") or "upstream error",
                }
            self._send_json(200, payload, cors=True)
        except Exception as exc:
            self._send_json(502, {"code": -500, "message": str(exc)}, cors=True)

    def _handle_api_view(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        aid = first_query_value(query, "id", "aid")
        if not aid:
            self._send_json(200, {"code": -400, "message": "id is required"}, cors=True)
            return
        params = {"aid": aid}
        access_key = first_query_value(query, "access_key")
        if access_key:
            params["access_key"] = access_key
        upstream_path = "/x/web-interface/view?" + urllib.parse.urlencode(params)
        area = detect_area(parsed.path, query)
        try:
            upstream = self._upstream_json(upstream_path, area, "/api/view")
            if upstream.get("code") == 0 and isinstance(upstream.get("data"), dict):
                payload = biliplus_build_view(upstream["data"])
            else:
                payload = {
                    "code": upstream.get("code", -1),
                    "message": upstream.get("message") or "upstream error",
                }
            self._send_json(200, payload, cors=True)
        except Exception as exc:
            self._send_json(502, {"code": -500, "message": str(exc)}, cors=True)

    def _handle_bp_playurl(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        module = first_query_value(query, "module").lower()
        is_bangumi = module in ("bangumi", "pgc") or bool(first_query_value(query, "ep_id"))
        allowed = (
            "cid",
            "ep_id",
            "avid",
            "aid",
            "qn",
            "fnval",
            "fnver",
            "fourk",
            "session",
            "access_key",
            "platform",
            "season_type",
            "type",
            "quality",
            "from_client",
        )
        params = {}
        for name in allowed:
            value = first_query_value(query, name)
            if value:
                params[name] = value
        area = detect_area(parsed.path, query)
        try:
            if is_bangumi:
                params.setdefault("fnval", "4048")
                params.setdefault("fnver", "0")
                params.setdefault("fourk", "1")
                params["module"] = "bangumi"
                upstream_path = "/pgc/player/web/playurl?" + urllib.parse.urlencode(params)
                upstream = self._upstream_json(upstream_path, area, "/BPplayurl.php")
                if upstream.get("code") == 0 and isinstance(upstream.get("result"), dict):
                    payload = {"code": 0, "message": "success"}
                    payload.update(upstream["result"])
                else:
                    payload = {
                        "code": upstream.get("code", -1),
                        "message": upstream.get("message") or "upstream error",
                    }
            else:
                params.setdefault("fnval", "4048")
                params.setdefault("fnver", "0")
                params.setdefault("fourk", "1")
                params.setdefault("platform", "html5")
                params.setdefault("high_quality", "1")
                upstream_path = "/x/player/playurl?" + urllib.parse.urlencode(params)
                upstream = self._upstream_json(upstream_path, area, "/BPplayurl.php")
                if upstream.get("code") == 0 and isinstance(upstream.get("data"), dict):
                    payload = {"code": 0, "message": "success"}
                    payload.update(upstream["data"])
                else:
                    payload = {
                        "code": upstream.get("code", -1),
                        "message": upstream.get("message") or "upstream error",
                    }
            self._send_json(200, payload, cors=True)
        except Exception as exc:
            self._send_json(502, {"code": -500, "message": str(exc)}, cors=True)

    def _handle_h5play(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        cid = first_query_value(query, "cid")
        if not cid:
            self._send_text(200, 'srcUrl={"mp4":""};', "application/javascript; charset=utf-8", cors=True)
            return
        params = {
            "cid": cid,
            "qn": "16",
            "fnval": "0",
            "fnver": "0",
            "fourk": "0",
            "platform": "html5",
            "high_quality": "1",
            "otype": "json",
        }
        access_key = first_query_value(query, "access_key")
        if access_key:
            params["access_key"] = access_key
        upstream_path = "/x/player/playurl?" + urllib.parse.urlencode(params)
        area = detect_area(parsed.path, query)
        try:
            upstream = self._upstream_json(upstream_path, area, "/api/h5play.php")
            url = ""
            data = upstream.get("data") if isinstance(upstream.get("data"), dict) else {}
            durl = data.get("durl") if isinstance(data.get("durl"), list) else []
            if durl and isinstance(durl[0], dict):
                url = durl[0].get("url") or ""
            body = "srcUrl={};".format(
                json.dumps({"mp4": url}, ensure_ascii=False, separators=(",", ":"))
            )
            self._send_text(200, body, "application/javascript; charset=utf-8", cors=True)
        except Exception as exc:
            self._send_text(
                502,
                "srcUrl={};".format(
                    json.dumps({"mp4": ""}, separators=(",", ":"))
                ),
                "application/javascript; charset=utf-8",
                cors=True,
            )
            logger.warning("h5play relay failed: %s", exc)


class RelayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, service, control_token=""):
        super().__init__(address, handler)
        self.service = service
        self.control_token = control_token


def write_pid():
    try:
        payload = {
            "pid": os.getpid(),
            "token": CONTROL_TOKEN,
            "host": CURRENT_LISTEN[0],
            "port": CURRENT_LISTEN[1],
        }
        PID_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def remove_pid():
    try:
        if PID_PATH.exists():
            data = json.loads(PID_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and int(data.get("pid") or 0) == os.getpid():
                PID_PATH.unlink()
    except Exception:
        pass


def read_pid_payload():
    try:
        raw = PID_PATH.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("token") and data.get("port"):
            return data
    except Exception:
        pass
    return None


def stop_background_relay():
    data = read_pid_payload()
    if not data:
        print("未找到可用的 bili_relay.pid（中继可能未运行，或由旧版本启动）。")
        return False
    host = str(data.get("host") or "127.0.0.1")
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = "[" + host + "]"
    try:
        port = int(data.get("port") or 7899)
    except Exception:
        port = 7899
    url = "http://{}:{}/__shutdown".format(host, port)
    request = urllib.request.Request(
        url,
        data=b"",
        method="POST",
        headers={"X-Relay-Control": str(data.get("token") or "")},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as response:
            response.read()
    except Exception as exc:
        print("无法连接到中继控制端口 {}: {}".format(url, exc))
        return False
    print("已请求中继停止（PID {}）。".format(data.get("pid")))
    for _ in range(30):
        if not PID_PATH.exists():
            break
        time.sleep(0.2)
    return True


def startup_folder():
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RelayError("找不到 APPDATA，无法定位启动文件夹")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def get_pythonw_path():
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    if candidate.exists():
        return str(candidate)
    return str(exe)


def install_startup(config_path=None):
    if not sys.platform.startswith("win"):
        print("后台启动与开机自启仅支持 Windows。")
        return False
    config_path = Path(config_path or DEFAULT_CONFIG_PATH).resolve()
    try:
        effective = load_config(config_path)
    except Exception as exc:
        print("无法读取配置，未安装自启: {}".format(exc))
        return False
    try:
        folder = startup_folder()
        folder.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        print("无法创建/访问启动文件夹: {}".format(exc))
        return False
    vbs_path = folder / STARTUP_NAME
    script_path = str(Path(__file__).resolve())
    python_path = get_pythonw_path()
    args = [python_path, script_path]
    if config_path != DEFAULT_CONFIG_PATH.resolve():
        args.extend(["--config", str(config_path)])
    run_arg = " ".join('"' + item + '"' for item in args)
    vbs_line = 'shell.Run "' + run_arg.replace('"', '""') + '", 0, False'
    content = 'Set shell = CreateObject("WScript.Shell")\r\n' + vbs_line + "\r\n"
    try:
        with open(vbs_path, "w", encoding="utf-16") as handle:
            handle.write(content)
    except Exception as exc:
        print("写入启动脚本失败: {}".format(exc))
        return False
    print("已写入开机启动项: {}".format(vbs_path))
    check_host = str(effective["listen"]["host"])
    if check_host in ("0.0.0.0", "::", ""):
        check_host = "127.0.0.1"
    try:
        socket.create_connection((check_host, int(effective["listen"]["port"])), timeout=1).close()
        print("中继已经在运行，未重复启动；自启项已更新。")
        return True
    except Exception:
        pass
    # Start it immediately in the background too.
    try:
        subprocess.Popen(
            ["wscript.exe", str(vbs_path)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        print("已尝试在后台启动中继；请稍后在状态页确认。")
    except Exception as exc:
        print("立即后台启动失败（可稍后手动运行）: {}".format(exc))
    return True


def remove_startup():
    try:
        vbs_path = startup_folder() / STARTUP_NAME
    except Exception as exc:
        print(str(exc))
        return False
    if vbs_path.exists():
        try:
            vbs_path.unlink()
            print("已删除开机启动项: {}".format(vbs_path))
        except Exception as exc:
            print("删除启动项失败: {}".format(exc))
            return False
    else:
        print("启动文件夹中没有 {}。".format(STARTUP_NAME))
    return True


def summarize_config(config, config_path):
    clash = config.get("clash") or {}
    proxy = config.get("proxy") or {}
    print("")
    print("BiliClashRelay 本地 B 站 API 中继")
    print("配置文件 : {}".format(config_path))
    print("监听地址 : http://{}:{}".format(config["listen"]["host"], config["listen"]["port"]))
    print("上游 API : {}".format(config.get("upstream_base")))
    print("Clash 代理: {}".format(proxy.get("url") or "(未设置，直连上游)"))
    print("策略组   : {} ({})".format(clash.get("group"), "自动切节点" if clash.get("auto_select_node") else "不切节点"))
    print("保护策略组: {}".format(", ".join(clash.get("protected_groups") or []) or "-"))
    print("状态页面 : http://{}:{}/".format(config["listen"]["host"], config["listen"]["port"]))
    print("日志文件 : {}".format(LOG_PATH))
    print("")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Bilibili API relay backed by Clash")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--install-startup", action="store_true", help="添加开机启动并立即后台启动")
    parser.add_argument("--remove-startup", action="store_true", help="删除开机启动项")
    parser.add_argument("--stop", action="store_true", help="停止后台中继")
    args = parser.parse_args(argv)

    if args.stop:
        stop_background_relay()
        return 0
    if args.remove_startup:
        remove_startup()
        return 0
    if args.install_startup:
        return 0 if install_startup(args.config) else 1

    config_path = Path(args.config).resolve()
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print("配置错误: {}".format(exc))
        return 1
    setup_logging(config.get("log_level", "INFO"))
    try:
        service = RelayService(config, logger)
    except Exception as exc:
        print("初始化失败: {}".format(exc))
        return 1
    service.config_path = str(config_path)
    host = config["listen"]["host"]
    port = int(config["listen"]["port"])
    global CONTROL_TOKEN, CURRENT_LISTEN
    CONTROL_TOKEN = secrets.token_urlsafe(24)
    CURRENT_LISTEN = (host, port)
    try:
        server = RelayHTTPServer(
            (host, port), RelayHandler, service, control_token=CONTROL_TOKEN
        )
    except OSError as exc:
        logger.error("无法监听 %s:%s: %s", host, port, exc)
        print("启动失败：端口 {}:{} 无法监听，可能已有中继在运行。".format(host, port))
        return 1
    write_pid()
    logger.info("服务启动: http://%s:%s", host, port)
    summarize_config(config, config_path)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        logger.info("收到退出信号，正在关闭")
    finally:
        try:
            server.server_close()
        finally:
            remove_pid()
    return 0


if __name__ == "__main__":
    sys.exit(main())
