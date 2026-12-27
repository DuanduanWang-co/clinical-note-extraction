<note>
{note}
</note>

以下条目没有通过自动检查，problem 说明了原因：
{items}

逐条决定如何处理：
- "fix"：给出修正后的 name 和 evidence。evidence 必须是病历中连续的一段，逐字复制；name 必须原样出现在 evidence 中。新名称必须保留原名称的全部实义词，不能为了通过检查而缩短：删掉“受损”“升高”这类词会改变意思。
- "keep"：条目正确，但这些词在原文中不相连或说法不同，找不到这样的名称。会交给人工复核。
- "drop"：病历不支持这一条。

仅这次回复改用以下 JSON 格式，每个 id 一条：
{"revisions": [{"id": 0, "action": "fix|keep|drop", "name": "...", "evidence": "..."}]}
