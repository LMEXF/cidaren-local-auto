"""Restore the original word-bank strings after matching a normalized phrase."""


def restore_phrase_submission(topic, answer):
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("组词答案需要是非空的逗号分隔词串。")
    options = topic.get("options") if isinstance(topic, dict) else None
    if not isinstance(options, list) or not options:
        raise ValueError("无法还原缺少词库的组词答案。")
    available = []
    for option in options:
        text = option.get("content") if isinstance(option, dict) else None
        if not isinstance(text, str) or not text.strip() or "," in text or "，" in text:
            raise ValueError("原始词条需要是可用逗号分隔的文本。")
        available.append(text)

    restored = []
    for part in answer.split(","):
        normalized = " ".join(part.split())
        match = next((i for i, text in enumerate(available) if " ".join(text.split()) == normalized), None)
        if not normalized or match is None:
            raise ValueError("组词答案与原始词库内容或可用次数不符。")
        restored.append(available.pop(match))
    return ",".join(restored)
