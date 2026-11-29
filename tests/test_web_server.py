"""聊天页后端：起真服务器打真 SSE，不 mock 传输层。

只测三件容易坏的事 —— 事件流顺序、降级路径、坏请求不给 500。
"""

import dataclasses
import json
import threading
from collections.abc import Iterator

import httpx
import pytest

from app.adapters.fake import FakeLLMProvider, demo_script
from app.config.settings import load_settings
from app.web.server import ChatServer, _parse_chat

TASK = "帮我复盘 itv_20261118_01 这场面试：哪些题答得弱？"


def _events(text: str) -> list[tuple[str, dict]]:
    out = []
    for frame in text.split("\n\n"):
        if not frame.strip():
            continue
        name, data = "message", []
        for line in frame.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            out.append((name, json.loads("\n".join(data))))
    return out


@pytest.fixture
def serve() -> Iterator:
    servers: list[ChatServer] = []

    def start(factory=None, **overrides):
        settings = dataclasses.replace(
            load_settings(), provider="fake", data_source="fake", **overrides
        )
        server = ChatServer(("127.0.0.1", 0), settings, factory)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        host, port = server.server_address[:2]
        return f"http://{host}:{port}"

    yield start

    for server in servers:
        server.shutdown()
        server.server_close()


def test_meta_and_page_are_served(serve) -> None:
    base = serve()
    with httpx.Client(timeout=10) as client:
        page = client.get(base + "/")
        assert page.status_code == 200
        assert "思考轨迹" in page.text

        meta = client.get(base + "/api/meta").json()
        assert meta["provider"] == "fake"
        assert [tool["name"] for tool in meta["tools"]] == [
            "get_interview_record",
            "search_question_bank",
            "generate_improvement",
        ]
        assert meta["limits"]["max_rounds"] >= 1


def test_chat_streams_three_steps_then_answer(serve) -> None:
    base = serve()
    with httpx.Client(timeout=15) as client:
        resp = client.post(base + "/api/chat", json={"message": TASK})
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        events = _events(resp.text)
        names = [name for name, _ in events]
        assert names == ["step", "step", "step", "answer", "done"]

        tools = [data["tool"] for name, data in events if name == "step"]
        assert tools == [
            "get_interview_record",
            "search_question_bank",
            "generate_improvement",
        ]
        assert all(data["ok"] for name, data in events if name == "step")

        done = events[-1][1]
        assert done["stop_reason"] == "answer"
        assert done["stop_text"] == "正常结束"
        assert done["tool_calls"] == 3
        assert done["rounds"] == 4


def test_degrade_is_streamed_not_500(serve) -> None:
    """轮次上限触发降级：状态码仍是 200，事件流里给部分答案。"""
    base = serve(lambda _settings, _message: FakeLLMProvider(demo_script()[:1]), max_rounds=1)
    with httpx.Client(timeout=15) as client:
        resp = client.post(base + "/api/chat", json={"message": TASK})
        assert resp.status_code == 200

        events = _events(resp.text)
        names = [name for name, _ in events]
        assert names == ["step", "answer", "done"]

        answer = dict(events)["answer"]["content"]
        assert "轮次上限" in answer

        done = events[-1][1]
        assert done["stop_reason"] == "max_rounds"
        assert done["stop_text"] == "已到轮次上限"


def test_bad_request_is_400_not_crash(serve) -> None:
    base = serve()
    with httpx.Client(timeout=10) as client:
        empty = client.post(base + "/api/chat", json={"message": "   "})
        assert empty.status_code == 400
        assert "消息不能为空" in empty.json()["message"]

        too_long = client.post(base + "/api/chat", json={"message": "x" * 3000})
        assert too_long.status_code == 400

        broken = client.post(
            base + "/api/chat",
            content=b"{not json",
            headers={"Content-Type": "application/json"},
        )
        assert broken.status_code == 400

        missing = client.get(base + "/api/nope")
        assert missing.status_code == 404


def test_parse_chat_trims_history() -> None:
    history = [{"role": "user", "content": f"q{i}"} for i in range(12)]
    history.append({"role": "system", "content": "不该被接受"})
    history.append({"role": "assistant", "content": "  "})
    message, parsed = _parse_chat({"message": "  你好  ", "history": history})

    assert message == "你好"
    assert len(parsed) == 8
    assert parsed[-1].content == "q11"
    assert all(m.role == "user" for m in parsed)
