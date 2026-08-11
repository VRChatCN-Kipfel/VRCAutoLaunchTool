#!/usr/bin/env python3.12
"""
VRChat WebSocket 自动启动器 + WebUI 面板
单文件完整版 | 架构: WebSocket监听 + 异步Web面板 + OSC双向管理
"""
from __future__ import annotations
from dataclasses import fields

# ==================== 常量区 ====================

# 应用的版本信息及项目地址
app_name = "XC_VRCAutoLaunchTool"
version = "1.0.0"
contact = "XChen446@github.com"

# VRChat 认证与连接
AUTH_COOKIE = "authcookie_xxx"
USER_AGENT = f"{app_name}/{version} {contact}" #该项配置不当将导致VRChat WAF 403
PROXY_URL = "http://127.0.0.1:7897"

# 进程识别
LAUNCH_EXE = r"D:\SteamLibrary\steamapps\common\VRChat\launch.exe"
ANTICHEAT_NAME = "start_protected_game.exe"
VRCHAT_NAME = "VRChat.exe"

# 邀请过滤
ALLOW_GROUPS = ["grp_fdd4cdf6-b3e0-4be3-a040-5b8abf2617f4"]

# 启动行为
EXIT_AFTER_LAUNCH = False
LAUNCH_TIMEOUT = 60
POLL_INTERVAL = 0.5

# 实例与队列限制
MAX_VRC_INSTANCES = 10
QUEUE_DELAY_SECONDS = 10
QUEUE_MAX_SIZE = 3

# 去重模式
DEDUPLICATE_MODE = "instance"

# VRChat 启动参数
VRC_FPS_LIMIT = 16
VRC_DEBUG_MODE = False
VRC_OSC_ENABLE = True

# OSC 端口分配
# VRChat启动参数格式: --osc=inPort:outIP:outPort
#   inPort: VRChat监听的OSC输入端口（脚本发送消息到此端口）
#   outIP: VRChat发送OSC消息的目标地址（目前默认为127.0.0.1不提供修改能力）
#   outPort: VRChat发送OSC消息的目标端口（脚本监听此端口接收）
OSC_VRC_IN_BASE_PORT = 9001      # VRChat输入端口基址（脚本→VRChat）
OSC_VRC_OUT_BASE_PORT = 9101     # VRChat输出端口基址（VRChat→脚本）

# OSC 定时聊天
OSC_CHATBOX_INTERVAL = 10.0
OSC_CHATBOX_MESSAGES = [
    "Hello from instance #{pid}",
    "Current time: {timestamp}",
    "World: {world_name}",
]

# OSC 事件触发规则
OSC_RULES = [
    {
        "trigger": {"address": "/avatar/parameters/Pet", "value": True},
        "actions": [
            {"address": "/input/Jump", "values": [1], "delay": 0},
            {"address": "/input/Jump", "values": [0], "delay": 0.1},
        ]
    },
]

# 后台服务
HEARTBEAT_INTERVAL = 30

# 日志配置
LOG_LEVEL = "INFO"

# Redis 连接
REDIS_HOST = "localhost"
REDIS_PORT = 6379
REDIS_DB = 0
REDIS_PASSWORD = None

# 实例状态枚举
STATUS_ACTIVE = "active"
STATUS_CONNECTING = "connecting"           # 进程已启动，等待进入世界
STATUS_NEEDS_ATTENTION = "needs_attention" # 需要人工干预
STATUS_TERMINATED = "terminated"
STATUS_ARCHIVED = "archived"
STATUS_QUEUED = "queued"
STATUS_LAUNCHING = "launching"

# Redis Key 前缀
RKEY_IDLE_BASELINE = "vrchat:idle_baseline"
RKEY_LAUNCH_STATE = "vrchat:launch_state"
RKEY_ACTIVE_INSTANCES = "vrchat:active_instances"
RKEY_INVITE_QUEUE = "vrchat:invite_queue"
RKEY_RUNTIME_CONFIG = "vrchat:runtime_config"

# WebUI 配置
WEBUI_ENABLE = True
WEBUI_HOST = "127.0.0.1"
WEBUI_PORT = 8080
WEBUI_TOKEN = "vrchat_launcher_admin_2026"  # 生产环境必须修改

# =====================================================================
try:
    with open('.env', 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip()
            # 只覆盖当前全局作用域中已存在的大写常量
            if key in globals():
                # 获取原值的类型，进行简单转换
                original = globals()[key]
                if isinstance(original, bool):
                    globals()[key] = value.lower() in ('true', '1', 'yes', 'on')
                elif isinstance(original, int):
                    try:
                        globals()[key] = int(value)
                    except ValueError:
                        pass
                elif isinstance(original, float):
                    try:
                        globals()[key] = float(value)
                    except ValueError:
                        pass
                elif isinstance(original, str):
                    globals()[key] = value
                # 对于列表、字典等复杂类型，不做覆盖（避免破坏原有结构）
            else: print(f"{key} 不在全局变量的定义域中/不是正确变量！")
except FileNotFoundError: pass
except Exception: print(f"在读取环境变量文件时遇到错误：{Exception}")
# =====================================================================

import asyncio
import aiohttp
import argparse
import json
import logging
import logging.handlers
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import os
from collections import deque, defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Dict, Set, Any, List

import psutil
import redis.asyncio as redis
import websockets
import pythonosc
try:
    import wmi, pythoncom
    WMI_AVAILABLE = True
except ImportError:
    WMI_AVAILABLE = False
    wmi = None
    pythoncom = None

try:
    from aiohttp import web
    AIOHTTP_AVAILABLE = True
except ImportError:
    AIOHTTP_AVAILABLE = False
    web = None
    aiohttp = None

# ==================== 日志配置 ====================
logger = logging.getLogger('VRChatLauncher')


class ColorFormatter(logging.Formatter):
    """彩色日志格式化器"""
    COLORS = {
        'DEBUG': '\033[36m',
        'INFO': '\033[32m',
        'WARNING': '\033[33m',
        'ERROR': '\033[31m',
        'CRITICAL': '\033[35m',
        'FATAL': '\033[41m\033[97m',
    }
    RESET = '\033[0m'

    def format(self, record):
        levelname = record.levelname
        if levelname in self.COLORS:
            record.levelname = f"{self.COLORS[levelname]}{levelname}{self.RESET}"
        result = super().format(record)
        record.levelname = levelname
        return result


def setup_logging(level: str | int = LOG_LEVEL) -> None:
    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    root.handlers.clear()
    console = logging.StreamHandler()
    console.setLevel(level)
    console.setFormatter(ColorFormatter('%(asctime)s [%(levelname)s] %(message)s'))
    file_h = logging.handlers.RotatingFileHandler('vrchat_launcher.log', maxBytes=5*1024*1024, backupCount=5)
    file_h.setLevel(level)
    file_h.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
    root.addHandler(console)
    root.addHandler(file_h)
    root.setLevel(level)
    logger.setLevel(level)
# =====================================================================


# ==================== 工具函数 ====================
def is_port_in_use(port: int, proto: int = socket.SOCK_DGRAM) -> bool:
    try:
        conns = psutil.net_connections(kind='inet')
        if not conns:
            raise RuntimeError("empty")
        for conn in conns:
            if conn.laddr.port == port and conn.type == proto:
                return True
        return False
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, proto) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(1)
            sock.bind(('127.0.0.1', port))
            return False
    except OSError:
        return True


def find_available_port(start_port: int, max_attempts: int = 100) -> int:
    udp_ports = None
    try:
        conns = psutil.net_connections(kind='inet')
        if conns:
            udp_ports = {conn.laddr.port for conn in conns if conn.type == socket.SOCK_DGRAM}
    except Exception:
        pass
    if udp_ports is not None:
        for attempt in range(max_attempts):
            port = start_port + attempt
            if port not in udp_ports:
                return port
    else:
        for attempt in range(max_attempts):
            port = start_port + attempt
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.settimeout(1)
                    sock.bind(('127.0.0.1', port))
                    return port
            except OSError:
                continue
    raise RuntimeError(f"无可用端口 {start_port}-{start_port+max_attempts-1}")


def extract_group_id(world_id: str) -> Optional[str]:
    match = re.search(r'~group\((grp_[^)]+)\)', world_id)
    return match.group(1) if match else None


def _log_task_exception(task: asyncio.Task):
    if task.done() and not task.cancelled():
        exc = task.exception()
        if exc:
            logger.error(f"[TASK ERROR] {exc}", exc_info=exc)


def capture_snapshot() -> dict:
    snapshot = {"timestamp": time.time(), "vrc": [], "anticheat": []}
    for proc in psutil.process_iter(['pid', 'name', 'create_time']):
        try:
            name = proc.info['name']
            if name == VRCHAT_NAME:
                snapshot['vrc'].append({"pid": proc.info['pid'], "create_time": proc.info['create_time']})
            elif name == ANTICHEAT_NAME:
                snapshot['anticheat'].append({"pid": proc.info['pid'], "create_time": proc.info['create_time']})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return snapshot


def validate_vrchat_process(pid: int, expected_create_time: Optional[float] = None) -> tuple[Optional[psutil.Process], Optional[str]]:
    """Return a process only when it is still the tracked VRChat process."""
    try:
        proc = psutil.Process(pid)
        if proc.name() not in (VRCHAT_NAME, ANTICHEAT_NAME):
            return None, "非 VRC 进程，拒绝终止"
        if expected_create_time is not None:
            actual_create_time = proc.create_time()
            if abs(actual_create_time - float(expected_create_time)) > 1.0:
                return None, "PID 已被复用，拒绝终止"
        return proc, None
    except psutil.NoSuchProcess:
        return None, "进程不存在"
    except psutil.Error as e:
        return None, str(e)
# =====================================================================


# ==================== SystemMonitor ====================
class SystemMonitor:
    """全局系统性能监控，每2秒采样"""
    def __init__(self, interval: float = 2.0):
        self.interval = interval
        self.cpu_history: deque = deque(maxlen=60)
        self.mem_history: deque = deque(maxlen=60)
        self.net_history: deque = deque(maxlen=60)
        self.disk_history: deque = deque(maxlen=60)
        self.disk_usage = 0.0
        self.launch_disk = Path(LAUNCH_EXE).anchor
        self._last_net = psutil.net_io_counters()
        # 初始化disk_io_counters，处理可能返回None的情况
        disk = psutil.disk_io_counters()
        if disk is None:
            # 创建模拟对象，避免后续AttributeError
            self._last_disk = type('DiskIO', (object,), {'read_bytes': 0, 'write_bytes': 0})()
        else:
            self._last_disk = disk
        self._task: Optional[asyncio.Task] = None
        self._running = False
        psutil.cpu_percent(interval=None)

    def start(self):
        self._running = True
        self._task = asyncio.create_task(self._loop())

    def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()

    async def _loop(self):
        while self._running:
            try:
                cpu = psutil.cpu_percent(interval=None)
                mem = psutil.virtual_memory().percent
                net = psutil.net_io_counters()
                net_sent = (net.bytes_sent - self._last_net.bytes_sent) / 1024 / self.interval
                net_recv = (net.bytes_recv - self._last_net.bytes_recv) / 1024 / self.interval
                self._last_net = net
                disk = psutil.disk_io_counters()
                if disk is None:
                    await asyncio.sleep(self.interval)
                    continue
                disk_read = (disk.read_bytes - self._last_disk.read_bytes) / 1024 / self.interval
                disk_write = (disk.write_bytes - self._last_disk.write_bytes) / 1024 / self.interval
                self._last_disk = disk
                try:
                    self.disk_usage = psutil.disk_usage(self.launch_disk).percent
                except Exception:
                    pass
                ts = time.time()
                self.cpu_history.append({"t": ts, "v": round(cpu, 1)})
                self.mem_history.append({"t": ts, "v": round(mem, 1)})
                self.net_history.append({"t": ts, "sent": round(net_sent, 1), "recv": round(net_recv, 1)})
                self.disk_history.append({"t": ts, "read": round(disk_read, 1), "write": round(disk_write, 1)})
            except Exception as e:
                logger.error(f"[MONITOR] {e}")
            await asyncio.sleep(self.interval)

    def snapshot(self) -> dict:
        return {
            "cpu": list(self.cpu_history),
            "mem": list(self.mem_history),
            "net": list(self.net_history),
            "disk_io": list(self.disk_history),
            "disk_usage": round(self.disk_usage, 1),
            "launch_disk": self.launch_disk,
        }

    def instance_metrics(self, pid: int) -> dict:
        try:
            p = psutil.Process(pid)
            with p.oneshot():
                cpu = p.cpu_percent()
                mem = p.memory_info().rss / 1024 / 1024
                return {"cpu": round(cpu, 1), "mem": round(mem, 1), "alive": True}
        except Exception:
            return {"cpu": 0, "mem": 0, "alive": False}
# =====================================================================


