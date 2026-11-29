"""PassUpApiStore 的契约测试：用 MockTransport 回放真实接口的响应形状，不连网。

为什么不用真后端：工具的映射逻辑该在 CI 里被守住，而不是等后端起了才发现字段改名。
真联调另算（见 README「接真接口」一节），这里只保证「响应长什么样 → 我们读出什么」。
"""

from pathlib import Path

import httpx
import pytest

from app.adapters.passup_api import PassUpApiStore
from app.capabilities.tools.interview_tools import build_interview_tools
from app.capabilities.tools.registry import ToolError, ToolRegistry

BASE = "http://passup.test/api"

DETAIL = {
    "code": 0,
    "message": "ok",
    "data": {
        "sessionId": 1024,
        "stage": "DONE",
        "companyNature": "SOE",
        "total": 2,
        "questions": [
            {
                "id": 11,
                "seq": 1,
                "content": "线程池核心线程数怎么定？",
                "focus": "线程池参数",
            },
            {
                "id": 12,
                "seq": 2,
                "content": "@Transactional 为什么会 self-invocation 失效？",
                "focus": "AOP 代理边界",
            },
        ],
        "answers": [{"questionId": 11, "choiceKey": "B"}],
    },
}

REPORT = {
    "code": 0,
    "data": {
        "sessionId": 1024,
        "stage": "DONE",
        "locked": True,
        "score": {"total": 62, "level": "一般"},
        "weakestType": {"code": "SPRING_TX", "label": "Spring 事务"},
        "detail": None,
    },
}

BANK = {
    "code": 0,
    "data": {
        "records": [
            {"id": 1, "content": "索引失效的常见场景？", "knowledgePoint": "MySQL"},
            {"id": 2, "content": "慢 SQL 排查顺序", "knowledgePoint": "MySQL"},
        ],
        "total": 2,
    },
}


def _store(handler) -> PassUpApiStore:
    return PassUpApiStore(BASE, token="t", transport=httpx.MockTransport(handler))


def _route(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/report"):
        return httpx.Response(200, json=REPORT)
    if path.endswith("/ai-interview/sessions/1024"):
        return httpx.Response(200, json=DETAIL)
    if "question-bank" in path:
        return httpx.Response(200, json=BANK)
    return httpx.Response(404, json={"code": 40400, "message": "not found"})


def test_record_maps_detail_and_report():
    store = _store(_route)
    record = store.get_interview("1024")

    assert record is not None
    assert record["interview_id"] == "1024"
    assert record["total"] == 2
    assert record["questions"][0]["your_choice"] == "B"
    assert record["questions"][1]["your_choice"] is None
    # 未解锁时不许假装看得到逐题评价
    assert record["report"]["locked"] is True
    assert "别假装" in record["report"]["note"]


def test_missing_interview_returns_none():
    store = _store(lambda request: httpx.Response(404, json={"code": 40400}))
    assert store.get_interview("nope") is None
    assert store.has_interview("nope") is False


def test_auth_error_becomes_tool_error():
    store = _store(lambda request: httpx.Response(401, json={"message": "unauthorized"}))
    with pytest.raises(ToolError) as err:
        store.get_interview("1024")
    assert err.value.error_type == "auth_error"


def test_server_error_and_business_code():
    with pytest.raises(ToolError) as err:
        _store(lambda request: httpx.Response(500)).get_interview("1024")
    assert err.value.error_type == "upstream_error"

    with pytest.raises(ToolError) as err:
        _store(
            lambda request: httpx.Response(200, json={"code": 40301, "message": "无权查看该场"})
        ).get_interview("1024")
    assert err.value.error_type == "business_error"


def test_timeout_is_translated():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ToolError) as err:
        _store(boom).get_interview("1024")
    assert err.value.error_type == "upstream_timeout"


