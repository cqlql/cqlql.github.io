"""聊天页后端：一个 SSE 接口 + 一张单页，只用标准库（运行依赖仍只有 httpx）。

    uv run python -m app.web.server                 # http://127.0.0.1:8100
    uv run python -m app.web.server --provider doubao

路由：
    GET  /            单页聊天界面
    GET  /api/meta    当前模式（provider / 数据源 / 三个上限 / 工具清单）
    POST /api/chat    SSE：event=step（每次工具调用）-> answer -> done

为什么不用 FastAPI：离线演示要 `uv sync` 完就能起、不加依赖。这个页面只服务本机浏览器，
标准库的 ThreadingHTTPServer 够用；真要上公网再换框架，循环层不用动。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import re
import sys
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.adapters.fake import DEMO_INTERVIEW_ID, demo_script
from app.capabilities.agent.loop import AgentLoop, Step, stop_text
from app.capabilities.llm.contracts import ChatMessage, LLMProvider
from app.config.container import build_agent, build_provider, build_registry
from app.config.settings import Settings, load_settings

logger = logging.getLogger(__name__)

INDEX_HTML = Path(__file__).with_name("index.html")
MAX_MESSAGE_CHARS = 2000
MAX_HISTORY_MESSAGES = 8
MAX_BODY_BYTES = 128 * 1024
MAX_DRAIN_BYTES = 4 * 1024 * 1024
MAX_STEP_OUTPUT_CHARS = 6000

# fake 模式按问题里的面试 ID 生成脚本，和 CLI 的规则一致
_INTERVIEW_ID = re.compile(r"itv_\d{8}_\d{2}")

ProviderFactory = Callable[[Settings, str], LLMProvider]


def _default_provider_factory(settings: Settings, message: str) -> LLMProvider:
    """真模型直接建；fake 每次请求重置脚本，否则多轮会把脚本用尽。"""
    if settings.provider != "fake":
        return build_provider(settings)
    found = _INTERVIEW_ID.search(message)
    return build_provider(
        settings,
        demo_script(found.group(0) if found else DEMO_INTERVIEW_ID),
    )


class ChatServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        settings: Settings,
        provider_factory: ProviderFactory | None = None,
    ) -> None:
        super().__init__(address, ChatHandler)
        self.settings = settings
        self.provider_factory = provider_factory or _default_provider_factory
        self._meta: dict | None = None

    def build_agent(self, message: str) -> AgentLoop:
        return build_agent(self.settings, self.provider_factory(self.settings, message))

    def meta(self) -> dict:
        if self._meta is None:
            s = self.settings
            tools = [
                {
                    "name": schema["function"]["name"],
                    "description": _first_sentence(schema["function"]["description"]),
                }
                for schema in build_registry(s).schemas()
            ]
            self._meta = {
                "provider": s.provider,
                "data_source": s.data_source,
                "limits": {
                    "max_rounds": s.max_rounds,
                    "max_repeats": s.max_repeats,
                    "total_timeout": s.total_timeout,
                },
                "tools": tools,
            }
        return self._meta


class ChatHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: ChatServer

    # ---------- 路由 ----------

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的命名约定
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send_file(INDEX_HTML, "text/html; charset=utf-8")
        elif path == "/api/meta":
            self._send_json(200, self.server.meta())
        elif path == "/favicon.ico":
            self._send_bytes(b"", "image/x-icon")
        else:
            self._send_json(404, {"error": "not_found", "message": f"没有这个路径：{path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path != "/api/chat":
            self._send_json(404, {"error": "not_found", "message": f"没有这个路径：{path}"})
            return
        try:
            message, history = _parse_chat(self._read_json())
        except ValueError as err:
            self._send_json(400, {"error": "bad_request", "message": str(err)})
            return
        self._stream(message, history)

    # ---------- 核心：把一轮任务流式吐给页面 ----------

    def _stream(self, message: str, history: list[ChatMessage]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        agent = self.server.build_agent(message)

        def on_step(step: Step) -> None:
            self._event("step", _step_payload(step))

        try:
            result = asyncio.run(agent.run(message, history=history, on_step=on_step))
        except Exception:  # noqa: BLE001 - 不给浏览器 500，错误也走事件流
            logger.exception("聊天请求失败")
            self._event(
                "error",
                {
                    "message": "这一轮没跑起来",
                    "suggestion": "看服务端日志；fake 模式下先确认脚本轮次够用",
                },
            )
            return

        self._event("answer", {"content": result.answer})
        self._event(
            "done",
            {
                "rounds": result.rounds,
                "tool_calls": result.tool_calls,
                "failed_calls": result.failed_calls,
                "elapsed_ms": result.elapsed_ms,
                "stop_reason": result.stop_reason,
                "stop_text": stop_text(result.stop_reason),
            },
        )

    def _event(self, name: str, data: dict) -> None:
        body = f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        try:
            self.wfile.write(body.encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # 浏览器关页面了；loop 的回调异常会被吞掉，这一轮就当白跑
            self.close_connection = True

    # ---------- 请求 / 响应 ----------

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as err:
            raise ValueError("Content-Length 不是数字") from err
        if length <= 0:
            raise ValueError("请求体为空")
        if length > MAX_BODY_BYTES:
            # 先把请求体读完再拒绝：带着未读数据关连接，TCP 会发 RST，
            # 浏览器拿到的是「连接中断」而不是这条 400。
            self._drain(length)
            raise ValueError("请求体过大（历史太长或消息太长）")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise ValueError(f"请求体不是合法 JSON：{err}") from err
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是对象")
        return payload

    def _drain(self, length: int) -> None:
        remaining = min(length, MAX_DRAIN_BYTES)
        while remaining > 0:
            chunk = self.rfile.read(min(64 * 1024, remaining))
            if not chunk:
                return
            remaining -= len(chunk)

    def _send_file(self, path: Path, content_type: str) -> None:
        try:
            body = path.read_bytes()
        except OSError:
            self._send_json(500, {"error": "missing_page", "message": f"缺少 {path.name}"})
            return
        self._send_bytes(body, content_type)

    def _send_bytes(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        logger.debug("%s - %s", self.address_string(), fmt % args)


# ---------- 纯函数（好测） ----------


def _parse_chat(payload: dict) -> tuple[str, list[ChatMessage]]:
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("消息不能为空")
    message = message.strip()
    if len(message) > MAX_MESSAGE_CHARS:
        raise ValueError(f"消息超过 {MAX_MESSAGE_CHARS} 字，请拆开问")

    raw_history = payload.get("history") or []
    if not isinstance(raw_history, list):
        raise ValueError("history 必须是数组")

    history: list[ChatMessage] = []
    for item in raw_history:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        if not content.strip():
            continue
        history.append(ChatMessage(role=role, content=content.strip()[:MAX_MESSAGE_CHARS]))
    return message, history[-MAX_HISTORY_MESSAGES:]


def _step_payload(step: Step) -> dict:
    output = step.output
    truncated = len(output) > MAX_STEP_OUTPUT_CHARS
    return {
        "round": step.round,
        "tool": step.tool,
        "arguments": step.arguments,
        "ok": step.ok,
        "blocked": step.blocked,
        "elapsed_ms": step.elapsed_ms,
        "output": output[:MAX_STEP_OUTPUT_CHARS],
        "truncated": truncated,
    }


def _first_sentence(text: str, limit: int = 60) -> str:
    head = text.strip().split("。", 1)[0].replace("\n", " ")
    return head if len(head) <= limit else head[:limit] + "…"


# ---------- 入口 ----------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pass-up-agent-web",
        description="PassUp 面试复盘 Agent 的聊天页（本机演示用）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="默认只监听本机，别随手开 0.0.0.0")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--provider", choices=["fake", "doubao", "deepseek", "vllm"])
    parser.add_argument("--data-source", choices=["fake", "api"], help="覆盖 DATA_SOURCE")
    parser.add_argument("--max-rounds", type=int, help="覆盖 AGENT_MAX_ROUNDS，用来演示降级")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    settings = load_settings()
    overrides = {}
    if args.provider:
        overrides["provider"] = args.provider
    if args.data_source:
        overrides["data_source"] = args.data_source
    if args.max_rounds:
        overrides["max_rounds"] = args.max_rounds
    if overrides:
        settings = dataclasses.replace(settings, **overrides)

    server = ChatServer((args.host, args.port), settings)
    host, port = server.server_address[:2]
    print(f"PassUp Agent 聊天页：http://{host}:{port}")
    print(
        f"provider={settings.provider} · data_source={settings.data_source} · "
        f"max_rounds={settings.max_rounds} · timeout={settings.total_timeout:g}s"
    )
    if settings.provider == "fake":
        print("fake：工具调用与回答都是脚本化的，只演示链路；换真模型见 README「换真模型」")
    if settings.data_source == "api":
        print(f"data_source=api：需要 pass-up.backend 在 {settings.passup_base_url}")
        print("token 15 分钟过期，长跑前重取")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