# ==================== OSCLoBridge ====================
class OSCLoBridge:
    """OSC 日志广播桥。无服务端缓存，纯实时推送。"""
    def __init__(self):
        self._pid_subs: Dict[int, Set[Any]] = defaultdict(set)
        self._global_subs: Set[Any] = set()
        # 独立 OSC 流量转存日志（仅 DEBUG 等级时创建，所有收发都记录，控制台不输出）
        self._traffic_logger = None
        if logging.getLogger().getEffectiveLevel() <= logging.DEBUG:
            self._traffic_logger = logging.getLogger('OSCTraffic')
            self._traffic_logger.setLevel(logging.INFO)
            self._traffic_logger.propagate = False
            _th = logging.handlers.RotatingFileHandler(
                'osc_traffic.log', maxBytes=10*1024*1024, backupCount=3, encoding='utf-8')
            _th.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
            self._traffic_logger.addHandler(_th)

    @staticmethod
    def _on_send_done(task):
        if task.done() and not task.cancelled():
            exc = task.exception()
            if exc:
                logger.debug(f"[OSCLoBridge] send_str failed: {exc}")

    def subscribe(self, pid: int, ws):
        self._pid_subs[pid].add(ws)

    def unsubscribe(self, pid: int, ws):
        self._pid_subs[pid].discard(ws)

    def subscribe_global(self, ws):
        self._global_subs.add(ws)

    def unsubscribe_global(self, ws):
        self._global_subs.discard(ws)

    def unsubscribe_all(self, ws):
        self._global_subs.discard(ws)
        for subs in self._pid_subs.values():
            subs.discard(ws)

    def log_rx(self, pid: int, addr: str, vals: list):
        if self._traffic_logger:
            self._traffic_logger.info(f"RX PID={pid} {addr} {vals}")
        msg = {"type": "osc_rx", "data": {"t": time.time(), "pid": pid, "addr": addr, "vals": vals}}
        self._broadcast(pid, msg)

    def log_tx(self, pid: int, addr: str, vals: list):
        if self._traffic_logger:
            self._traffic_logger.info(f"TX PID={pid} {addr} {vals}")
        msg = {"type": "osc_tx", "data": {"t": time.time(), "pid": pid, "addr": addr, "vals": vals}}
        self._broadcast(pid, msg)

    def _broadcast(self, pid: int, msg: dict):
        dead = set()
        for ws in self._pid_subs.get(pid, set()):
            try:
                task = asyncio.create_task(ws.send_str(json.dumps(msg)))
                task.add_done_callback(self._on_send_done)
            except Exception:
                dead.add(ws)
        for ws in self._global_subs:
            try:
                task = asyncio.create_task(ws.send_str(json.dumps(msg)))
                task.add_done_callback(self._on_send_done)
            except Exception:
                dead.add(ws)
        for ws in dead:
            self._global_subs.discard(ws)
            self._pid_subs[pid].discard(ws)
# =====================================================================