def test_question_bank_dedupes_across_tags():
    store = _store(_route)
    items = store.search_questions(["MySQL", "MySQL", "索引"], "any")
    # 两个标签都命中同一批题，去重后仍是 2 条，不是 4 条
    assert [i["id"] for i in items] == [1, 2]
    # 生产库的 knowledgePoint 是单个编码，必须包成列表：下游 tag_matches 遍历字符串会按字符匹配
    assert items[0]["tags"] == ["MySQL"]


def test_not_found_business_code_returns_none():
    """真后端「不存在」是 HTTP 200 + code 40060，不是 404。

    当成 ToolError 处理会废掉 has_interview：模型会以为后端挂了，而不是「没有这场」。
    """
    body = {"code": 40060, "message": "面试场次不存在", "data": None}
    store = _store(lambda request: httpx.Response(200, json=body))
    assert store.get_interview("999999") is None
    assert store.has_interview("999999") is False


def test_report_reads_by_type_when_weakest_is_null():
    """未解锁时 weakestType 是 null，薄弱信息在 choiceStats / conclusion 里，不能丢。"""
    report = {
        "code": 0,
        "data": {
            "sessionId": 1024,
            "locked": True,
            "score": {"correct": 4, "answered": 8, "accuracy": 50},
            "weakestType": None,
            "choiceStats": [
                {"type": "VERBAL", "label": "言语理解", "correct": 0, "answered": 2},
                {"type": "DATA", "label": "资料分析", "correct": 2, "answered": 2},
            ],
            "conclusion": {"correct": 4, "wrong": 4, "unanswered": 0},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=report if request.url.path.endswith("/report") else DETAIL)

    record = _store(handler).get_interview("1024")
    assert record["report"]["by_type"] == [
        {"label": "言语理解", "correct": 0, "answered": 2},
        {"label": "资料分析", "correct": 2, "answered": 2},
    ]
    assert record["report"]["conclusion"]["wrong"] == 4


def test_segment_tag_matches_knowledge_point_prefix():
    """「资料分析」这类大类词在题干里不出现，只能靠 knowledgePoint 前缀过滤。"""
    bank = {
        "code": 0,
        "data": {
            "items": [
                {"id": 1, "content": "季度销售额差值？", "knowledgePoint": "DATA.READ.COMPARE"},
                {"id": 2, "content": "平均数还原？", "knowledgePoint": "DATA.AVERAGE.MIX"},
                {"id": 3, "content": "病句辨析", "knowledgePoint": "VERBAL.SENTENCE.DEFECT"},
            ],
            "total": 3,
        },
    }
    store = _store(lambda request: httpx.Response(200, json=bank))
    items = store.search_questions(["资料分析"], "any")
    assert [i["id"] for i in items] == [1, 2]


def test_tool_layer_surfaces_api_error_as_payload():
    """工具层不抛异常：错误要变成模型能读懂的 payload。"""
    registry = ToolRegistry()
    for tool in build_interview_tools(_store(lambda request: httpx.Response(401))):
        registry.register(tool)

    import asyncio

    ok, payload = asyncio.run(registry.invoke("get_interview_record", {"interview_id": "1024"}))
    assert ok is False
    assert "auth_error" in payload
    assert "DATA_SOURCE=fake" in payload


def test_container_switches_data_source(monkeypatch):
    from app.config.container import build_registry
    from app.config.settings import load_settings

    monkeypatch.setenv("DATA_SOURCE", "api")
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("PASS_UP_API_BASE", BASE)
    registry = build_registry(load_settings())
    assert "get_interview_record" in [s["function"]["name"] for s in registry.schemas()]

    monkeypatch.setenv("DATA_SOURCE", "fake")
    monkeypatch.setenv("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "fake"))
    registry = build_registry(load_settings())
    assert len(registry.schemas()) == 3

    monkeypatch.setenv("DATA_SOURCE", "sqlite")
    with pytest.raises(ValueError, match="未知 DATA_SOURCE"):
        build_registry(load_settings())
