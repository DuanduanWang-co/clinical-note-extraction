"""检查每一条抽取结果能否在原文中找到依据。

注意：这里只做字面核查，不能判断语义（例如否认状态是否标对）。
"""
import re
import unicodedata
from typing import Literal

from app.schema import Item

# 丢掉也不改变意思的虚词
FILLERS = set("a an and at by for from in of on or the to with 的".split())
Verdict = Literal["verified", "review", "not_found"]

# 英文单词和数字按整体切分，其他字符（含汉字、标点）逐个切分
TOKEN = re.compile(r"[a-z]+|\d+|[^\sa-z\d]")


def normalize(text: str) -> str:
    """统一全角/半角和大小写，切分后用空格连接，首尾补空格。"""
    tokens = TOKEN.findall(unicodedata.normalize("NFKC", text).lower())
    return f" {' '.join(tokens)} " if tokens else ""


def contains(text: str, part: str) -> bool:
    """part 是否作为完整片段出现在 text 中（不会匹配到单词内部）。"""
    needle = normalize(part)
    return bool(needle) and needle in normalize(text)


def lost_words(old: str, new: str) -> list[str]:
    """改名后丢失的实义词，例如 dilated pupils → pupils 丢了 dilated。"""
    remaining = set(normalize(new).split())
    return [word for word in normalize(old).split()
            if word.isalnum() and word not in FILLERS and word not in remaining]


def verify(item: Item, note: str) -> Verdict:
    if not contains(note, item.evidence):
        return "not_found"   # 依据是编造或改写的
    if not contains(item.evidence, item.name):
        return "review"      # 依据存在，但里面没有这个名称
    return "verified"