# ==================== Config ====================
@dataclass
class Config:
    cookie: str = AUTH_COOKIE
    user_agent: str = USER_AGENT
    proxy: str = PROXY_URL
    launch_exe: str = LAUNCH_EXE
    allow_groups: list[str] = field(default_factory=lambda: ALLOW_GROUPS.copy())
    exit_after_launch: bool = EXIT_AFTER_LAUNCH
    dedup_mode: str = DEDUPLICATE_MODE

    max_vrc: int = MAX_VRC_INSTANCES
    queue_delay: int = QUEUE_DELAY_SECONDS
    queue_max: int = QUEUE_MAX_SIZE

    redis_host: str = REDIS_HOST
    redis_port: int = REDIS_PORT
    redis_db: int = REDIS_DB
    redis_password: Optional[str] = REDIS_PASSWORD

    launch_timeout: int = LAUNCH_TIMEOUT
    poll_interval: float = POLL_INTERVAL
    heartbeat_interval: int = HEARTBEAT_INTERVAL

    fps_limit: int = VRC_FPS_LIMIT
    debug_mode: bool = VRC_DEBUG_MODE
    osc_enable: bool = VRC_OSC_ENABLE
    log_level: str = LOG_LEVEL

    webui_enable: bool = WEBUI_ENABLE
    webui_host: str = WEBUI_HOST
    webui_port: int = WEBUI_PORT
    webui_token: str = WEBUI_TOKEN

    @classmethod
    def from_args(cls) -> Config:
        parser = argparse.ArgumentParser(description="VRChat WebSocket 自动启动器")
        parser.add_argument("--cookie", "-c", default=AUTH_COOKIE)
        parser.add_argument("--ua", "-u", default=USER_AGENT)
        parser.add_argument("--proxy", "-p", default=PROXY_URL)
        parser.add_argument("--launch", "-l", default=LAUNCH_EXE)
        parser.add_argument("--allow-groups", "-g", default=",".join(ALLOW_GROUPS))
        parser.add_argument("--exit-after-launch", "-e", action="store_true", default=EXIT_AFTER_LAUNCH)
        parser.add_argument("--dedup-mode", "-d", default=DEDUPLICATE_MODE, choices=["none", "instance", "world"])
        parser.add_argument("--max-vrc", "-m", type=int, default=MAX_VRC_INSTANCES)
        parser.add_argument("--queue-delay", type=int, default=QUEUE_DELAY_SECONDS)
        parser.add_argument("--queue-max", type=int, default=QUEUE_MAX_SIZE)
        parser.add_argument("--redis-host", default=REDIS_HOST)
        parser.add_argument("--redis-port", type=int, default=REDIS_PORT)
        parser.add_argument("--redis-db", type=int, default=REDIS_DB)
        parser.add_argument("--redis-password", default=REDIS_PASSWORD)
        parser.add_argument("--timeout", type=int, default=LAUNCH_TIMEOUT)
        parser.add_argument("--poll-interval", type=float, default=POLL_INTERVAL)
        parser.add_argument("--heartbeat", type=int, default=HEARTBEAT_INTERVAL)
        parser.add_argument("--fps", type=int, default=VRC_FPS_LIMIT)
        parser.add_argument("--debug", action="store_true", default=VRC_DEBUG_MODE)
        parser.add_argument("--disable-osc", action="store_true", default=False)
        parser.add_argument("--log-level", default=LOG_LEVEL, choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
        parser.add_argument("--webui", action="store_true", default=WEBUI_ENABLE)
        parser.add_argument("--webui-host", default=WEBUI_HOST)
        parser.add_argument("--webui-port", type=int, default=WEBUI_PORT)
        parser.add_argument("--webui-token", default=WEBUI_TOKEN)

        args = parser.parse_args()
        allow_groups = []
        if args.allow_groups:
            allow_groups = [g.strip() for g in args.allow_groups.split(",") if g.strip()]
        return cls(
            cookie=args.cookie,
            user_agent=args.ua,
            proxy=args.proxy,
            launch_exe=args.launch,
            allow_groups=allow_groups,
            exit_after_launch=args.exit_after_launch,
            dedup_mode=args.dedup_mode,
            max_vrc=args.max_vrc,
            queue_delay=args.queue_delay,
            queue_max=args.queue_max,
            redis_host=args.redis_host,
            redis_port=args.redis_port,
            redis_db=args.redis_db,
            redis_password=args.redis_password or None,
            launch_timeout=args.timeout,
            poll_interval=args.poll_interval,
            heartbeat_interval=args.heartbeat,
            fps_limit=args.fps,
            debug_mode=args.debug,
            osc_enable=not args.disable_osc,
            log_level=args.log_level,
            webui_enable=args.webui,
            webui_host=args.webui_host,
            webui_port=args.webui_port,
            webui_token=args.webui_token,
        )

    def to_runtime_dict(self) -> dict:
        return {
            "launch_exe": self.launch_exe,
            "queue_max": self.queue_max,
            "max_vrc": self.max_vrc,
            "allow_groups": self.allow_groups,
            "dedup_mode": self.dedup_mode,
            "fps_limit": self.fps_limit,
            "debug_mode": self.debug_mode,
            "osc_enable": self.osc_enable,
            "webui_enable": self.webui_enable,
            "webui_host": self.webui_host,
            "webui_port": self.webui_port,
            "saved_at": time.time(),
        }
# =====================================================================


# ==================== StateStore ====================
class StateStore:
    def __init__(self, config: Config):
        self._cfg = config
        self._r: Optional[redis.Redis] = None

    async def connect(self) -> bool:
        try:
            self._r = redis.Redis(
                host=self._cfg.redis_host,
                port=self._cfg.redis_port,
                db=self._cfg.redis_db,
                password=self._cfg.redis_password,
                decode_responses=True,
            )
            await self._r.ping()
            logger.info(f"[REDIS] 已连接 {self._cfg.redis_host}:{self._cfg.redis_port}")
            return True
        except Exception as e:
            logger.error(f"[REDIS ERROR] {type(e).__name__}: {e}")
            return False

    @property
    def r(self) -> redis.Redis:
        if self._r is None:
            raise RuntimeError("Redis 未连接")
        return self._r

    async def enter_idle(self) -> None:
        snapshot = capture_snapshot()
        active_pids = set()
        try:
            data = await self.r.hgetall(RKEY_ACTIVE_INSTANCES)
            active_pids = {int(k) for k in data.keys()}
        except Exception:
            pass
        for vrc in snapshot['vrc']:
            vrc['source'] = 'script' if vrc['pid'] in active_pids else 'manual'
        for ac in snapshot['anticheat']:
            ac['source'] = 'zombie'
        await self.r.set(RKEY_IDLE_BASELINE, json.dumps(snapshot))
        await self.r.set(RKEY_LAUNCH_STATE, json.dumps({"state": "idle", "updated_at": time.time()}))
        logger.info(f"[IDLE] 基线已刷新: {len(snapshot['vrc'])} VRC, {len(snapshot['anticheat'])} 反作弊")

    async def acquire_launch_lock(self, world_id: str) -> bool:
        launch_data = json.dumps({
            "state": "launching",
            "launch_start": time.time(),
            "target_world_id": world_id,
        })
        # 先删除旧状态（enter_idle 用普通 set 写入 idle，nx=True 会因 key 已存在而失败）
        await self.r.delete(RKEY_LAUNCH_STATE)
        result = await self.r.set(RKEY_LAUNCH_STATE, launch_data, nx=True, ex=60)
        return result is not None

    async def release_launch_lock(self) -> None:
        try:
            await self.r.set(RKEY_LAUNCH_STATE, json.dumps({"state": "idle", "updated_at": time.time()}))
        except Exception as e:
            logger.error(f"[LOCK ERROR] {e}")

    @asynccontextmanager
    async def launch_lock(self, world_id: str):
        acquired = await self.acquire_launch_lock(world_id)
        try:
            yield acquired
        finally:
            if acquired:
                await self.release_launch_lock()

    async def archive_all_old(self) -> int:
        instances = await self.r.hgetall(RKEY_ACTIVE_INSTANCES)
        if not instances:
            return 0
        count = 0
        now = time.time()
        for pid_str, raw in instances.items():
            try:
                data = json.loads(raw)
                previous_status = data.get("status", "unknown")
                data["status"] = STATUS_ARCHIVED
                data["archived_at"] = now
                data["previous_status"] = previous_status
                await self.r.hset(RKEY_ACTIVE_INSTANCES, pid_str, json.dumps(data))
                count += 1
            except Exception as e:
                logger.error(f"[ARCHIVE ERROR] PID {pid_str}: {e}")
        if count:
            logger.info(f"[ARCHIVE] 已归档 {count} 个历史实例")
        return count

    async def register_instance(self, pid: int, data: dict) -> None:
        await self.r.hset(RKEY_ACTIVE_INSTANCES, str(pid), json.dumps(data))

    async def mark_terminated(self, pid_str: str, reason: str = "unknown") -> None:
        try:
            raw = await self.r.hget(RKEY_ACTIVE_INSTANCES, pid_str)
            if not raw:
                return
            data = json.loads(raw)
            if data.get("status") == STATUS_TERMINATED:
                return
            data["status"] = STATUS_TERMINATED
            data["terminated_at"] = time.time()
            data["terminated_reason"] = reason
            await self.r.hset(RKEY_ACTIVE_INSTANCES, pid_str, json.dumps(data))
            logger.info(f"[CLEANUP] 标记 PID {pid_str} 为已终止 ({reason})")
        except Exception as e:
            logger.error(f"[CLEANUP ERROR] PID {pid_str}: {e}")

    async def check_instance_alive(self, pid: int, osc_config: Optional[dict] = None) -> bool:
        try:
            proc = psutil.Process(pid)
            if proc.name() != VRCHAT_NAME:
                return False
        except psutil.NoSuchProcess:
            return False
        if osc_config and osc_config.get("vrc_out_port"):
            port = osc_config["vrc_out_port"]
            if is_port_in_use(port, socket.SOCK_DGRAM):
                return True
            logger.warning(f"[ALIVE CHECK] PID {pid} 进程存在但 OSC 端口 {port} 未监听")
            return False
        return True

    async def count_active(self) -> int:
        instances = await self.r.hgetall(RKEY_ACTIVE_INSTANCES)
        if not instances:
            return 0
        alive = 0
        dead = []
        for pid_str, raw in instances.items():
            try:
                pid = int(pid_str)
                data = json.loads(raw)
                if data.get("status") != STATUS_ACTIVE:
                    continue
                osc = data.get("osc_config")
                if not await self.check_instance_alive(pid, osc):
                    dead.append(pid_str)
                else:
                    alive += 1
            except Exception as e:
                logger.warning(f"[COUNT] PID={pid_str}: {e}")
        for pid_str in dead:
            await self.mark_terminated(pid_str, "process_not_found")
        return alive

    async def check_limit(self) -> bool:
        if self._cfg.max_vrc <= 0:
            return True
        current = await self.count_active()
        if current >= self._cfg.max_vrc:
            logger.warning(f"[LIMIT] 已达最大实例数 {current}/{self._cfg.max_vrc}")
            return False
        logger.info(f"[LIMIT] 当前实例数 {current}/{self._cfg.max_vrc}，允许启动")
        return True

    async def should_skip_duplicate(self, world_id: str) -> bool:
        if self._cfg.dedup_mode == "none":
            return False
        instances = await self.r.hgetall(RKEY_ACTIVE_INSTANCES)
        if not instances:
            return False
        for pid_str, raw in instances.items():
            try:
                pid = int(pid_str)
                data = json.loads(raw)
                if data.get("status") != STATUS_ACTIVE:
                    continue
                if not await self.check_instance_alive(pid, data.get("osc_config")):
                    continue
                existing = data.get("world_id", "")
                if self._cfg.dedup_mode == "instance":
                    if existing == world_id:
                        logger.info(f"[DEDUP] 跳过：PID={pid_str} 已在相同实例")
                        return True
                elif self._cfg.dedup_mode == "world":
                    existing_base = existing.split(":")[0] if ":" in existing else existing
                    new_base = world_id.split(":")[0] if ":" in world_id else world_id
                    if existing_base == new_base:
                        logger.info(f"[DEDUP] 跳过：PID={pid_str} 在同一世界")
                        return True
            except Exception as e:
                logger.warning(f"[DEDUP] PID={pid_str}: {e}")
        return False

    async def queue_push(self, data: dict) -> int:
        await self.r.rpush(RKEY_INVITE_QUEUE, json.dumps(data))
        while await self.r.llen(RKEY_INVITE_QUEUE) > self._cfg.queue_max:
            await self.r.lpop(RKEY_INVITE_QUEUE)
        return await self.r.llen(RKEY_INVITE_QUEUE)

    async def queue_pop(self) -> Optional[dict]:
        raw = await self.r.lpop(RKEY_INVITE_QUEUE)
        return json.loads(raw) if raw else None

    async def queue_repush(self, data: dict) -> None:
        await self.r.rpush(RKEY_INVITE_QUEUE, json.dumps(data))
        while await self.r.llen(RKEY_INVITE_QUEUE) > self._cfg.queue_max:
            dropped = await self.r.lpop(RKEY_INVITE_QUEUE)
            if dropped:
                logger.warning("[QUEUE] 重入队导致溢出，淘汰最旧邀请")

    async def queue_len(self) -> int:
        return await self.r.llen(RKEY_INVITE_QUEUE)

    async def save_runtime_config(self) -> None:
        await self.r.set(RKEY_RUNTIME_CONFIG, json.dumps(self._cfg.to_runtime_dict()))

    async def load_runtime_config(self) -> Optional[dict]:
        raw = await self.r.get(RKEY_RUNTIME_CONFIG)
        return json.loads(raw) if raw else None

    # ---- WebUI 辅助方法 ----
    async def get_all_instances(self) -> List[dict]:
        instances = await self.r.hgetall(RKEY_ACTIVE_INSTANCES)
        result = []
        for pid_str, raw in instances.items():
            try:
                data = json.loads(raw)
                data["pid_str"] = pid_str
                result.append(data)
            except Exception:
                pass
        return result

    async def get_queued_invites(self) -> List[dict]:
        raw_list = await self.r.lrange(RKEY_INVITE_QUEUE, 0, -1)
        return [json.loads(x) for x in raw_list]

    async def get_launch_state(self) -> dict:
        raw = await self.r.get(RKEY_LAUNCH_STATE)
        return json.loads(raw) if raw else {"state": "idle"}

    async def get_instance_by_pid(self, pid: int) -> Optional[dict]:
        raw = await self.r.hget(RKEY_ACTIVE_INSTANCES, str(pid))
        return json.loads(raw) if raw else None

    async def update_instance_field(self, pid: int, field: str, value: Any) -> bool:
        raw = await self.r.hget(RKEY_ACTIVE_INSTANCES, str(pid))
        if not raw:
            return False
        data = json.loads(raw)
        data[field] = value
        await self.r.hset(RKEY_ACTIVE_INSTANCES, str(pid), json.dumps(data))
        return True
# =====================================================================

# ==================== OSCManager ====================
class OSCManager:
    class OSCClient:
        def __init__(self, pid: int, target_ip: str, target_port: int):
            self.pid = pid
            self._addr = (target_ip, target_port)
            self._transport: Optional[asyncio.DatagramTransport] = None

        async def connect(self) -> None:
            loop = asyncio.get_event_loop()
            self._transport, _ = await loop.create_datagram_endpoint(
                asyncio.DatagramProtocol,
                remote_addr=self._addr
            )

        def send(self, address: str, *values) -> None:
            if not self._transport:
                raise RuntimeError("未连接")
            packet = self._build_packet(address, values)
            self._transport.sendto(packet)

        def close(self) -> None:
            if self._transport:
                self._transport.close()
                self._transport = None

        @staticmethod
        def _build_packet(address: str, values) -> bytes:
            from pythonosc.osc_message_builder import OscMessageBuilder
            builder = OscMessageBuilder(address=address)
            for v in values:
                builder.add_arg(v)
            return builder.build().dgram

    class OSCServer:
        def __init__(self, pid: int, listen_port: int, on_message: Any):
            self.pid = pid
            self._port = listen_port
            self._on_message = on_message
            self._transport: Optional[asyncio.DatagramTransport] = None

        async def start(self) -> None:
            loop = asyncio.get_event_loop()
            self._transport, _ = await loop.create_datagram_endpoint(
                lambda: OSCManager._OSCProtocol(self._on_packet),
                local_addr=('127.0.0.1', self._port)  # 明确绑定到localhost
            )
            logger.info(f"[OSC] Server PID={self.pid} 监听 127.0.0.1:{self._port}")

        def _on_packet(self, data: bytes, _addr: tuple) -> None:
            try:
                from pythonosc.osc_packet import OscPacket
                packet = OscPacket(data)
                for message in packet.messages:
                    # python-osc >= 1.9: OscPacket.messages 返回 TimedMessage 包装
                    # （含 .message 内部对象）；旧版直接返回 OscMessage
                    if hasattr(message, "message"):
                        message = message.message
                    self._on_message(self.pid, message.address, list(message.params))
            except Exception as e:
                logger.warning(f"[OSC] 解析失败 PID={self.pid}: {e}")

        def close(self) -> None:
            if self._transport:
                self._transport.close()
                self._transport = None

    class _OSCProtocol(asyncio.DatagramProtocol):
        def __init__(self, callback: Any):
            self._cb = callback

        def datagram_received(self, data: bytes, addr: tuple) -> None:
            self._cb(data, addr)

    class RuleEngine:
        RULES = OSC_RULES

        def match(self, pid: int, address: str, values: list) -> List[dict]:
            actions = []
            for rule in self.RULES:
                trig = rule["trigger"]
                if not self._check_trigger(trig, address, values):
                    continue
                for act in rule.get("actions", []):
                    actions.append({
                        "pid": pid,
                        "address": act["address"],
                        "values": act["values"],
                        "delay": act.get("delay", 0),
                    })
            return actions

        def _check_trigger(self, trig: Any, address: str, values: list) -> bool:
            if trig.get("address") and trig["address"] != address:
                return False
            if "value" in trig and (not values or values[0] != trig["value"]):
                return False
            return True

    def __init__(self, store: StateStore, bridge: Optional[OSCLoBridge] = None):
        self._store = store
        self._clients: Dict[int, OSCManager.OSCClient] = {}
        self._servers: Dict[int, OSCManager.OSCServer] = {}
        self._chatbox_tasks: Dict[int, asyncio.Task] = {}
        self._engine = OSCManager.RuleEngine()
        self._lock = asyncio.Lock()
        self._bridge = bridge
        self._chat_interval = OSC_CHATBOX_INTERVAL
        self._chat_templates = OSC_CHATBOX_MESSAGES

    async def refresh(self) -> None:
        instances = await self._store.r.hgetall(RKEY_ACTIVE_INSTANCES)
        new_pids = set()
        for pid_str, raw in instances.items():
            try:
                data = json.loads(raw)
                if data.get("status") not in (STATUS_ACTIVE, STATUS_CONNECTING):
                    continue
                pid = int(pid_str)
                osc = data.get("osc_config")
                if not osc:
                    continue
                new_pids.add(pid)
                async with self._lock:
                    if pid not in self._clients:
                        await self._add_instance(pid, osc, data)
            except Exception as e:
                logger.warning(f"[OSC] refresh 失败 PID={pid_str}: {e}")
        async with self._lock:
            for pid in list(self._clients.keys()):
                if pid not in new_pids:
                    await self._remove_instance(pid)

    async def _add_instance(self, pid: int, osc: dict, instance_data: dict) -> None:
        # osc配置说明：
        #   vrc_in_port: VRChat监听的端口 → 脚本Client发送到此端口
        #   vrc_out_port: VRChat发送到的端口 → 脚本Server监听此端口
        client = OSCManager.OSCClient(pid, osc["vrc_out_ip"], osc["vrc_in_port"])
        await client.connect()
        server = OSCManager.OSCServer(pid, osc["vrc_out_port"], self._on_osc_message)
        await server.start()
        self._clients[pid] = client
        self._servers[pid] = server
        ctx = {
            "pid": pid,
            "world_name": instance_data.get("world_name", "Unknown"),
            "sender": instance_data.get("sender", "Unknown"),
        }
        self._chatbox_tasks[pid] = asyncio.create_task(
            self._chatbox_loop(pid, ctx)
        )
        logger.info(f"[OSC] 实例 PID={pid} 双向连接建立 (脚本→VRChat:{osc['vrc_in_port']}, VRChat→脚本:{osc['vrc_out_port']})")

    async def _remove_instance(self, pid: int) -> None:
        if pid in self._chatbox_tasks:
            self._chatbox_tasks.pop(pid).cancel()
        if pid in self._clients:
            self._clients.pop(pid).close()
        if pid in self._servers:
            self._servers.pop(pid).close()
        logger.info(f"[OSC] 实例 PID={pid} 已清理")

    def _on_osc_message(self, pid: int, address: str, values: list) -> None:
        # 检测 /avatar/change 消息以判定进入世界
        if address == "/avatar/change":
            task = asyncio.create_task(self._handle_avatar_change(pid, values))
            task.add_done_callback(_log_task_exception)
        
        if self._bridge:
            self._bridge.log_rx(pid, address, values)
        actions = self._engine.match(pid, address, values)
        for act in actions:
            logger.info(f"[OSC RULE HIT] PID={pid} {address} {values} -> {act['address']} {act['values']}")
            task = asyncio.create_task(self._execute_delayed(act))
            task.add_done_callback(_log_task_exception)

    async def _handle_avatar_change(self, pid: int, values: list) -> None:
        """处理Avatar切换事件，用于判定是否真正进入世界"""
        if not values:
            return
        
        avatar_id = values[0]
        raw = await self._store.r.hget(RKEY_ACTIVE_INSTANCES, str(pid))
        if not raw:
            return
        
        data = json.loads(raw)
        status = data.get("status")
        prev_avatar = data.get("current_avatar")
        
        if status == STATUS_CONNECTING:
            # 首次进入世界
            await self._on_first_world_enter(pid, avatar_id, data)
        elif status == STATUS_ACTIVE:
            # Avatar切换或世界重连
            await self._on_avatar_switch(pid, avatar_id, prev_avatar, data)

    async def _on_first_world_enter(self, pid: int, avatar_id: str, data: dict) -> None:
        """首次进入世界：CONNECTING → ACTIVE"""
        now = time.time()
        connect_time = now - data.get("connecting_started_at", now)
        
        data.update({
            "status": STATUS_ACTIVE,
            "current_avatar": avatar_id,
            "world_entered_at": now,
            "connect_duration": round(connect_time, 1),
            "avatar_change_count": 1,
        })
        data.pop("connecting_started_at", None)
        
        await self._store.r.hset(RKEY_ACTIVE_INSTANCES, str(pid), json.dumps(data))
        
        # 此时才建立OSC连接
        await self.refresh()
        
        # 此时才触发队列调度
        if self._session:
            await self._session._schedule_queue()
        
        logger.info(f"[WORLD ENTERED] PID={pid} 已进入世界 (Avatar: {avatar_id}, 耗时: {connect_time:.1f}s)")

    async def _on_avatar_switch(self, pid: int, new_avatar: str, 
                                prev_avatar: Optional[str], data: dict) -> None:
        """Avatar切换事件处理"""
        change_count = data.get("avatar_change_count", 0) + 1
        
        if prev_avatar and new_avatar != prev_avatar:
            # 情况A：模型更换（运维操作）
            logger.info(f"[AVATAR CHANGE] PID={pid} 模型更换: {prev_avatar} → {new_avatar}")
            await self._store.update_instance_field(pid, "current_avatar", new_avatar)
            await self._store.update_instance_field(pid, "avatar_change_count", change_count)
            
        elif prev_avatar and new_avatar == prev_avatar:
            # 情况B：世界重连（网络波动）⚠️
            logger.warning(f"[WORLD RECONNECT] PID={pid} 检测到世界重连 (Avatar: {new_avatar})")
            
            await self._store.update_instance_field(pid, "status", STATUS_NEEDS_ATTENTION)
            await self._store.update_instance_field(pid, "attention_reason", 
                                                    "world_reconnect_detected")
            await self._store.update_instance_field(pid, "attention_at", time.time())
            
            # 通知WebUI
            if hasattr(self, '_session') and self._session:
                await self._session._notify_attention_needed(
                    pid, "检测到世界重连，请手动确认状态")

    async def _execute_delayed(self, action: dict) -> None:
        delay = action.get("delay", 0)
        if delay > 0:
            await asyncio.sleep(delay)
        await self.send(action["pid"], action["address"], *action["values"])

    async def send(self, pid: int, address: str, *values) -> bool:
        async with self._lock:
            client = self._clients.get(pid)
        if not client:
            return False
        try:
            client.send(address, *values)
            if self._bridge:
                self._bridge.log_tx(pid, address, list(values))
            return True
        except Exception as e:
            logger.error(f"[OSC] 发送失败 PID={pid}: {e}")
            return False

    async def broadcast(self, address: str, *values) -> Dict[int, bool]:
        results = {}
        async with self._lock:
            pids = list(self._clients.keys())
        for pid in pids:
            results[pid] = await self.send(pid, address, *values)
        return results

    async def _chatbox_loop(self, pid: int, ctx: dict) -> None:
        idx = 0
        while True:
            async with self._lock:
                if pid not in self._clients:
                    break
            try:
                template = self._chat_templates[idx % len(self._chat_templates)]
                msg = template.format(
                    pid=pid,
                    timestamp=time.strftime("%H:%M:%S"),
                    world_name=ctx.get("world_name", "Unknown"),
                    sender=ctx.get("sender", "Unknown"),
                )
                await self.send(pid, "/chatbox/input", msg, True, True)
                idx += 1
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"[OSC CHAT] PID={pid} 失败: {e}")
            await asyncio.sleep(self._chat_interval)

    async def close(self) -> None:
        async with self._lock:
            for pid in list(self._clients.keys()):
                await self._remove_instance(pid)
