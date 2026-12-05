"""Identify a local question by its content and describe a selection in its displayed order."""

import json
import re
from collections import Counter


_POSITION_REFERENCE = re.compile(
    r"\b(?:all|none|both|either|neither)\s+(?:of\s+)?(?:the\s+)?(?:above|below)\b"
    r"|\b(?:options?|choices?)\s*[:#]?\s*\(?[a-h\d]\b"
    r"|(?<![a-z0-9])[a-h]\s*(?:and|or|[,&/+，、]|和|与|及|或)\s*[a-h](?![a-z0-9])"
    r"|(?:选项|答案)\s*[a-h\d]|第[一二三四五六七八九十\d]+个?(?:选项|答案|项)"
    r"|(?:以上|上述)(?:的)?(?:选项|所|皆|均|都|全|两|三)",
    re.IGNORECASE,
)
_OPTION_LABEL = re.compile(r"^\s*(?:[A-H]\s*[.、．)]|[a-h\d]+[.)]\s+|[（(][A-Ha-h\d]+[）)])")
_DEFINITION_OPTION = re.compile(
    r"^(n|v|vt|vi|a|adj|adv|pron|prep|conj|num|art|det|aux|int|interj)\.\s*(.+)$")
_GLOSS_ORDER_REFERENCE = re.compile(r"依次|按顺序|先后顺序|分别对应|前者|后者|[①②③④⑤⑥⑦⑧⑨]")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)

def get_topic_mode(topic):
    value = topic.get("topic_mode")
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return value


def _display(value):
    if isinstance(value, list):
        return [_display(item) for item in value]
    if isinstance(value, dict):
        fields = ("content", "remark", "relation", "text", "meaning", "translation")
        return {key: _display(value[key]) for key in fields if key in value}
    return value


def definition_option_key(text):
    """Identify an explicit Chinese dictionary gloss without guessing synonyms."""
    if not isinstance(text, str):
        return None
    match = _DEFINITION_OPTION.fullmatch(text.strip())
    if match is None:
        return None
    part_of_speech, gloss = match.groups()
    if not re.search(r"[\u3400-\u9fff]", gloss) or _GLOSS_ORDER_REFERENCE.search(gloss):
        return None
    if re.search(r"(?:^|\s|[;；/])(?:n|v|vt|vi|a|adj|adv|pron|prep|conj|num|art|det|aux|int|interj)\.", gloss):
        return None
    if re.search(r"[;；]", gloss) and re.search(r"[()（）\[\]【】]", gloss):
        return None
    meanings = [" ".join(item.split()) for item in re.split(r"[;；]", gloss)]
    if any(not item or re.match(r"\d+[.、)]", item) for item in meanings):
        return None
    return part_of_speech + ". " + "；".join(sorted(meanings))


def definition_option_keys(topic):
    """Recognize only unambiguous contextual vocabulary definition sets."""
    if not isinstance(topic, dict) or get_topic_mode(topic) != 11:
        return None
    answer_num = topic.get("answer_num", 1)
    if answer_num is not None and (type(answer_num) is not int or answer_num != 1) and answer_num != "1":
        return None
    stem = topic.get("stem")
    options = topic.get("options")
    if not isinstance(stem, dict) or not isinstance(stem.get("content"), str) or not isinstance(options, list) or len(options) < 2:
        return None
    keys = [definition_option_key(option.get("content")) if isinstance(option, dict) else None for option in options]
    if any(key is None for key in keys) or len(set(keys)) != len(keys):
        return None
    fields = ("topic_mode", "topic_type", "answer_num", "stem", "remark", "options")
    displayed = {key: _display(topic[key]) for key in fields if key in topic}
    return None if _POSITION_REFERENCE.search(_json(displayed)) else keys


def question_identity(topic: dict) -> str:
    """Return a JSON signature from question content without request or feedback metadata."""
    fields = ("topic_mode", "topic_type", "answer_num", "stem", "remark")
    signature = {key: _display(topic[key]) for key in fields if key in topic}
    if "topic_mode" in signature:
        signature["topic_mode"] = get_topic_mode(topic)
    options = topic.get("options") or []
    visible = [
        {key: _display(option[key]) for key in ("content", "remark") if key in option}
        if isinstance(option, dict) else {"content": _display(option)}
        for option in options
    ]
    definition_keys = definition_option_keys(topic)
    if definition_keys is not None:
        for option, key in zip(visible, definition_keys):
            option["content"] = key
            if option.get("remark") is None:
                option.pop("remark", None)
    texts = [option.get("content") for option in visible]
    labels = [text.strip() if isinstance(text, str) else "" for text in texts]
    counts = Counter(labels)
    ambiguous = any(not label or n > 1 for label, n in counts.items())
    phrase = get_topic_mode(topic) == 32
    if ambiguous and not phrase:
        # A tag can distinguish identical visible options in this presentation.
        for label, raw, item in zip(labels, options, visible):
            if (not label or counts[label] > 1) and isinstance(raw, dict) and type(raw.get("answer_tag")) is int:
                item["answer_tag"] = raw["answer_tag"]
    order_matters = ambiguous or (definition_keys is None and any(_OPTION_LABEL.match(label) for label in labels))
    if phrase or (not order_matters and not _POSITION_REFERENCE.search(_json([signature, visible]))):
        visible.sort(key=_json)
    signature["options"] = visible
    return _json(signature)


def describe_selection(topic: dict, answer) -> str | None:
    """Resolve a selection only when the question establishes its meaning unambiguously."""
    if get_topic_mode(topic) == 32 and isinstance(answer, str):
        return answer if answer.strip() else None
    options = topic.get("options")
    if not isinstance(options, list) or not all(isinstance(option, dict) for option in options):
        return None
    multi = isinstance(answer, list)
    values = answer if multi else [answer]
    if not values or any(type(value) is not int for value in values) or len(set(values)) != len(values):
        return None
    tags = [option.get("answer_tag") for option in options]
    tagged = any(tag is not None for tag in tags)
    texts = [option.get("content") for option in options]
    labels = [text.strip() if isinstance(text, str) else None for text in texts]
    selected = []
    for value in values:
        if tagged:
            matches = [i for i, tag in enumerate(tags) if type(tag) is int and tag == value]
            if len(matches) != 1:
                return None
            index = matches[0]
        elif 0 <= value < len(options):
            index = value
        else:
            return None
        text = texts[index]
        if not labels[index] or labels.count(labels[index]) != 1:
            return None
        selected.append(text)
    return _json(selected) if multi else selected[0]
