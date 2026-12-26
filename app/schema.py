"""抽取结果的数据结构。"""
from typing import Literal

from pydantic import BaseModel, field_validator

Category = Literal["diagnosis", "medication", "allergy", "abnormal_finding"]
Status = Literal["present", "negated", "history", "family"]


class Item(BaseModel):
    category: Category
    name: str            # 诊断名 / 药名 / 过敏原 / 异常项
    detail: str = ""     # 剂量、数值、时间等
    status: Status       # 现有 / 否认 / 既往 / 家族史
    evidence: str        # 从原文逐字摘录的依据

    @field_validator("detail", mode="before")
    @classmethod
    def detail_null_to_empty(cls, value):
        """没有补充信息时，模型有时返回 null 而不是空字符串。"""
        return "" if value is None else value


class Extraction(BaseModel):
    items: list[Item]
