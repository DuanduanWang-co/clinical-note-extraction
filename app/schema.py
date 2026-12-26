"""抽取结果的数据结构。"""
from typing import Literal

from pydantic import BaseModel

Category = Literal["diagnosis", "medication", "allergy", "abnormal_finding"]
Status = Literal["present", "negated", "history", "family"]


class Item(BaseModel):
    category: Category
    name: str            # 诊断名 / 药名 / 过敏原 / 异常项
    detail: str = ""     # 剂量、数值、时间等
    status: Status       # 现有 / 否认 / 既往 / 家族史
    evidence: str        # 从原文逐字摘录的依据


class Extraction(BaseModel):
    items: list[Item]
