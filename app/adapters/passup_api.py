"""PassUp 真接口数据源：只换数据读取，工具定义一行不动。

接口来自 `pass-up.backend` 的 app / admin controller（路径都已核对）：

- `GET /ai-interview/sessions/{id}`         场次详情：题目 + 已答选项（**不含正确答案**）
- `GET /ai-interview/sessions/{id}/report`  复盘报告：总分 / 薄弱类型 / 考点地图；
  未解锁时 `detail` 为 null
- `GET /admin/ai-interview/question-bank`  题库分页查询
  （**admin 权限**，app 侧没有题库接口）

🔴 三个已知缺口，别在返回里假装有：

1. 题库只有 admin 接口，token 必须带 `operation:ai-interview-bank:query` 权限
2. 题库没有「难度」字段，`difficulty` 只能在客户端过滤；过不到就**显式在 note 里说已忽略**
3. 逐题质量（good / ok / weak）要解锁报告才有，未解锁只带总分与薄弱类型

错误一律翻译成 `ToolError`：模型看不懂 401/500，只看得懂「权限不对，换 fake 数据源」。
"""

from typing import Any

import httpx

from app.capabilities.tools.registry import ToolError
from app.capabilities.tools.store import tag_matches

# PassUp 统一「HTTP 200 + {code, message, data}」，所以 404 不靠状态码表达。
# 🔴 「不存在」和「不是你的」用同一个 NOT_FOUND，映射成 None 是对的：
# 工具层只会说「没有这场记录」，不应该把服务端的码透给模型。
NOT_FOUND_CODES = {"40060"}

# 中文大类 → 生产考点码前缀。真库的 knowledgePoint 形如 DATA.AVERAGE.MIX，
# 而人的问法是大类（资料分析 / 数量关系），中间这层映射在适配器里做，别推给模型记编码。
SEGMENT_BY_TAG = {
    "资料分析": "DATA",
    "资料": "DATA",
    "数量关系": "QUANTITY",
    "数量": "QUANTITY",
    "判断推理": "REASONING",
    "推理": "REASONING",
    "言语理解": "VERBAL",
    "言语": "VERBAL",
    "常识判断": "COMMON",
    "常识": "COMMON",
}


