"""Constrain bilingual word-bank exercises and restore their text response."""

import json
import re
from dataclasses import dataclass


QUESTION = "题目: 用选项中的词组成短语, 中文含义是「"
INSTRUCTION = "请选出正确的词并按正确顺序排列。只回答逗号分隔的选项内容(如: in,many,instances), 不要其他文字。"
APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})


@dataclass(frozen=True)
class PhrasePlan:
    count: int
    choices: tuple[str, ...]


def prepare_phrase(payload: dict, tag: str) -> PhrasePlan | None:
    if tag != "data_annotation" or payload.get("stream") or "response_format" in payload:
        return None
    messages = payload["messages"]
    roles = [message["role"] for message in messages]
    if roles not in (["user"], ["system", "user"]):
        return None
    prompt = messages[-1]["content"].replace("\r\n", "\n")
    notes, marker, question = prompt.partition(QUESTION)
    if not marker or not question.endswith("\n\n" + INSTRUCTION):
        return None
    if notes and not re.fullmatch(r"已知单词释义:\n(?:  [^:\n]+: [^\n]*\n)+\n", notes):
        return None
    meaning, marker, rest = question.removesuffix("\n\n" + INSTRUCTION).partition("」\n空格数: ")
    if not marker or not meaning.strip() or "\n" in meaning:
        return None
    blanks, marker, items = rest.partition("\n选项:\n")
    if not marker:
        return None
    blanks = blanks.strip()
    if re.fullmatch(r"[0-9]{1,6}", blanks):
        count = int(blanks)
    elif re.fullmatch(r"_+(?:[ \t]+_+)*", blanks):
        count = len(blanks.split())
    else:
        return None
    choices = []
    for index, line in enumerate(items.split("\n")):
        prefix = f"{index}. "
        if not line.startswith(prefix):
            return None
        word = line[len(prefix):].strip()
        if not word or "," in word or "，" in word:
            return None
        choices.append(word)
    if not 1 <= count <= len(choices):
        return None

    entries = list(dict.fromkeys(choices))
    alternatives = "|".join(re.sub(r"([\\.^$|?*+(){}\[\]])", r"\\\1", word) for word in entries)
    # Keep the grammar compact. Repeat one group per word instead of expanding
    # all possible phrases. Multi-word entries use array boundaries instead.
    pattern_size = (len(alternatives) + 3) * count + 1
    if pattern_size <= 8192 and all(len(word.split()) == 1 for word in entries):
        group = "(" + alternatives + ")"
        properties = {
            "phrase": {"type": "string", "pattern": "^" + " ".join([group] * count) + "$"},
        }
        output = "In phrase, join the selected entries in reading order with spaces."
    else:
        properties = {
            "words": {
                "type": "array",
                "items": {"type": "string", "enum": entries},
                "minItems": count, "maxItems": count,
            },
        }
        output = "In words, return each selected entry as one array item in reading order."
    instruction = (
        "Translate the Chinese expression into one idiomatic English phrase using exactly the requested "
        "number of word-bank entries. Use each entry at most as many times as it appears in the bank. "
        "Some entries may be distractors. Include the articles required by the phrase. "
        "Preserve each selected entry's spelling and punctuation. " + output + " Do not add an explanation."
    )
    question = json.dumps({"Chinese expression": meaning, "number of entries": count,
                           "word bank": choices}, ensure_ascii=False)
    schema = {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
    payload["messages"] = [
        {"role": "system", "content": instruction},
        {"role": "user", "content": question},
    ]
    payload["response_format"] = {
        "type": "json_schema",
        "json_schema": {"name": "word_bank_phrase", "strict": True, "schema": schema},
    }
    payload.setdefault("temperature", 0)
    phrase_budget = max(256, count * (max(map(len, entries)) + 8) + 64)
    payload["max_tokens"] = min(payload.get("max_tokens", 2048), phrase_budget, 2048)
    return PhrasePlan(count, tuple(choices))


def _key(word):
    return word.translate(APOSTROPHES).casefold()


def _match_words(plan, proposed):
    if not isinstance(proposed, list) or len(proposed) != plan.count:
        return None
    unused = list(plan.choices)
    answer = []
    for word in proposed:
        if not isinstance(word, str):
            return None
        word = word.strip()
        if word not in unused:
            normalized = _key(word)
            word = next((choice for choice in unused if _key(choice) == normalized), None)
            if word is None:
                return None
        answer.append(word)
        unused.remove(word)
    return answer


def render_phrase(plan: PhrasePlan, content: str) -> str:
    if not isinstance(content, str):
        raise ValueError("Expected a JSON word-bank response.")
    result = json.loads(content)
    if not isinstance(result, dict):
        raise ValueError("Expected an object containing the translation and selected words.")
    translation = result.get("phrase", result.get("translation"))
    if isinstance(translation, str):
        literal = translation.strip().strip('"“”').strip()
        for text in (literal, literal.rstrip(".!?。！？")):
            tokens = text.split()
            if len(tokens) == plan.count + 1 and tokens[0].casefold() == "to":
                tokens = tokens[1:]
            words = _match_words(plan, tokens)
            if words is not None:
                return ",".join(words)
    words = _match_words(plan, result.get("words"))
    if words is None:
        raise ValueError("The model response does not match the count and available word-bank entries.")
    return ",".join(words)
