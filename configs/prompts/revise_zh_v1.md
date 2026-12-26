<note>
{note}
</note>

以下条目没有通过自动检查，problem 说明了原因：
{items}

逐条决定如何处理：
- "fix"：条目正确，但依据或名称写得不对。给出修正后的 name 和 evidence。evidence 必须是病历中连续的一段，逐字复制；name 必须原样出现在 evidence 中。
- "keep"：条目正确，但无法这样表达，例如这几个字在原文中不相连。
- "drop"：病历不支持这一条。

仅这次回复改用以下 JSON 格式，每个 id 一条：
{"revisions": [{"id": 0, "action": "fix|keep|drop", "name": "...", "evidence": "..."}]}