# =====================================================================

# ==================== Launcher ====================
class Launcher:
    def __init__(self, config: Config, store: StateStore):
        self._cfg = config
        self._store = store

    async def launch_and_detect(self, world_id: str, group_id: Optional[str],
                               world_name: str, sender: str,
                               source: str = "invite") -> bool:
        pre_raw = await self._store.r.get(RKEY_IDLE_BASELINE)
        if not pre_raw:
            logger.error("[ERROR] 无 idle_baseline，状态异常")
            return False
        pre_snapshot = json.loads(pre_raw)
        launch_start = time.time()
        launch_url = f"vrchat://launch?id={world_id}"
        launch_cmd = [self._cfg.launch_exe, launch_url]
        if self._cfg.fps_limit > 0:
            launch_cmd.append(f"--fps={self._cfg.fps_limit}")
        if self._cfg.debug_mode:
            launch_cmd.extend(["--enable-debug-gui", "--enable-sdk-log-levels"])
        osc_config = None
        osc_error_msg = None
        if self._cfg.osc_enable:
            try:
                vrc_in_port = find_available_port(OSC_VRC_IN_BASE_PORT)
                vrc_out_port = find_available_port(OSC_VRC_OUT_BASE_PORT)
                osc_config = {
                    "vrc_in_port": vrc_in_port,       # VRChat监听的端口（脚本发送目标）
                    "vrc_out_ip": "127.0.0.1",
                    "vrc_out_port": vrc_out_port,     # VRChat发送的目标端口（脚本监听）
                }
                launch_cmd.append(f"--osc={vrc_in_port}:127.0.0.1:{vrc_out_port}")
                logger.info(f"[OSC] 已配置: VRChat监听{vrc_in_port}, 发送到127.0.0.1:{vrc_out_port}")
            except RuntimeError as e:
                osc_error_msg = str(e)
                logger.error(f"[OSC ERROR] {e}，禁用 OSC 继续")
                osc_config = None
        logger.info(f"\n[LAUNCH] {self._cfg.launch_exe} {' '.join(launch_cmd[1:])}")
        logger.info(f"         工作目录: {Path(self._cfg.launch_exe).parent}")
        try:
            subprocess.Popen(launch_cmd, cwd=str(Path(self._cfg.launch_exe).parent))
        except Exception as e:
            logger.error(f"[LAUNCH ERROR] {type(e).__name__}: {e}")
            return False
        result = await self._race_detect(pre_snapshot, launch_start)
        if result["success"]:
            pid = result["pid"]
            try:
                process_create_time = psutil.Process(pid).create_time()
            except psutil.Error:
                process_create_time = None
            await self._store.register_instance(pid, {
                "pid": pid,
                "process_create_time": process_create_time,
                "world_id": world_id,
                "group_id": group_id,
                "world_name": world_name,
                "sender": sender,
                "launch_url": launch_url,
                "launch_time": launch_start,
                "detect_time": time.time(),
                "detect_method": "manual_restart" if source == "manual_restart" else result["method"],
                "fps_limit": self._cfg.fps_limit,
                "debug_mode": self._cfg.debug_mode,
                "osc_config": osc_config,
                "osc_error": osc_error_msg if osc_config is None else None,
                "status": STATUS_CONNECTING,  # 等待进入世界
                "connecting_started_at": time.time(),
                "current_avatar": None,
                "avatar_change_count": 0,
            })
            logger.info(f"[SUCCESS] PID={pid}, method={result['method']}")
            logger.info(f"[CONNECTING] PID={pid} 正在加载世界...")
            
            # 启动超时监控
            if hasattr(self, '_session') and self._session:
                self._session._spawn(self._session._monitor_connecting_timeout(pid))
        else:
            logger.error(f"[FAIL] {result['reason']}")
        return result["success"]

    async def _race_detect(self, pre_snapshot: dict, launch_start: float) -> dict:
        pre_vrc = {(p['pid'], p['create_time']) for p in pre_snapshot.get('vrc', [])}
        pre_ac = {(p['pid'], p['create_time']) for p in pre_snapshot.get('anticheat', [])}
        tracked_ac = None
        q = queue.Queue()
        stop = threading.Event()
        wmi_task = None
        try:
            wmi_task = asyncio.create_task(
                asyncio.to_thread(self._wmi_watch, q, stop, self._cfg.launch_timeout)
            )
        except Exception as e:
            logger.error(f"[WMI] 备用订阅未启动: {e}")
        try:
            while time.time() - launch_start < self._cfg.launch_timeout:
                while not q.empty():
                    try:
                        evt = q.get_nowait()
                        if evt["name"] == VRCHAT_NAME:
                            proc = psutil.Process(evt["pid"])
                            ct = proc.create_time()
                            if (evt["pid"], ct) not in pre_vrc and ct > launch_start:
                                return {"success": True, "pid": evt["pid"], "method": "wmi_event"}
                        elif evt["name"] == ANTICHEAT_NAME:
                            proc = psutil.Process(evt["pid"])
                            ct = proc.create_time()
                            if (evt["pid"], ct) not in pre_ac:
                                tracked_ac = (evt["pid"], ct)
                                logger.info(f"[WMI] 发现反作弊 PID={evt['pid']}")
                    except (queue.Empty, psutil.NoSuchProcess):
                        pass
                snap = capture_snapshot()
                new_vrc = [p for p in snap['vrc']
                          if (p['pid'], p['create_time']) not in pre_vrc]
                if new_vrc:
                    winner = max(new_vrc, key=lambda x: x['create_time'])
                    return {"success": True, "pid": winner['pid'], "method": "immediate_vrc"}
                cur_ac = {(p['pid'], p['create_time']) for p in snap['anticheat']}
                new_ac = [p for p in snap['anticheat']
                         if (p['pid'], p['create_time']) not in pre_ac]
                if new_ac and not tracked_ac:
                    chosen = max(new_ac, key=lambda x: x['create_time'])
                    tracked_ac = (chosen['pid'], chosen['create_time'])
                    logger.info(f"[DETECT] 发现新反作弊 PID={chosen['pid']}")
                if tracked_ac and tracked_ac not in cur_ac:
                    logger.info("[DETECT] 反作弊已退出")
                    new_vrc2 = [p for p in snap['vrc']
                               if (p['pid'], p['create_time']) not in pre_vrc
                               and p['create_time'] > launch_start]
                    if new_vrc2:
                        winner = max(new_vrc2, key=lambda x: x['create_time'])
                        return {"success": True, "pid": winner['pid'], "method": "anticheat_exit"}
                    return {"success": False, "reason": "反作弊退出但无新 VRC"}
                await asyncio.sleep(self._cfg.poll_interval)
            snap = capture_snapshot()
            new_vrc = [p for p in snap['vrc']
                      if (p['pid'], p['create_time']) not in pre_vrc]
            if new_vrc:
                winner = max(new_vrc, key=lambda x: x['create_time'])
                return {"success": True, "pid": winner['pid'], "method": "timeout_recovery"}
            return {"success": False, "reason": f"超时 {self._cfg.launch_timeout}s，无新 VRC"}
        finally:
            stop.set()
            if wmi_task:
                wmi_task.cancel()
                try:
                    await asyncio.wait_for(wmi_task, timeout=2.0)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass

    @staticmethod
    def _wmi_watch(q: queue.Queue, stop: threading.Event, timeout: float):
        if not WMI_AVAILABLE:
            return
        pythoncom.CoInitialize()
        try:
            c = wmi.WMI()
            watcher = c.Win32_Process.watch_for(creation=True, delay_secs=0)
            start = time.time()
            while not stop.is_set() and time.time() - start < timeout:
                try:
                    proc = watcher(timeout_ms=500)
                    if proc and proc.Name in (VRCHAT_NAME, ANTICHEAT_NAME):
                        q.put_nowait({"name": proc.Name, "pid": proc.ProcessId})
                except Exception as e:
                    logger.debug(f"[WMI] 查询异常: {e}")
        except Exception as e:
            logger.error(f"[WMI] 初始化失败: {e}")
        finally:
            pythoncom.CoUninitialize()
# =====================================================================

