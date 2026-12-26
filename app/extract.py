"""调用 DeepSeek，把病历文本转成结构化结果。"""
import os

from dotenv import load_dotenv
from openai import OpenAI

from app.schema import Extraction

SYSTEM_PROMPT = """你是病历信息抽取助手。从病历中抽取诊断、用药、过敏史、异常检查结果。

规则：
1. 只抽取病历里写明的内容，不推测、不补充。
2. evidence 必须从原文逐字复制，不改写、不拼接、不省略。
3. 否认的内容 status 填 negated，既往史填 history，家族史填 family，其余填 present。
4. name 尽量使用原文中的词。

只输出 JSON，格式如下：
{"items": [{"category": "diagnosis|medication|allergy|abnormal_finding",
            "name": "...", "detail": "...",
            "status": "present|negated|history|family",
            "evidence": "..."}]}"""


SYSTEM_PROMPT_EN = """You extract information from clinical case reports: diagnoses, medications, allergies, and symptoms or abnormal findings.

Rules:
1. Extract only what the text states. Do not infer or add anything.
2. evidence must be copied verbatim from the text, with no rewording, joining or omission.
3. status: negated if denied or ruled out, history for past history, family for family history, otherwise present.
4. name must use the wording of the text and be as short as possible (e.g. "chest pain", not "severe chest pain for 3 days").

Output JSON only:
{"items": [{"category": "diagnosis|medication|allergy|abnormal_finding",
            "name": "...", "detail": "...",
            "status": "present|negated|history|family",
            "evidence": "..."}]}"""


SYSTEM_PROMPT_EN_V2 = SYSTEM_PROMPT_EN + """

Additional rules:
- name is only the core term. Drop counts, sizes, locations, modifiers and descriptive clauses; put them in detail. Example: "several small cysts with irregular margins in the liver" -> name "cysts".
- history means a condition that already existed BEFORE the illness episode being reported (e.g. "a 10-year history of asthma"). Findings, test results and procedures that happen during the reported course are present, even though the text uses past tense.
- Negation and family context belong in status, never in name. Split joined terms into separate items. Example: "no family history of diabetes or stroke" -> two items, "diabetes" and "stroke", both negated."""


def extract(note: str, prompt: str = SYSTEM_PROMPT) -> Extraction:
    return extract_with_usage(note, prompt)[0]


def extract_with_usage(note: str, prompt: str):
    """返回 (抽取结果, token 用量)。"""
    load_dotenv()
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise RuntimeError("未找到 DEEPSEEK_API_KEY，请复制 .env.example 为 .env 并填入。")

    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com",
                    timeout=400, max_retries=0)
    response = client.chat.completions.create(
        model=os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash"),
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": note},
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("模型返回了空内容，请重试。")
    return Extraction.model_validate_json(content), response.usage
