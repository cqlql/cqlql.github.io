"""面试数据源：工具只认这个协议，fake 与真接口各实现一份。

为什么抽这一层：工具的 name / description / parameters 是**实验变量**（模型选不选对，
取决于描述怎么写），换数据源不该顺带改它们。所以换数据源只换 handler 背后的 store。

协议只有三个方法，够三个工具用；多一个都别加 —— 每加一个方法，两种实现都要跟着维护。
"""

import json
from pathlib import Path
from typing import Any, Protocol


class InterviewStore(Protocol):
    def get_interview(self, interview_id: str) -> dict[str, Any] | None:
        """查一场面试的记录；不存在返回 None（由工具翻译成可回填的错误）。"""

    def has_interview(self, interview_id: str) -> bool:
        """只判断存在性。真接口上等价一次 get，实现里可以缓存。"""

    def search_questions(self, tags: list[str], difficulty: str) -> list[dict[str, Any]]:
        """按标签与难度查题库；difficulty 传 any 表示不限。"""


def tag_matches(question_tags: list[str], wanted: list[str]) -> bool:
    """标签匹配：双向包含即算中（「spring」命中「spring boot」，「并发编程」命中「并发」）。"""
    for want in wanted:
        a = want.replace(" ", "").lower()
        for have in question_tags:
            b = have.replace(" ", "").lower()
            if a in b or b in a:
                return True
    return False


class FakeStore:
    """读 `data/fake/*.json`，离线可跑，用于回归与人读得懂的 demo。"""

    def __init__(self, data_dir: Path) -> None:
        self.interviews: dict[str, dict] = json.loads(
            (data_dir / "interviews.json").read_text(encoding="utf-8")
        )
        self.questions: list[dict] = json.loads(
            (data_dir / "question_bank.json").read_text(encoding="utf-8")
        )

    def get_interview(self, interview_id: str) -> dict[str, Any] | None:
        return self.interviews.get(interview_id)

    def has_interview(self, interview_id: str) -> bool:
        return interview_id in self.interviews

    def search_questions(self, tags: list[str], difficulty: str) -> list[dict[str, Any]]:
        return [
            q
            for q in self.questions
            if tag_matches(q.get("tags", []), tags)
            and (difficulty == "any" or q.get("difficulty") == difficulty)
        ][:5]