# ==================== WebUIManager ====================
class WebUIManager:
    """aiohttp 本地 Web 面板，零外部静态文件依赖"""

    def __init__(self, config: Config, store: StateStore,
                 osc_mgr: OSCManager, launcher: Launcher,
                 bridge: OSCLoBridge, monitor: SystemMonitor):
        self.cfg = config
        self.store = store
        self.osc = osc_mgr
        self.launcher = launcher
        self.bridge = bridge
        self.monitor = monitor
        self.app = web.Application(middlewares=[self._auth_middleware])
        self._setup_routes()
        self._broadcast_task: Optional[asyncio.Task] = None
        self._ws_clients: Set[web.WebSocketResponse] = set()
        self._field_types = {f.name: f.type for f in fields(self.cfg)}

    def _setup_routes(self):
        self.app.router.add_get('/', self._index)
        self.app.router.add_get('/ws', self._ws_handler)
        self.app.router.add_get('/api/instances', self._api_instances)
        self.app.router.add_get('/api/system', self._api_system)
        self.app.router.add_get('/api/instance/{pid}', self._api_instance_detail)
        self.app.router.add_post('/api/instance/{pid}/kill', self._api_kill)
        self.app.router.add_post('/api/instance/{pid}/restart', self._api_restart)
        self.app.router.add_get('/api/config', self._api_config_get)
        self.app.router.add_post('/api/config', self._api_config_post)
        self.app.router.add_post('/api/osc/send', self._api_osc_send)
        self.app.router.add_post('/api/instance/{pid}/set_status', self._api_set_status)

    @web.middleware
    async def _auth_middleware(self, request, handler):
        token = (request.cookies.get('webui_token') or
                 request.headers.get('Authorization', '').replace('Bearer ', '') or
                 request.query.get('token', ''))
        if token != self.cfg.webui_token:
            if request.headers.get('Accept', '').find('text/html') >= 0 or request.path == '/':
                return web.Response(
                    text=_401_HTML,
                    status=401,
                    content_type='text/html',
                    headers={'WWW-Authenticate': 'Bearer'}
                )
            return web.json_response({'error': 'Unauthorized', 'reload': True}, status=401)
        response = await handler(request)
        if isinstance(response, web.Response):
            response.set_cookie('webui_token', token, max_age=86400, httponly=True, samesite='Strict')
        return response

    async def start(self):
        runner = web.AppRunner(self.app)
        await runner.setup()
        site = web.TCPSite(runner, self.cfg.webui_host, self.cfg.webui_port)
        await site.start()
        logger.info(f"[WEBUI] 面板已启动 http://{self.cfg.webui_host}:{self.cfg.webui_port}")
        self._broadcast_task = asyncio.create_task(self._broadcast_loop())

    async def stop(self):
        if self._broadcast_task:
            self._broadcast_task.cancel()
            try:
                await self._broadcast_task
            except asyncio.CancelledError:
                pass
        for ws in list(self._ws_clients):
            await ws.close()

    async def _broadcast_loop(self):
        while True:
            try:
                await asyncio.sleep(2)
                snapshot = {
                    "type": "system_update",
                    "data": self.monitor.snapshot()
                }
                dead = set()
                for ws in self._ws_clients:
                    try:
                        await ws.send_str(json.dumps(snapshot))
                    except Exception:
                        dead.add(ws)
                self._ws_clients -= dead
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[WEBUI BROADCAST] {e}")

    async def _index(self, _request):
        return web.Response(text=_DASHBOARD_HTML, content_type='text/html')

    async def _ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._ws_clients.add(ws)
        self.bridge.subscribe_global(ws)
        try:
            # 发送初始全量
            instances = await self.store.get_all_instances()
            queued = await self.store.get_queued_invites()
            launch_state = await self.store.get_launch_state()
            await ws.send_str(json.dumps({
                "type": "init",
                "instances": instances,
                "queued": queued,
                "launch_state": launch_state,
                "config": self.cfg.to_runtime_dict(),
                "system": self.monitor.snapshot()
            }))
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        cmd = json.loads(msg.data)
                        await self._handle_ws_cmd(ws, cmd)
                    except Exception as e:
                        await ws.send_str(json.dumps({"type": "error", "data": str(e)}))
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    break
        finally:
            self._ws_clients.discard(ws)
            self.bridge.unsubscribe_all(ws)
        return ws

    async def _handle_ws_cmd(self, ws, cmd: dict):
        action = cmd.get('action')
        if action == 'subscribe':
            pid = cmd.get('pid')
            if pid is not None:
                self.bridge.subscribe(pid, ws)
                await ws.send_str(json.dumps({"type": "subscribed", "pid": pid}))
        elif action == 'unsubscribe':
            pid = cmd.get('pid')
            if pid is not None:
                self.bridge.unsubscribe(pid, ws)
        elif action == 'kill':
            pid = cmd.get('pid')
            if pid:
                response = await self._do_kill(int(pid))
                try:
                    result = json.loads(response.text)
                except Exception:
                    result = {"ok": False, "error": "kill failed"}
                await ws.send_str(json.dumps({
                    "type": "kill_result",
                    "pid": int(pid),
                    "ok": result.get("ok", False),
                    "error": result.get("error")
                }))
        elif action == 'refresh_instances':
            instances = await self.store.get_all_instances()
            await ws.send_str(json.dumps({"type": "instances_update", "data": instances}))

    async def _api_instances(self, _request):
        instances = await self.store.get_all_instances()
        queued = await self.store.get_queued_invites()
        launch_state = await self.store.get_launch_state()
        return web.json_response({
            "instances": instances,
            "queued": queued,
            "launch_state": launch_state
        })

    async def _api_system(self, _request):
        return web.json_response(self.monitor.snapshot())

    async def _api_instance_detail(self, request):
        pid = int(request.match_info['pid'])
        data = await self.store.get_instance_by_pid(pid)
        if not data:
            return web.json_response({"error": "Not found"}, status=404)
        metrics = self.monitor.instance_metrics(pid)
        data['metrics'] = metrics
        return web.json_response(data)

    async def _kill_registered_instance(self, pid: int, reason: str) -> tuple[bool, Optional[str], dict]:
        inst = await self.store.get_instance_by_pid(pid)
        if not inst:
            return False, "实例未登记，拒绝终止", {}
        proc, error = validate_vrchat_process(pid, inst.get("process_create_time"))
        if error:
            return False, error, inst
        proc.kill()
        await self.store.mark_terminated(str(pid), reason)
        return True, None, inst

    async def _api_kill(self, request):
        pid = int(request.match_info['pid'])
        return await self._do_kill(pid)

    async def _do_kill(self, pid: int, ws=None):
        try:
            ok, error, inst = await self._kill_registered_instance(pid, "webui_force_kill")
            if not ok:
                result = {"ok": False, "error": error}
                if ws:
                    await ws.send_str(json.dumps({"type": "kill_result", "pid": pid, **result}))
                return web.json_response(result, status=400)
            old_status = inst.get("status", "unknown") if inst else "unknown"
            
            logger.info(f"[FORCE KILL] PID={pid} 原状态={old_status}")
            
            # 广播实例列表更新
            instances = await self.store.get_all_instances()
            for client in self._ws_clients:
                try:
                    await client.send_str(json.dumps({"type": "instances_update", "data": instances}))
                except:
                    pass
            return web.json_response({"ok": True})
        except Exception as e:
            result = {"ok": False, "error": str(e)}
            if ws:
                await ws.send_str(json.dumps({"type": "kill_result", "pid": pid, **result}))
            return web.json_response(result)

    async def _api_set_status(self, request):
        """允许用户手动设置实例状态（仅用于 needs_attention 或 connecting）"""
        pid = int(request.match_info['pid'])
        body = await request.json()
        new_status = body.get('status')
        
        if new_status not in (STATUS_ACTIVE, STATUS_TERMINATED):
            return web.json_response({"error": "只能设置为 active 或 terminated"}, status=400)
        
        data = await self.store.get_instance_by_pid(pid)
        if not data:
            return web.json_response({"error": "实例不存在"}, status=404)
        
        current_status = data.get("status")
        if current_status not in (STATUS_NEEDS_ATTENTION, STATUS_CONNECTING):
            return web.json_response(
                {"error": f"只能干预 needs_attention 或 connecting 状态 (当前: {current_status})"}, 
                status=400)
        
        # 更新状态
        await self.store.update_instance_field(pid, "status", new_status)
        await self.store.update_instance_field(pid, "manual_adjusted_at", time.time())
        await self.store.update_instance_field(pid, "manual_adjusted_by", "webui")
        await self.store.update_instance_field(pid, "previous_status", current_status)
        
        if new_status == STATUS_ACTIVE:
            # 用户确认为运行中，重新建立OSC连接
            await self.osc.refresh()
            if hasattr(self.launcher, '_session'):
                await self.launcher._session._schedule_queue()
            logger.info(f"[MANUAL] PID={pid} 用户从 {current_status} 确认为运行中")
        else:
            # 用户确认为已停止（但不杀进程）
            logger.info(f"[MANUAL] PID={pid} 用户标记为已停止")
        
        # 广播更新
        instances = await self.store.get_all_instances()
        for client in self._ws_clients:
            try:
                await client.send_str(json.dumps({"type": "instances_update", "data": instances}))
            except:
                pass
        
        return web.json_response({"ok": True, "status": new_status})

    async def _api_restart(self, request):
        pid = int(request.match_info['pid'])
        data = await self.store.get_instance_by_pid(pid)
        if not data:
            return web.json_response({"ok": False, "error": "Instance not found"}, status=404)
        await self.store.queue_push({
            "sender": data.get("sender", "Unknown"),
            "world_id": data.get("world_id", ""),
            "world_name": data.get("world_name", "Unknown"),
            "group_id": data.get("group_id"),
            "source": "manual_restart",
            "queued_at": time.time(),
        })
        ok, error, _ = await self._kill_registered_instance(pid, "webui_restart")
        if not ok and error != "进程不存在":
            return web.json_response({"ok": False, "error": error}, status=400)
        # 入队后立即触发队列调度，否则队列无人处理
        if hasattr(self.launcher, '_session') and self.launcher._session:
            await self.launcher._session._schedule_queue()
        return web.json_response({"ok": True, "message": "已入队重启"})

    async def _api_config_get(self, _request):
        d = self.cfg.to_runtime_dict()
        # 脱敏
        d.pop('cookie', None)
        d.pop('redis_password', None)
        return web.json_response(d)

    async def _api_config_post(self, request):
        body = await request.json()
        allowed_fields = {
            'allow_groups',
            'dedup_mode',
            'max_vrc',
            'queue_delay',
            'queue_max',
            'launch_timeout',
            'poll_interval',
            'heartbeat_interval',
            'fps_limit',
            'debug_mode',
            'osc_enable',
            'log_level',
        }

        def parse_bool(value):
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in ("1", "true", "yes", "on"):
                    return True
                if lowered in ("0", "false", "no", "off"):
                    return False
            if isinstance(value, (int, float)):
                return bool(value)
            raise ValueError("invalid bool")

        def parse_groups(value):
            groups = value
            if isinstance(value, str):
                groups = [g.strip() for g in value.split(",") if g.strip()]
            if not isinstance(groups, list) or not groups:
                raise ValueError("allow_groups must be a non-empty list")
            cleaned = []
            for group_id in groups:
                if not isinstance(group_id, str) or not re.fullmatch(r"grp_[0-9a-fA-F-]{36}", group_id):
                    raise ValueError("invalid group id")
                cleaned.append(group_id)
            return cleaned

        validators = {
            'allow_groups': parse_groups,
            'dedup_mode': lambda v: v if v in ("none", "instance", "world") else (_ for _ in ()).throw(ValueError("invalid dedup_mode")),
            'max_vrc': lambda v: max(1, min(20, int(v))),
            'queue_delay': lambda v: max(0, min(3600, int(v))),
            'queue_max': lambda v: max(0, min(100, int(v))),
            'launch_timeout': lambda v: max(5, min(600, int(v))),
            'poll_interval': lambda v: max(0.1, min(10.0, float(v))),
            'heartbeat_interval': lambda v: max(5, min(600, int(v))),
            'fps_limit': lambda v: max(0, min(240, int(v))),
            'debug_mode': parse_bool,
            'osc_enable': parse_bool,
            'log_level': lambda v: v if v in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL") else (_ for _ in ()).throw(ValueError("invalid log_level")),
        }

        updated = {}
        rejected = {}
        for k, v in body.items():
            if k not in allowed_fields:
                rejected[k] = "field is not runtime-editable"
                continue
            try:
                v = validators[k](v)
            except (ValueError, TypeError) as e:
                rejected[k] = str(e)
                continue
            setattr(self.cfg, k, v)
            updated[k] = v
        await self.store.save_runtime_config()
        for client in self._ws_clients:
            try:
                await client.send_str(json.dumps({"type": "config_updated", "data": updated}))
            except:
                pass
        return web.json_response({"ok": True, "updated": updated, "rejected": rejected})

    async def _api_osc_send(self, request):
        body = await request.json()
        pid = body.get('pid')
        address = body.get('address')
        values = body.get('values', [])
        if pid is None or not address:
            return web.json_response({"ok": False, "error": "Missing pid or address"}, status=400)
        ok = await self.osc.send(pid, address, *values)
        return web.json_response({"ok": ok})
# =====================================================================