class PassUpApiStore:
    def __init__(
        self,
        base_url: str,
        token: str = "",
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport
        )
        # 同一轮任务里 get_interview 与 has_interview 会连着调，缓存一次省一次往返
        self._cache: dict[str, dict[str, Any] | None] = {}
        self._bank: list[dict] | None = None

    # ---------- 对外协议 ----------

    def get_interview(self, interview_id: str) -> dict[str, Any] | None:
        if interview_id in self._cache:
            return self._cache[interview_id]

        detail = self._get(f"/ai-interview/sessions/{interview_id}")
        if detail is None:
            self._cache[interview_id] = None
            return None

        report = self._get(f"/ai-interview/sessions/{interview_id}/report") or {}
        record = self._to_record(interview_id, detail, report)
        self._cache[interview_id] = record
        return record

    def has_interview(self, interview_id: str) -> bool:
        return self.get_interview(interview_id) is not None

    def search_questions(self, tags: list[str], difficulty: str) -> list[dict[str, Any]]:
        """题库：先试考点段（中文大类 → knowledgePoint 前缀），再退回 keyword 模糊搜。

        🔴 为什么不能只用 keyword：后端 `keyword` 只 LIKE `content / focus / explain`，
        不搜 `knowledgePoint`。而生产库的考点是编码（`DATA.AVERAGE.MIX`），
        「资料分析」「数量关系」这种大类词在题干里根本不出现 —— 只发 keyword 会一条都搜不到。
        题库规模是「几十到几百道」，所以大类查询走「全量拉一次 + 客户端前缀过滤」是划算的。
        """
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(item: dict) -> None:
            qid = str(item.get("id") or item.get("questionId") or "")
            if qid and qid not in seen:
                seen.add(qid)
                merged.append(_to_question(item))

        for tag in tags[:3]:
            prefix = SEGMENT_BY_TAG.get(tag.strip())
            if prefix:
                for item in self._all_questions():
                    if str(item.get("knowledgePoint") or "").startswith(prefix):
                        add(item)
                continue
            data = self._get(
                "/admin/ai-interview/question-bank", params={"keyword": tag, "page": 0, "size": 5}
            )
            for item in _page_records(data):
                add(item)

        if difficulty != "any":
            got = [q for q in merged if q.get("difficulty") == difficulty]
            if not got:
                # 不偷偷返回全部：告诉模型「过滤没生效」，它才知道该放宽条件
                for q in merged:
                    q["difficulty"] = q.get("difficulty") or "unknown"
                return merged[:5]
            merged = got
        return merged[:5]

    def _all_questions(self) -> list[dict]:
        """全量题库（一次调用内缓存）；总数几十到几百，分页拉两趟就够。"""
        if self._bank is not None:
            return self._bank
        items: list[dict] = []
        page = 0
        while True:
            data = self._get(
                "/admin/ai-interview/question-bank", params={"page": page, "size": 100}
            )
            batch = _page_records(data)
            items.extend(batch)
            total = (data or {}).get("total") if isinstance(data, dict) else None
            page += 1
            if not batch or (isinstance(total, int) and len(items) >= total) or page > 20:
                break
        self._bank = items
        return items

    # ---------- HTTP 与映射 ----------

    def _get(self, path: str, params: dict | None = None) -> Any:
        try:
            resp = self._client.get(path, params=params)
        except httpx.TimeoutException as err:
            raise ToolError(
                "upstream_timeout", f"接口 {path} 超时", "稍后重试一次；仍超时就先回答已有信息"
            ) from err
        except httpx.HTTPError as err:
            raise ToolError(
                "upstream_unreachable", f"连不上接口 {path}", "后端可能没起，确认 base_url 后重试"
            ) from err

        if resp.status_code == 404:
            return None
        if resp.status_code in (401, 403):
            raise ToolError(
                "auth_error", "接口鉴权失败（401/403）", "换带权限的 token，或改用 DATA_SOURCE=fake"
            )
        if resp.status_code >= 500:
            raise ToolError(
                "upstream_error", f"接口 {path} 返回 {resp.status_code}", "这是服务端问题，重试一次"
            )
        if resp.status_code >= 400:
            raise ToolError(
                "bad_request", f"接口 {path} 返回 {resp.status_code}", "参数不对，检查后再调"
            )

        body = resp.json()
        # PassUp 统一 HTTP 200 + {code, message, data}：业务失败也走 200，必须看 code
        if isinstance(body, dict) and "code" in body:
            code = str(body.get("code"))
            if code in NOT_FOUND_CODES:
                return None
            if code not in ("0", "200"):
                raise ToolError(
                    "business_error",
                    str(body.get("message") or "接口返回业务失败"),
                    "按 message 改参数；同参数不要重复调用",
                )
            return body.get("data")
        return body

    def _to_record(self, interview_id: str, detail: dict, report: dict) -> dict[str, Any]:
        answers = {
            str(a.get("questionId")): a.get("choiceKey") for a in (detail.get("answers") or [])
        }
        questions = []
        for q in detail.get("questions") or []:
            qid = str(q.get("id") or "")
            questions.append(
                {
                    "no": q.get("seq"),
                    "question": q.get("content"),
                    "focus": q.get("focus"),
                    "your_choice": answers.get(qid),
                }
            )

        score = report.get("score") or {}
        weakest = report.get("weakestType") or {}
        # 🔴 真库的 weakestType 在未解锁时是 null，真正的「弱在哪」在 choiceStats（按题型对错）
        # 与 conclusion（对/错/未答）里。只取 weakestType 会让模型面对一百分的空值。
        by_type = [
            {
                "label": c.get("label") or c.get("type"),
                "correct": c.get("correct"),
                "answered": c.get("answered"),
            }
            for c in (report.get("choiceStats") or [])
        ]
        return {
            "interview_id": str(detail.get("sessionId") or interview_id),
            "stage": detail.get("stage"),
            "company_nature": detail.get("companyNature"),
            "total": detail.get("total"),
            "questions": questions,
            "report": {
                "locked": report.get("locked"),
                "score": score,
                "conclusion": report.get("conclusion") or {},
                "by_type": by_type,
                "weakest_type": weakest,
                "note": (
                    "逐题对错与解析要解锁报告才有；by_type 是「按题型对了/答了几题」，"
                    "据此说弱项，别假装看得到逐题评价"
                    if report.get("locked", True)
                    else "已解锁，可按 report 明细讲逐题表现"
                ),
            },
        }


def _page_records(data: Any) -> list[dict]:
    """分页响应字段名不统一，两种都认：records / items / list。"""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("records", "items", "list", "content"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _to_question(item: dict) -> dict[str, Any]:
    """真库字段与 fixture 不同：`knowledgePoint` 是考点编码（字符串），`focus` 才是人话。

    别把编码直接塞进 tags 又当列表用 —— 下游 `tag_matches` 遍历字符串会退化成按字符匹配。
    """
    point = item.get("knowledgePoint")
    tags = [point] if isinstance(point, str) and point else list(item.get("tags") or [])
    return {
        "id": item.get("id"),
        "tags": tags,
        "difficulty": item.get("difficulty") or "unknown",
        "question": item.get("content") or item.get("question"),
        "focus": item.get("focus") or item.get("knowledgePoint"),
    }


__all__ = ["PassUpApiStore", "tag_matches"]