# ==================== 401 页面 ====================
_401_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Authentication Required</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{
    background:#0d1117;
    color:#c9d1d9;
    font-family:'JetBrains Maple Mono',monospace;
    display:flex;
    align-items:center;
    justify-content:center;
    height:100vh;
    flex-direction:column;
    gap:20px;
}
.lock{font-size:80px;animation:shake 1s ease-in-out infinite}
@keyframes shake{0%,100%{transform:rotate(0)}25%{transform:rotate(-10deg)}75%{transform:rotate(10deg)}}
h1{color:#f85149;font-size:28px}
p{color:#8b949e;font-size:14px}
.reload{
    margin-top:20px;
    padding:10px 24px;
    background:#238636;
    color:#fff;
    border:none;
    border-radius:6px;
    cursor:pointer;
    font-family:inherit;
    font-size:14px;
    transition:opacity .2s;
}
.reload:hover{opacity:.85}
</style>
</head>
<body>
<div class="lock">🔒</div>
<h1>Authentication Required</h1>
<p>需要提供有效的 WebUI Token 才能访问此面板</p>
<p style="font-size:12px;color:#484f58">浏览器将自动弹出认证窗口，或点击下方按钮重试</p>
<button class="reload" onclick="location.reload()">重新加载</button>
</body>
</html>"""
# =====================================================================


# ==================== 主 Dashboard HTML ====================
_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>VRChat Launcher Panel</title>
<link rel="stylesheet" href="https://fontsapi.zeoseven.com/521/main/result.css">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns@3.0.0/dist/chartjs-adapter-date-fns.bundle.min.js"></script>
<style>
:root{
    --bg:#0d1117;
    --bg2:#161b22;
    --border:#30363d;
    --text:#c9d1d9;
    --text2:#8b949e;
    --green:#3fb950;
    --red:#f85149;
    --blue:#58a6ff;
    --yellow:#d29922;
    --purple:#a371f7;
    --glass-bg:rgba(22,27,34,0.65);
    --glass-border:rgba(255,255,255,0.08);
}
*{box-sizing:border-box;margin:0;padding:0}
body{
    background:var(--bg);
    color:var(--text);
    font-family:'JetBrains Maple Mono',monospace;
    font-weight:normal;
    min-height:100vh;
    padding:20px;
    overflow-x:hidden;
}
.glass{
    background:var(--glass-bg);
    backdrop-filter:blur(16px) saturate(180%);
    -webkit-backdrop-filter:blur(16px) saturate(180%);
    border:1px solid var(--glass-border);
    border-radius:12px;
    box-shadow:0 8px 32px rgba(0,0,0,0.35);
    transition:transform .3s ease,box-shadow .3s ease,opacity .3s ease;
}
.glass:hover{transform:translateY(-3px);box-shadow:0 12px 40px rgba(0,0,0,0.5)}

/* 顶部标题 */
.header{display:flex;justify-content:space-between;align-items:center;margin-bottom:24px;animation:fadeInDown .6s ease}
.header h1{font-size:24px;font-weight:normal}
.header h1 span{color:var(--blue)}
.header .status{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text2)}
.header .status .dot{width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 8px var(--green);animation:pulse 2s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.5}}

/* 系统监控区 */
.sys-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-bottom:24px;animation:fadeInUp .6s ease .1s both}
.sys-card{padding:16px}
.sys-card h3{font-size:13px;color:var(--text2);margin-bottom:12px;text-transform:uppercase;letter-spacing:1px}
.chart-container{height:160px;position:relative}
.big-number{font-size:42px;font-weight:normal;color:var(--text);line-height:1}
.big-number .unit{font-size:14px;color:var(--text2);margin-left:4px}
.sub-info{display:flex;gap:16px;margin-top:8px;font-size:12px;color:var(--text2)}

/* 状态分布 */
.dist-grid{display:grid;grid-template-columns:repeat(6,1fr);gap:12px;margin-bottom:24px;animation:fadeInUp .6s ease .2s both}
.dist-item{text-align:center;padding:14px 8px}
.dist-item .count{font-size:28px;font-weight:normal;margin-bottom:4px}
.dist-item .label{font-size:11px;color:var(--text2);text-transform:uppercase;letter-spacing:1px}
.dist-item.active .count{color:var(--green);text-shadow:0 0 12px rgba(63,185,80,.3)}
.dist-item.connecting .count{color:var(--blue);text-shadow:0 0 12px rgba(88,166,255,.3)}
.dist-item.needs-attention .count{color:var(--yellow);text-shadow:0 0 12px rgba(210,153,34,.3)}
.dist-item.terminated .count{color:var(--red);text-shadow:0 0 12px rgba(248,81,73,.3)}
.dist-item.archived .count{color:var(--text2)}

/* 实例卡片 */
.instances-header{display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;animation:fadeInUp .6s ease .3s both}
.instances-header h2{font-size:16px;font-weight:normal}
.instances-header .filters{display:flex;gap:8px}
.filter-btn{padding:4px 12px;border:1px solid var(--border);background:transparent;color:var(--text2);border-radius:6px;cursor:pointer;font-family:inherit;font-size:12px;transition:all .2s}
.filter-btn:hover,.filter-btn.active{background:var(--blue);color:#fff;border-color:var(--blue)}

.instances-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:16px;animation:fadeInUp .6s ease .4s both}
.instance-card{padding:16px;position:relative;overflow:hidden}
.instance-card::before{content:'';position:absolute;left:0;top:0;bottom:0;width:4px;border-radius:12px 0 0 12px}
.instance-card.status-active::before{background:var(--green);box-shadow:0 0 12px var(--green)}
.instance-card.status-launching::before{background:var(--yellow);box-shadow:0 0 12px var(--yellow)}
.instance-card.status-queued::before{background:var(--blue);box-shadow:0 0 12px var(--blue)}
.instance-card.status-terminated::before{background:var(--red);box-shadow:0 0 12px var(--red)}
.instance-card.status-archived::before{background:var(--text2)}

.instance-header{display:flex;justify-content:space-between;align-items:start;margin-bottom:12px}
.instance-header .pid{font-size:20px;font-weight:normal}
.instance-header .pid .badge{font-size:11px;padding:2px 8px;border-radius:4px;margin-left:8px;background:var(--border);color:var(--text2)}
.instance-header .actions{display:flex;gap:6px}
.instance-header .actions button{padding:4px 10px;border:none;border-radius:4px;cursor:pointer;font-family:inherit;font-size:11px;transition:opacity .2s}
.btn-kill{background:var(--red);color:#fff}
.btn-restart{background:var(--yellow);color:#000}
.btn-osc{background:var(--blue);color:#fff}
.btn-confirm-active{background:var(--green);color:#fff}
.instance-header .actions button:hover{opacity:.8}

.instance-body{font-size:13px;color:var(--text2);line-height:1.8}
.instance-body .row{display:flex;justify-content:space-between}
.instance-body .row .key{color:var(--text2);min-width:80px}
.instance-body .row .val{color:var(--text);word-break:break-all}
.instance-body .metrics{display:flex;gap:16px;margin-top:10px;padding-top:10px;border-top:1px solid var(--border)}
.instance-body .metrics .metric{text-align:center;flex:1}
.instance-body .metrics .metric .num{font-size:18px;color:var(--text)}
.instance-body .metrics .metric .label{font-size:10px;color:var(--text2);text-transform:uppercase}

/* 特殊状态样式 */
.status-connecting::before{background:var(--blue);box-shadow:0 0 12px var(--blue)}
.status-needs-attention::before{background:var(--yellow);box-shadow:0 0 12px var(--yellow);animation:blink 1s infinite}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.5}}

.attention-banner,.connecting-banner{margin-top:12px;padding:12px;border-radius:6px;font-size:13px}
.attention-banner{background:rgba(210,153,34,0.1);border:1px solid var(--yellow)}
.connecting-banner{background:rgba(88,166,255,0.1);border:1px solid var(--blue)}

.action-buttons{display:flex;gap:8px;margin-top:8px}
.btn-confirm-active,.btn-force-kill{flex:1;padding:6px 12px;border:none;border-radius:4px;cursor:pointer;font-family:inherit;font-size:12px}
.btn-force-kill{background:var(--red);color:#fff}
.btn-confirm-active:hover,.btn-force-kill:hover{opacity:.85}

/* 模态框 */
.modal-overlay{
    position:fixed;inset:0;z-index:1000;
    background:rgba(0,0,0,0.6);
    backdrop-filter:blur(8px);
    -webkit-backdrop-filter:blur(8px);
    display:none;align-items:center;justify-content:center;
    opacity:0;transition:opacity .3s ease;
}
.modal-overlay.show{display:flex;opacity:1}
.modal-content{
    width:90%;max-width:900px;max-height:85vh;
    background:var(--bg2);
    border:1px solid var(--border);
    border-radius:16px;
    overflow:hidden;
    display:flex;flex-direction:column;
    transform:scale(.95);transition:transform .3s ease;
}
.modal-overlay.show .modal-content{transform:scale(1)}
.modal-header{padding:16px 20px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center}
.modal-header h3{font-size:16px;font-weight:normal}
.modal-header .close-btn{background:none;border:none;color:var(--text2);font-size:20px;cursor:pointer;padding:0;width:32px;height:32px;display:flex;align-items:center;justify-content:center;border-radius:6px;transition:background .2s}
.modal-header .close-btn:hover{background:var(--border)}
.modal-body{padding:16px 20px;overflow-y:auto;flex:1}

.osc-monitor{display:grid;grid-template-columns:1fr 1fr;gap:16px;height:400px}
.osc-log-container{background:rgba(0,0,0,0.4);border:1px solid var(--border);border-radius:8px;padding:12px;display:flex;flex-direction:column}
.osc-log-container h4{font-size:12px;color:var(--text2);margin-bottom:8px;text-transform:uppercase;letter-spacing:1px}
.osc-log{flex:1;overflow-y:auto;font-size:12px;line-height:1.6;color:var(--text2);font-family:'JetBrains Maple Mono',monospace}
.osc-log .entry{padding:2px 0;border-bottom:1px solid rgba(255,255,255,0.03)}
.osc-log .entry .time{color:#484f58;margin-right:8px;font-size:11px}
.osc-log .entry .addr{color:var(--blue)}
.osc-log .entry .val{color:var(--green)}

.osc-test{padding:16px;background:rgba(0,0,0,0.2);border-radius:8px;margin-top:16px}
.osc-test h4{font-size:12px;color:var(--text2);margin-bottom:12px}
.osc-test .form-row{display:flex;gap:8px;margin-bottom:8px}
.osc-test input,.osc-test select{
    background:rgba(0,0,0,0.3);border:1px solid var(--border);color:var(--text);
    padding:6px 10px;border-radius:6px;font-family:inherit;font-size:13px;flex:1;
}
.osc-test button{padding:6px 16px;background:var(--blue);color:#fff;border:none;border-radius:6px;cursor:pointer;font-family:inherit;font-size:13px}

/* 配置面板 */
.config-panel{padding:20px;max-width:600px;margin:0 auto}
.config-panel h2{font-size:18px;margin-bottom:20px}
.config-row{display:flex;justify-content:space-between;align-items:center;padding:12px 0;border-bottom:1px solid var(--border)}
.config-row .key{font-size:14px}
.config-row .val{display:flex;align-items:center;gap:8px}
.config-row input,.config-row select{
    background:rgba(0,0,0,0.3);border:1px solid var(--border);color:var(--text);
    padding:6px 10px;border-radius:6px;font-family:inherit;font-size:13px;
}
.config-row input[type="checkbox"]{width:18px;height:18px;accent-color:var(--blue)}
.save-btn{margin-top:20px;width:100%;padding:12px;background:var(--green);color:#000;border:none;border-radius:8px;cursor:pointer;font-family:inherit;font-size:14px;font-weight:bold}
.save-btn:hover{opacity:.9}

/* 动画 */
@keyframes fadeInDown{from{opacity:0;transform:translateY(-20px)}to{opacity:1;transform:translateY(0)}}
@keyframes fadeInUp{from{opacity:0;transform:translateY(20px)}to{opacity:1;transform:translateY(0)}}

/* 滚动条 */
::-webkit-scrollbar{width:6px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:var(--border);border-radius:3px}
::-webkit-scrollbar-thumb:hover{background:var(--text2)}
</style>
</head>
<body>
<div class="header">
    <h1>VRChat Launcher <span>Panel</span></h1>
    <div class="status">
        <div class="dot"></div>
        <span id="conn-status">Connected</span>
        <span style="color:var(--text2)">|</span>
        <span id="uptime">00:00:00</span>
    </div>
</div>

<!-- 系统监控 -->
<div class="sys-grid">
    <div class="sys-card glass">
        <h3>CPU Usage (%)</h3>
        <div class="chart-container"><canvas id="cpuChart"></canvas></div>
    </div>
    <div class="sys-card glass">
        <h3>Memory Usage (%)</h3>
        <div class="chart-container"><canvas id="memChart"></canvas></div>
    </div>
    <div class="sys-card glass">
        <h3>Network I/O (KB/s)</h3>
        <div class="chart-container"><canvas id="netChart"></canvas></div>
    </div>
    <div class="sys-card glass">
        <h3>Disk I/O (KB/s)</h3>
        <div class="chart-container"><canvas id="diskChart"></canvas></div>
    </div>
    <div class="sys-card glass">
        <h3>Launch Disk Usage</h3>
        <div style="display:flex;align-items:center;justify-content:space-between;height:100%">
            <div class="big-number"><span id="disk-usage">0</span><span class="unit">%</span></div>
            <div class="sub-info">
                <div>Read: <span id="disk-read" style="color:var(--blue)">0</span> KB/s</div>
                <div>Write: <span id="disk-write" style="color:var(--green)">0</span> KB/s</div>
            </div>
        </div>
    </div>
    <div class="sys-card glass">
        <h3>Instance Summary</h3>
        <div style="display:flex;align-items:center;justify-content:space-between;height:100%">
            <div>
                <div class="big-number"><span id="active-count">0</span><span class="unit">/ <span id="max-count">10</span></span></div>
                <div class="sub-info">Active / Max</div>
            </div>
            <div style="text-align:right">
                <div style="font-size:28px;color:var(--yellow)" id="queue-count">0</div>
                <div class="sub-info">Queue</div>
            </div>
        </div>
    </div>
</div>

<!-- 状态分布 -->
<div class="dist-grid">
    <div class="dist-item glass active">
        <div class="count" id="dist-active">0</div>
        <div class="label">Active</div>
    </div>
    <div class="dist-item glass connecting">
        <div class="count" id="dist-connecting">0</div>
        <div class="label">Connecting</div>
    </div>
    <div class="dist-item glass needs-attention">
        <div class="count" id="dist-needs-attention">0</div>
        <div class="label">Attention</div>
    </div>
    <div class="dist-item glass queued">
        <div class="count" id="dist-queued">0</div>
        <div class="label">Queued</div>
    </div>
    <div class="dist-item glass terminated">
        <div class="count" id="dist-terminated">0</div>
        <div class="label">Terminated</div>
    </div>
    <div class="dist-item glass archived">
        <div class="count" id="dist-archived">0</div>
        <div class="label">Archived</div>
    </div>
</div>

<!-- 实例列表 -->
<div class="instances-header">
    <h2>Instances</h2>
    <div class="filters">
        <button class="filter-btn active" data-filter="all">All</button>
        <button class="filter-btn" data-filter="active">Active</button>
        <button class="filter-btn" data-filter="connecting">Connecting</button>
        <button class="filter-btn" data-filter="needs_attention">Attention</button>
        <button class="filter-btn" data-filter="terminated">Terminated</button>
    </div>
</div>
<div class="instances-grid" id="instances-grid"></div>

<!-- OSC 模态框 -->
<div class="modal-overlay" id="osc-modal">
    <div class="modal-content glass">
        <div class="modal-header">
            <h3>🔌 OSC Monitor — PID <span id="modal-pid">-</span></h3>
            <button class="close-btn" onclick="closeModal()">&times;</button>
        </div>
        <div class="modal-body">
            <div id="modal-metrics" style="display:flex;gap:20px;margin-bottom:16px;font-size:13px"></div>
            <div class="osc-monitor">
                <div class="osc-log-container">
                    <h4>📥 Receive (VRC → Script)</h4>
                    <div class="osc-log" id="rx-log"></div>
                </div>
                <div class="osc-log-container">
                    <h4>📤 Send (Script → VRC)</h4>
                    <div class="osc-log" id="tx-log"></div>
                </div>
            </div>
            <div class="osc-test">
                <h4>🧪 OSC Test Console</h4>
                <div class="form-row">
                    <input type="text" id="test-addr" placeholder="Address (e.g. /input/Jump)" value="/input/Jump">
                    <input type="text" id="test-val" placeholder="Value" value="1">
                    <select id="test-type">
                        <option value="int">int</option>
                        <option value="float">float</option>
                        <option value="bool">bool</option>
                        <option value="string">string</option>
                    </select>
                    <button onclick="sendTestOSC()">Send</button>
                </div>
            </div>
        </div>
    </div>
</div>

<script>
const ws = new WebSocket(`ws://${location.host}/ws`);
let currentModalPid = null;
let instanceLogs = new Map(); // pid -> {rx:[], tx:[]}
let charts = {};
let startTime = Date.now();

function escapeHtml(value){
    return String(value ?? '').replace(/[&<>"']/g, ch => ({
        '&':'&amp;',
        '<':'&lt;',
        '>':'&gt;',
        '"':'&quot;',
        "'":'&#39;'
    }[ch]));
}

function safePid(value){
    const pid = Number.parseInt(value, 10);
    return Number.isSafeInteger(pid) && pid > 0 ? pid : null;
}

function safeStatus(value){
    const allowed = new Set(['active','connecting','needs_attention','terminated','archived','queued','launching']);
    return allowed.has(value) ? value : 'unknown';
}

function safeNumber(value, fallback=0){
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
}

// Chart.js 配置
const chartCommon = {
    responsive:true,maintainAspectRatio:false,
    animation:{duration:300},
    plugins:{legend:{display:false}},
    scales:{
        x:{display:false},
        y:{grid:{color:'rgba(255,255,255,0.05)'},ticks:{color:'#8b949e',font:{size:10}}}
    },
    elements:{point:{radius:0},line:{tension:0.4,borderWidth:1.5}}
};

function initCharts(){
    charts.cpu = new Chart(document.getElementById('cpuChart'),{
        type:'line',data:{labels:[],datasets:[{data:[],borderColor:'#3fb950',backgroundColor:'rgba(63,185,80,0.1)',fill:true}]},
        options:{...chartCommon,scales:{...chartCommon.scales,y:{...chartCommon.scales.y,suggestedMax:100}}}
    });
    charts.mem = new Chart(document.getElementById('memChart'),{
        type:'line',data:{labels:[],datasets:[{data:[],borderColor:'#58a6ff',backgroundColor:'rgba(88,166,255,0.1)',fill:true}]},
        options:{...chartCommon,scales:{...chartCommon.scales,y:{...chartCommon.scales.y,suggestedMax:100}}}
    });
    charts.net = new Chart(document.getElementById('netChart'),{
        type:'line',data:{labels:[],datasets:[
            {data:[],borderColor:'#a371f7',label:'Sent'},
            {data:[],borderColor:'#d29922',label:'Recv'}
        ]},
        options:{...chartCommon,plugins:{legend:{display:true,labels:{color:'#8b949e',font:{size:10}}}}}
    });
    charts.disk = new Chart(document.getElementById('diskChart'),{
        type:'line',data:{labels:[],datasets:[
            {data:[],borderColor:'#f85149',label:'Read'},
            {data:[],borderColor:'#3fb950',label:'Write'}
        ]},
        options:{...chartCommon,plugins:{legend:{display:true,labels:{color:'#8b949e',font:{size:10}}}}}
    });
}

function updateChart(chart, labels, datasets){
    chart.data.labels = labels;
    datasets.forEach((d,i)=>{if(chart.data.datasets[i])chart.data.datasets[i].data=d;});
    chart.update('none');
}

ws.onopen = ()=>{document.getElementById('conn-status').textContent='Connected';document.querySelector('.dot').style.background='var(--green)';};
ws.onclose = ()=>{document.getElementById('conn-status').textContent='Disconnected';document.querySelector('.dot').style.background='var(--red)';setTimeout(()=>location.reload(),3000);};
ws.onerror = ()=>{location.reload();};

ws.onmessage = e => {
    const msg = JSON.parse(e.data);
    if(msg.type==='init'){handleInit(msg);}
    else if(msg.type==='system_update'){handleSystem(msg.data);}
    else if(msg.type==='instances_update'){renderInstances(msg.data);}
    else if(msg.type==='osc_rx'){handleOscRx(msg.data);}
    else if(msg.type==='osc_tx'){handleOscTx(msg.data);}
    else if(msg.type==='kill_result'){handleKillResult(msg);}
    else if(msg.type==='attention_needed'){handleAttentionNeeded(msg);}
    else if(msg.type==='config_updated'){showToast('Config updated: '+Object.keys(msg.data).join(', '));}
};

function handleInit(data){
    renderInstances(data.instances);
    updateDist(data.instances, data.queued, data.launch_state);
    document.getElementById('max-count').textContent = data.config.max_vrc || '∞';
    document.getElementById('queue-count').textContent = data.queued?.length || 0;
    if(data.system) handleSystem(data.system);
}

function handleSystem(data){
    const labels = data.cpu.map((_,i)=>i);
    updateChart(charts.cpu, labels, [data.cpu.map(x=>x.v)]);
    updateChart(charts.mem, labels, [data.mem.map(x=>x.v)]);
    updateChart(charts.net, labels, [data.net.map(x=>x.sent), data.net.map(x=>x.recv)]);
    updateChart(charts.disk, labels, [data.disk_io.map(x=>x.read), data.disk_io.map(x=>x.write)]);
    document.getElementById('disk-usage').textContent = data.disk_usage;
    if(data.disk_io.length>0){
        const last = data.disk_io[data.disk_io.length-1];
        document.getElementById('disk-read').textContent = last.read;
        document.getElementById('disk-write').textContent = last.write;
    }
}

function updateDist(instances, queued, launchState){
    const counts = {active:0,connecting:0,'needs_attention':0,launching:0,queued:queued?.length||0,terminated:0,archived:0};
    instances.forEach(inst=>{
        const s = inst.status;
        if(s==='active') counts.active++;
        else if(s==='connecting') counts.connecting++;
        else if(s==='needs_attention') counts.needs_attention++;
        else if(s==='terminated') counts.terminated++;
        else if(s==='archived') counts.archived++;
    });
    if(launchState?.state==='launching') counts.launching++;
    Object.keys(counts).forEach(k=>{
        const el = document.getElementById('dist-'+k);
        if(el) el.textContent = counts[k];
    });
    document.getElementById('active-count').textContent = counts.active;
    document.getElementById('queue-count').textContent = counts.queued;
}

function renderInstances(instances){
    const grid = document.getElementById('instances-grid');
    const filter = document.querySelector('.filter-btn.active')?.dataset.filter || 'all';
    grid.innerHTML = '';

    instances.forEach((inst, idx)=>{
        const pid = safePid(inst.pid);
        if(pid === null) return;
        const status = safeStatus(inst.status);
        if(filter!=='all' && status!==filter) return;
        const card = document.createElement('div');
        card.className = `instance-card glass status-${status}`;
        card.style.animation = `fadeInUp .5s ease ${idx*0.05}s both`;
        const worldName = escapeHtml(inst.world_name || 'Unknown');
        const worldId = escapeHtml(inst.world_id || '-');
        const groupId = escapeHtml(inst.group_id || 'None');
        const sender = escapeHtml(inst.sender || 'Unknown');
        const method = escapeHtml(inst.detect_method || '-');
        const launchTime = inst.launch_time ? escapeHtml(new Date(inst.launch_time*1000).toLocaleString()) : '-';
        const oscText = inst.osc_config
            ? `脚本→VRChat:${safeNumber(inst.osc_config.vrc_in_port)}, VRChat→脚本:${safeNumber(inst.osc_config.vrc_out_port)}`
            : 'Disabled';

        // 特殊状态显示
        let specialHtml = '';
        if (status === 'needs_attention') {
            const reason = inst.attention_reason === 'world_reconnect_detected' 
                ? '检测到世界重连（Avatar未变化），请确认状态'
                : '需要人工干预';
            specialHtml = `
                <div class="attention-banner">
                    ⚠️ ${reason}
                    <div class="action-buttons">
                        <button class="btn-confirm-active" onclick="setStatus(${pid}, 'active')">✅ 确认为运行中</button>
                        <button class="btn-force-kill" onclick="forceKill(${pid})">🔴 强制停止</button>
                    </div>
                </div>
            `;
        } else if (status === 'connecting') {
            const elapsed = inst.connecting_started_at ? Math.max(0, Math.floor(Date.now()/1000 - safeNumber(inst.connecting_started_at))) : '?';
            specialHtml = `<div class="connecting-banner">⏳ 正在加载世界... (${elapsed}s)</div>`;
        }

        const metricsHtml = inst.metrics ? `
            <div class="metrics">
                <div class="metric"><div class="num">${safeNumber(inst.metrics.cpu)}%</div><div class="label">CPU</div></div>
                <div class="metric"><div class="num">${safeNumber(inst.metrics.mem).toFixed(0)}</div><div class="label">MB</div></div>
            </div>
        ` : '';

        card.innerHTML = `
            <div class="instance-header">
                <div class="pid">${pid} <span class="badge">${status}</span></div>
                <div class="actions">
                    ${status==='active' ? `<button class="btn-osc" onclick="openOscModal(${pid})">OSC</button>` : ''}
                    ${status==='active' ? `<button class="btn-kill" onclick="killInstance(${pid})">Kill</button>` : ''}
                    <button class="btn-restart" onclick="restartInstance(${pid})">Restart</button>
                </div>
            </div>
            <div class="instance-body">
                <div class="row"><span class="key">World</span><span class="val">${worldName}</span></div>
                <div class="row"><span class="key">World ID</span><span class="val" style="font-size:11px">${worldId}</span></div>
                <div class="row"><span class="key">Group</span><span class="val">${groupId}</span></div>
                <div class="row"><span class="key">Sender</span><span class="val">${sender}</span></div>
                <div class="row"><span class="key">Launch</span><span class="val">${launchTime}</span></div>
                <div class="row"><span class="key">Method</span><span class="val">${method}</span></div>
                <div class="row"><span class="key">OSC</span><span class="val">${escapeHtml(oscText)}</span></div>
                ${metricsHtml}
                ${specialHtml}
            </div>
        `;
        grid.appendChild(card);
    });

    if(grid.children.length===0){
        grid.innerHTML = '<div style="grid-column:1/-1;text-align:center;color:var(--text2);padding:60px;font-size:14px">No instances found</div>';
    }
}

function handleOscRx(data){
    if(!instanceLogs.has(data.pid)) instanceLogs.set(data.pid, {rx:[], tx:[]});
    instanceLogs.get(data.pid).rx.push(data);
    if(currentModalPid===data.pid) appendLog('rx-log', data);
}
function handleOscTx(data){
    if(!instanceLogs.has(data.pid)) instanceLogs.set(data.pid, {rx:[], tx:[]});
    instanceLogs.get(data.pid).tx.push(data);
    if(currentModalPid===data.pid) appendLog('tx-log', data);
}
function appendLog(containerId, data){
    const container = document.getElementById(containerId);
    const entry = document.createElement('div');
    entry.className = 'entry';
    const t = safeNumber(data.t);
    const addr = escapeHtml(data.addr || '');
    const vals = escapeHtml(JSON.stringify(data.vals ?? []));
    entry.innerHTML = `<span class="time">${new Date(t*1000).toLocaleTimeString()}</span><span class="addr">${addr}</span> = <span class="val">${vals}</span>`;
    container.appendChild(entry);
    container.scrollTop = container.scrollHeight;
}

function openOscModal(pid){
    currentModalPid = pid;
    document.getElementById('modal-pid').textContent = pid;
    document.getElementById('rx-log').innerHTML = '';
    document.getElementById('tx-log').innerHTML = '';

    // 加载已有日志
    const logs = instanceLogs.get(pid);
    if(logs){
        logs.rx.forEach(d=>appendLog('rx-log', d));
        logs.tx.forEach(d=>appendLog('tx-log', d));
    }

    // 加载实例指标
    fetch(`/api/instance/${pid}`).then(r=>r.json()).then(data=>{
        const m = data.metrics || {};
        document.getElementById('modal-metrics').innerHTML = `
            <div style="color:var(--green)">CPU: ${safeNumber(m.cpu)}%</div>
            <div style="color:var(--blue)">MEM: ${safeNumber(m.mem).toFixed(0)} MB</div>
            <div style="color:var(--yellow)">Status: ${escapeHtml(safeStatus(data.status))}</div>
            <div style="color:var(--text2)">World: ${escapeHtml(data.world_name||'Unknown')}</div>
        `;
    });

    ws.send(JSON.stringify({action:'subscribe',pid:pid}));
    document.getElementById('osc-modal').classList.add('show');
}

function closeModal(){
    if(currentModalPid){
        ws.send(JSON.stringify({action:'unsubscribe',pid:currentModalPid}));
    }
    currentModalPid = null;
    document.getElementById('osc-modal').classList.remove('show');
}

function killInstance(pid){
    if(!confirm(`确定强制终止 PID ${pid}?`)) return;
    ws.send(JSON.stringify({action:'kill',pid:pid}));
}

function forceKill(pid) {
    if (!confirm(`确定强制终止 PID ${pid}?`)) return;
    fetch(`/api/instance/${pid}/kill`, {method: 'POST'})
        .then(r => r.json())
        .then(d => showToast(d.ok ? '已终止' : d.error));
}

function setStatus(pid, status) {
    fetch(`/api/instance/${pid}/set_status`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({status: status})
    }).then(r => r.json()).then(d => showToast(d.ok ? '状态已更新' : d.error));
}
function restartInstance(pid){
    if(!confirm(`确定重启 PID ${pid}? (将重新入队)`)) return;
    fetch(`/api/instance/${pid}/restart`,{method:'POST'}).then(r=>r.json()).then(d=>{
        showToast(d.ok ? 'Restart queued' : d.error);
    });
}
function handleKillResult(msg){
    showToast(msg.ok ? `PID ${msg.pid} killed` : `Kill failed: ${msg.error}`);
}

function handleAttentionNeeded(msg) {
    showToast(`⚠️ PID ${msg.pid}: ${msg.message}`);
    // 刷新实例列表以显示特殊状态
    fetch('/api/instances').then(r=>r.json()).then(d=>renderInstances(d.instances));
}
function sendTestOSC(){
    if(!currentModalPid) return;
    const addr = document.getElementById('test-addr').value;
    const val = document.getElementById('test-val').value;
    const type = document.getElementById('test-type').value;
    let parsed;
    if(type==='int') parsed = parseInt(val);
    else if(type==='float') parsed = parseFloat(val);
    else if(type==='bool') parsed = val==='true' || val==='1';
    else parsed = val;
    fetch('/api/osc/send',{
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({pid:currentModalPid,address:addr,values:[parsed]})
    }).then(r=>r.json()).then(d=>showToast(d.ok?'Sent':'Failed'));
}

function showToast(text){
    const toast = document.createElement('div');
    toast.style.cssText = 'position:fixed;bottom:20px;right:20px;background:var(--bg2);border:1px solid var(--border);padding:12px 20px;border-radius:8px;color:var(--text);font-size:13px;z-index:2000;animation:fadeInUp .3s ease';
    toast.textContent = text;
    document.body.appendChild(toast);
    setTimeout(()=>{toast.style.opacity='0';toast.style.transition='opacity .3s';setTimeout(()=>toast.remove(),300);},3000);
}

// 过滤器
document.querySelectorAll('.filter-btn').forEach(btn=>{
    btn.addEventListener('click',()=>{
        document.querySelectorAll('.filter-btn').forEach(b=>b.classList.remove('active'));
        btn.classList.add('active');
        fetch('/api/instances').then(r=>r.json()).then(d=>renderInstances(d.instances));
    });
});

// 运行时间
setInterval(()=>{
    const s = Math.floor((Date.now()-startTime)/1000);
    const h = String(Math.floor(s/3600)).padStart(2,'0');
    const m = String(Math.floor((s%3600)/60)).padStart(2,'0');
    const sec = String(s%60).padStart(2,'0');
    document.getElementById('uptime').textContent = `${h}:${m}:${sec}`;
},1000);

// 实例列表轮询（3秒）：刷新卡片 + 状态分布 + 队列数
setInterval(()=>{
    fetch('/api/instances').then(r=>r.json()).then(d=>{
        renderInstances(d.instances);
        updateDist(d.instances, d.queued, d.launch_state);
        document.getElementById('queue-count').textContent = d.queued?.length || 0;
    }).catch(()=>{});
},3000);

// 初始化
initCharts();
</script>
</body>
</html>"""
# =====================================================================

# ==================== VRChatSession ====================
class VRChatSession:
    def __init__(self, config: Config, store: StateStore, launcher: Launcher):
        self._shutdown_done = None
        self._cfg = config
        self._store = store
        self._launcher = launcher
        self._launcher._session = self  # 建立反向引用
        self._bridge = OSCLoBridge()
        self._osc = OSCManager(store, self._bridge)
        self._osc._session = self  # OSCManager需要引用session
        self._monitor = SystemMonitor()
        self._ws_uri = f"wss://pipeline.vrchat.cloud/?authToken={config.cookie}"
        self._headers = {"User-Agent": config.user_agent}
        self._bg_tasks: set[asyncio.Task] = set()
        self._webui: Optional[WebUIManager] = None
        self._start_time = time.time()
        self._stop_event = asyncio.Event()  # 停止标志
        self._ws: Optional[websockets.WebSocketClientProtocol] = None  # WebSocket连接引用

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        task.add_done_callback(_log_task_exception)
        return task

    async def run(self) -> None:
        if "xxxxxxxx" in self._cfg.cookie or not self._cfg.cookie.startswith("authcookie_"):
            print("错误：请设置有效的 authcookie_xxx")
            return
        if not await self._store.connect():
            return
        await self._store.archive_all_old()
        await self._store.save_runtime_config()
        await self._store.enter_idle()
        await self._schedule_queue()
        self._monitor.start()
        self._spawn(self._heartbeat())
        if self._cfg.webui_enable and AIOHTTP_AVAILABLE:
            self._webui = WebUIManager(self._cfg, self._store, self._osc, self._launcher, self._bridge, self._monitor)
            await self._webui.start()
        self._print_startup_info()
        logger.info("[*] 等待邀请... (Ctrl+C 停止)\n")
        try:
            while not self._stop_event.is_set():
                try:
                    async with websockets.connect(
                        self._ws_uri,
                        additional_headers=self._headers,
                        proxy=self._cfg.proxy or None,
                    ) as ws:
                        self._ws = ws
                        try:
                            async for message in ws:
                                if self._stop_event.is_set():
                                    break
                                await self._handle_message(message)
                        finally:
                            self._ws = None
                except websockets.exceptions.InvalidStatus as e:
                    logger.error(f"\n[!] HTTP {e.status_code}")
                    if e.status_code == 401:
                        logger.critical("Cookie 无效")
                        self._stop_event.set()  # 统一使用stop_event
                        break
                    await asyncio.sleep(10)
                except websockets.exceptions.ConnectionClosedError as e:
                    logger.warning(f"\n[!] 连接断开: {e}，5秒后重连...")
                    await asyncio.sleep(5)
                except websockets.exceptions.InvalidMessage as e:
                    logger.error(f"\n[!] WebSocket 消息格式错误: {e}")
                    await asyncio.sleep(5)
                except Exception as e:
                    logger.error(f"\n[!] 异常: {type(e).__name__}: {e}")
                    await asyncio.sleep(5)
        finally:
            await self.shutdown()

    def _print_startup_info(self) -> None:
        print(f"[*] Cookie: {self._cfg.cookie[:20]}...")
        print(f"[*] 代理: {self._cfg.proxy or '无'}")
        print(f"[*] Launch.exe: {self._cfg.launch_exe}")
        print(f"[*] 白名单: {self._cfg.allow_groups or '（允许所有）'}")
        print(f"[*] 去重模式: {self._cfg.dedup_mode}")
        print(f"[*] 最大实例: {self._cfg.max_vrc if self._cfg.max_vrc > 0 else '无限制'}")
        print(f"[*] 队列: {self._cfg.queue_delay}s 延迟, {self._cfg.queue_max} 上限")
        print(f"[*] 超时: {self._cfg.launch_timeout}s")
        print(f"[*] FPS: {self._cfg.fps_limit}")
        print(f"[*] 调试: {'已启用' if self._cfg.debug_mode else '未启用'}")
        print(f"[*] OSC: {'已启用' if self._cfg.osc_enable else '已禁用'}")
        print(f"[*] WMI: {'可用' if WMI_AVAILABLE else '未安装'}")
        if self._webui:
            print(f"[*] WebUI: http://{self._cfg.webui_host}:{self._cfg.webui_port}")

    async def _handle_message(self, message: str) -> None:
        try:
            data = json.loads(message)
            if "err" in data:
                logger.error(f"[SERVER ERROR] {data['err']}")
                if "authToken" in str(data.get("err", "")):
                    logger.critical(">>> Cookie 已失效 <<<")
                    self._stop_event.set()
                    return
                return
            if data.get("type") != "notification":
                return
            if not isinstance(data.get("content"), str):
                return
            inner = json.loads(data["content"])
            if inner.get("type") != "invite":
                return
            sender = inner.get("senderUsername", "Unknown")
            world_id = inner.get("details", {}).get("worldId", "")
            world_name = inner.get("details", {}).get("worldName", "Unknown")
            group_id = extract_group_id(world_id)
            logger.info(f"\n[INVITE] 来自 {sender} | 世界: {world_name}")
            logger.info(f"         worldId: {world_id}")
            logger.info(f"         groupId: {group_id or '（无）'}")
            if self._cfg.allow_groups:
                if not group_id:
                    logger.info("[FILTER] 跳过：无群组信息")
                    return
                if group_id not in self._cfg.allow_groups:
                    logger.warning(f"[FILTER] 跳过：群组 {group_id} 不在白名单")
                    return
                logger.info(f"[FILTER] 匹配白名单: {group_id}")
            else:
                logger.info("[FILTER] 白名单为空，允许所有")
            if await self._store.should_skip_duplicate(world_id):
                return
            if not await self._store.check_limit():
                logger.warning("[DROP] 实例已达上限，邀请丢弃")
                return
            async with self._store.launch_lock(world_id) as acquired:
                if not acquired:
                    qlen = await self._store.queue_push({
                        "sender": sender,
                        "world_id": world_id,
                        "world_name": world_name,
                        "group_id": group_id,
                        "source": "invite",
                        "queued_at": time.time(),
                    })
                    logger.info(f"[QUEUE] 启动中，邀请已入队 ({qlen}/{self._cfg.queue_max})")
                    await self._schedule_queue()
                    return
                success = await self._launcher.launch_and_detect(
                    world_id, group_id, world_name, sender
                )
                if self._cfg.osc_enable:
                    self._spawn(self._osc.refresh())  # 立即建立OSC，CONNECTING也能收到/avatar/change
                if success and self._cfg.exit_after_launch:
                    logger.info("[EXIT] EXIT_AFTER_LAUNCH=True，停止监听")
                    self._stop_event.set()  # 使用stop_event而非SystemExit
                    return
        except json.JSONDecodeError as e:
            logger.debug(f"[JSON ERROR] {e}")
        except KeyError as e:
            logger.warning(f"[PROCESS ERROR] 缺少关键字段: {e}")
        except websockets.exceptions.ConnectionClosedError:
            raise
        except Exception as e:
            logger.error(f"[PROCESS ERROR] {type(e).__name__}: {e}")

    async def _schedule_queue(self) -> None:
        # 仅在无启动进行时才刷新基线
        state_raw = await self._store.r.get(RKEY_LAUNCH_STATE)
        state = json.loads(state_raw) if state_raw else {"state": "idle"}
        if state.get("state") == "idle":
            await self._store.enter_idle()
        
        if await self._store.queue_len() == 0:
            return
        if 0 < self._cfg.max_vrc <= await self._store.count_active():
            logger.info("[QUEUE] 已达上限，队列保留")
            return
        logger.info(f"[QUEUE] 检测到队列，{self._cfg.queue_delay}s 后处理")
        self._spawn(self._process_queue(self._cfg.queue_delay))

    async def _process_queue(self, delay: float) -> None:
        if delay > 0:
            await asyncio.sleep(delay)
        state_raw = await self._store.r.get(RKEY_LAUNCH_STATE)
        state = json.loads(state_raw) if state_raw else {"state": "idle"}
        if state.get("state") != "idle":
            logger.info("[QUEUE] 状态非 IDLE，保留")
            return
        if not await self._store.check_limit():
            return
        data = await self._store.queue_pop()
        if not data:
            return
        logger.info(f"[QUEUE] 检查: {data.get('sender')} -> {data.get('world_name')}")
        world_id = data["world_id"]
        group_id = data.get("group_id")
        world_name = data.get("world_name", "Unknown")
        sender = data.get("sender", "Unknown")
        if self._cfg.allow_groups:
            if not group_id or group_id not in self._cfg.allow_groups:
                logger.warning("[QUEUE] 白名单未通过，丢弃")
                await self._continue_queue()
                return
        if await self._store.should_skip_duplicate(world_id):
            logger.info("[QUEUE] 去重未通过，丢弃")
            await self._continue_queue()
            return
        if not await self._store.check_limit():
            await self._store.queue_repush(data)
            logger.warning("[QUEUE] 上限被抢占，重新入队")
            await self._continue_queue()
            return
        async with self._store.launch_lock(world_id) as acquired:
            if not acquired:
                await self._store.queue_repush(data)
                logger.warning("[QUEUE] 锁被抢占，重新入队")
                await self._continue_queue()
                return
            logger.info("[QUEUE] 规则通过，启动实例")
            await self._launcher.launch_and_detect(
                world_id, group_id, world_name, sender,
                source=data.get("source", "invite"),
            )
            if self._cfg.osc_enable:
                self._spawn(self._osc.refresh())
            # 在锁外调用_schedule_queue，避免状态混乱
        # launch_lock 会在 __aexit__ 时自动设为 idle
        await self._schedule_queue()

    async def _continue_queue(self) -> None:
        self._spawn(self._process_queue(0))

    async def _monitor_connecting_timeout(self, pid: int) -> None:
        """监控CONNECTING状态超时（180秒，含网络波动余量）"""
        timeout = 180
        
        while True:
            await asyncio.sleep(5)
            
            raw = await self._store.r.hget(RKEY_ACTIVE_INSTANCES, str(pid))
            if not raw:
                break
            
            data = json.loads(raw)
            if data.get("status") != STATUS_CONNECTING:
                break
            
            elapsed = time.time() - data.get("connecting_started_at", time.time())
            if elapsed > timeout:
                logger.error(f"[TIMEOUT] PID={pid} 启动超时 ({elapsed:.1f}s)，可能模型加载失败")
                
                # 强制终止进程，防止僵尸进程
                proc, error = validate_vrchat_process(pid, data.get("process_create_time"))
                if proc:
                    proc.kill()
                    logger.info(f"[TIMEOUT KILL] PID={pid} 已强制终止")
                else:
                    logger.warning(f"[TIMEOUT KILL] PID={pid} 跳过终止: {error}")
                
                await self._store.mark_terminated(str(pid), "connecting_timeout")
                
                # 通知WebUI
                await self._notify_attention_needed(pid, 
                    f"启动超时({elapsed:.1f}s)，请检查VRChat是否正常")
                break

    async def _notify_attention_needed(self, pid: int, message: str) -> None:
        """通过WebSocket通知WebUI需要人工干预"""
        notification = {
            "type": "attention_needed",
            "pid": pid,
            "message": message,
            "timestamp": time.time()
        }
        
        if self._webui:
            for client in self._webui._ws_clients:
                try:
                    await client.send_str(json.dumps(notification))
                except:
                    pass

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(self._cfg.heartbeat_interval)
            try:
                instances = await self._store.r.hgetall(RKEY_ACTIVE_INSTANCES)
                if not instances:
                    continue
                dead = []
                for pid_str, raw in instances.items():
                    try:
                        pid = int(pid_str)
                        data = json.loads(raw)
                        if data.get("status") in (STATUS_TERMINATED, STATUS_ARCHIVED):
                            continue
                        # CONNECTING状态仅检查进程存在性，不检查OSC端口
                        osc = data.get("osc_config") if data.get("status") == STATUS_ACTIVE else None
                        if not await self._store.check_instance_alive(pid, osc):
                            dead.append((pid_str, osc))
                    except (ValueError, json.JSONDecodeError) as e:
                        logger.warning(f"[HEARTBEAT] 解析失败 PID={pid_str}: {e}")
                    except Exception as e:
                        logger.error(f"[HEARTBEAT ERROR] PID={pid_str}: {type(e).__name__}: {e}")
                for pid_str, osc in dead:
                    if osc and osc.get("vrc_out_port"):
                        logger.info(f"[HEARTBEAT] PID {pid_str} 已死亡（OSC 端口 {osc['vrc_out_port']} 未监听）")
                    else:
                        logger.info(f"[HEARTBEAT] PID {pid_str} 进程已死亡")
                    await self._store.mark_terminated(pid_str, "heartbeat_detect")
                if dead and self._cfg.osc_enable:
                    await self._osc.refresh()
                if dead and await self._store.queue_len() > 0:
                    current = await self._store.count_active()
                    if self._cfg.max_vrc <= 0 or current < self._cfg.max_vrc:
                        logger.info("[HEARTBEAT] 实例释放，触发队列")
                        self._spawn(self._process_queue(0))
            except redis.ConnectionError as e:
                logger.error(f"[HEARTBEAT ERROR] Redis: {e}")
            except Exception as e:
                logger.error(f"[HEARTBEAT ERROR] {type(e).__name__}: {e}")

    async def shutdown(self):
        if getattr(self, '_shutdown_done', False):
            return
        self._shutdown_done = True
        logger.info("[*] 正在关闭...")
        self._stop_event.set()
        
        # 主动关闭WebSocket连接以解除阻塞
        if self._ws:
            try:
                await self._ws.close()
                self._ws = None
            except Exception:
                pass
        
        self._monitor.stop()
        # 先取消所有后台任务
        tasks = [t for t in self._bg_tasks if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # 再关闭 WebUI 和 OSC
        if self._webui:
            await self._webui.stop()
        await self._osc.close()
        logger.info("[*] 关闭完成")
# =====================================================================


# ==================== 入口 ====================
def main():
    cfg = Config.from_args()
    setup_logging(cfg.log_level)
    store = StateStore(cfg)
    launcher = Launcher(cfg, store)
    session = VRChatSession(cfg, store, launcher)

    # 跨平台信号处理
    _shutdown_requested = False

    def _signal_handler(signum, _frame):
        nonlocal _shutdown_requested
        if _shutdown_requested:
            return
        _shutdown_requested = True
        logger.info(f"[*] 收到信号 {signum}，正在优雅关闭...")
        # 设置停止标志
        try:
            asyncio.get_running_loop()
            session._stop_event.set()
        except RuntimeError:
            pass  # 无运行中的事件循环

    # 注册信号（Windows 只支持 SIGINT）
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _signal_handler)
        except (ValueError, OSError):
            pass  # Windows 不支持 SIGTERM

    try:
        asyncio.run(session.run())
    except KeyboardInterrupt:
        logger.info("\n[*] 已停止")
    except Exception as e:
        logger.critical(f"[FATAL] 程序崩溃: {type(e).__name__}: {e}")
        sys.exit(1)


if __name__ == "__main__":
    import signal
    main()
