"""Select an ordered word-bank phrase using this question's graded attempts."""

from collections import Counter
import html
import json
import re
import unicodedata
if __package__:
    from .question_identity import get_topic_mode
else:
    from question_identity import get_topic_mode


def _word_bank(topic):
    if not isinstance(topic, dict) or get_topic_mode(topic) != 32:
        raise ValueError("此选择器只支持按顺序组词题。")
    stem = topic.get("stem")
    if not isinstance(stem, dict) or not isinstance(stem.get("remark"), str) or not stem["remark"].strip():
        raise ValueError("请填写所组短语的中文含义。")
    options = topic.get("options")
    if not isinstance(options, list) or not options:
        raise ValueError("组词题需要候选词。")
    choices = []
    for option in options:
        text = option.get("content") if isinstance(option, dict) else None
        if not isinstance(text, str) or not text.strip() or re.search("[,，]", text):
            raise ValueError("每个候选词条都需要非空文本，且不能包含逗号。")
        choices.append(" ".join(text.split()))

    raw_template = str(stem.get("content", ""))
    blanks = unicodedata.normalize("NFKC", html.unescape(raw_template)).strip()
    blanks = blanks.translate(str.maketrans({"‐": "-", "‑": "-", "–": "-", "—": "-"}))
    if re.fullmatch(r"[0-9]{1,6}", blanks):
        count = int(blanks)
    elif "_" in blanks and re.fullmatch(r"[_\s.\-]+", blanks):
        groups = re.findall(r"_+", blanks)
        count = len(groups) if len(groups) > 1 else len(groups[0])
    else:
        raise ValueError(f"无法识别组词占位符 {blanks[:200]!r}，含义 {stem['remark'][:80]!r}。")
    if not 1 <= count <= len(choices):
        raise ValueError("应选词数必须在一个词和整个词库的大小之间。")
    return stem["remark"].strip(), choices, count


_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})
_QUOTE_PAIRS = {'"': '"', "'": "'", "“": "”", "‘": "’"}


class _AmbiguousPhrase(ValueError):
    pass


def _entry_key(text):
    return text.translate(_APOSTROPHES).casefold()


def _matching_entries(text, inventory, spellings):
    if text in inventory:
        return (text,)
    return spellings.get(_entry_key(text), ())


def _match_entries(parts, count, inventory, spellings):
    if len(parts) != count:
        raise ValueError(f"需要 {count} 个词条，实际返回 {len(parts)} 个。")
    used = Counter()
    words = []
    for index, part in enumerate(parts, 1):
        if not isinstance(part, str) or not part.strip():
            raise ValueError(f"第 {index} 个词条为空或不是文本。")
        matches = _matching_entries(" ".join(part.split()), inventory, spellings)
        if not matches:
            raise ValueError(f"第 {index} 个词条不在候选词库中。")
        if len(matches) > 1:
            raise _AmbiguousPhrase(f"第 {index} 个词条对应多个大小写或撇号拼写，请使用词库原文。")
        word = matches[0]
        used[word] += 1
        if used[word] > inventory[word]:
            raise ValueError(f"第 {index} 个词条重复使用超过词库提供的 {inventory[word]} 次。")
        words.append(word)
    return tuple(words)


def _segment_phrase(text, count, inventory, spellings):
    tokens = text.split()
    lengths = sorted({len(entry.split()) for entry in inventory})
    if len(tokens) == count or lengths == [1]:
        return _match_entries(tokens, count, inventory, spellings)
    if not lengths or not count * lengths[0] <= len(tokens) <= count * lengths[-1]:
        raise ValueError(f"译文的 {len(tokens)} 个英文单词无法组成要求的 {count} 个候选词条。")

    # Prefixes at the same position with the same inventory have identical possible
    # suffixes. Keep one representative plus an ambiguity flag instead of expanding
    # every ordering of the prefix.
    states = {(0, frozenset()): ((), False)}
    for remaining_slots in reversed(range(count)):
        following = {}
        for (pos, used_counts), (chosen, ambiguous) in states.items():
            used = dict(used_counts)
            for length in lengths:
                end = pos + length
                if not remaining_slots * lengths[0] <= len(tokens) - end <= remaining_slots * lengths[-1]:
                    continue
                matches = _matching_entries(" ".join(tokens[pos:end]), inventory, spellings)
                for word in matches:
                    new_count = used.get(word, 0) + 1
                    if new_count > inventory[word]:
                        continue
                    state = (end, frozenset((used | {word: new_count}).items()))
                    following[state] = (chosen + (word,), ambiguous or len(matches) > 1 or state in following)
        if not following:
            raise ValueError(f"译文无法按词库和可用次数切分成 {count} 个词条，请逐项返回。")
        states = following
    result, ambiguous = next(iter(states.values()))
    if ambiguous or len(states) > 1:
        raise _AmbiguousPhrase("这段译文可对应多种词条切分或拼写，请返回明确的词条数组。")
    return result


def _read_sequence(value, count, inventory, model_output):
    if value is None or value == [] or isinstance(value, str) and not value.strip():
        raise ValueError("没有返回任何词条。")
    spellings = {}
    for entry in inventory:
        spellings.setdefault(_entry_key(entry), []).append(entry)
    if isinstance(value, list):
        return _match_entries(value, count, inventory, spellings)
    if not isinstance(value, str):
        raise ValueError("词串需要是文本或由文本组成的词条数组。")
    if not model_output or re.search("[,，]", value):
        return _match_entries(re.split("[,，]", value), count, inventory, spellings)

    # Try the unmodified meaning first, including genuine punctuation and initial "to".
    text = value.strip()
    while True:
        try:
            return _segment_phrase(text, count, inventory, spellings)
        except _AmbiguousPhrase:
            raise
        except ValueError as exc:
            reason = str(exc)
        if len(text) >= 2 and _QUOTE_PAIRS.get(text[0]) == text[-1]:
            text = text[1:-1].strip()
        elif text and text[-1] in ".!?。！？":
            text = text.rstrip(".!?。！？").rstrip()
        else:
            break
    words = text.split(None, 1)
    if len(words) == 2 and words[0].casefold() == "to":
        return _segment_phrase(words[1], count, inventory, spellings)
    raise ValueError(reason)


def _sequence(value, count, inventory, *, model_output=False):
    try:
        return _read_sequence(value, count, inventory, model_output)
    except ValueError:
        return None


def describe_invalid_sequence(value, count, inventory):
    """Describe an invalid model response without copying its raw text into logs."""
    try:
        _read_sequence(value, count, inventory, model_output=True)
    except ValueError as exc:
        return str(exc)
    return ""


def decode_phrase_response(result, topic, schema) -> str | None:
    """Use a free translation only when it resolves to a currently eligible phrase."""
    if not isinstance(result, dict):
        return None
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    phrase_field = properties.get("phrase", {}) if isinstance(properties, dict) else {}
    eligible = phrase_field.get("enum") if isinstance(phrase_field, dict) else None
    translation = result.get("translation")
    phrase = result.get("phrase")
    if isinstance(eligible, list):
        if isinstance(translation, str):
            _, choices, count = _word_bank(topic)
            words = _sequence(translation, count, Counter(choices), model_output=True)
            if words is not None:
                translated = ",".join(words)
                if translated in eligible:
                    return translated
        return phrase if isinstance(phrase, str) else None

    words = result.get("words")
    if isinstance(words, list) and all(isinstance(word, str) for word in words):
        return ",".join(words)
    if isinstance(words, str):
        return words
    if isinstance(phrase, str):
        return phrase
    return translation if isinstance(translation, str) else None


def _small_orders(inventory, count, limit=512):
    """List distinct feasible orders up to the cutoff, counting duplicate tiles only once."""
    if len(inventory) == 1:
        return [(next(iter(inventory)),) * count]
    # Any mixed sequence of length n has at least n distinct rearrangements.
    if count > limit:
        return None
    distinct_prefixes = 1
    for offset in range(min(count, len(inventory))):
        distinct_prefixes *= len(inventory) - offset
        if distinct_prefixes > limit:
            return None

    remaining = inventory.copy()
    prefix = []
    orders = []

    def visit():
        if len(prefix) == count:
            orders.append(tuple(prefix))
            return len(orders) > limit
        for word in remaining:
            if remaining[word]:
                remaining[word] -= 1
                prefix.append(word)
                full = visit()
                prefix.pop()
                remaining[word] += 1
                if full:
                    return True
        return False

    return None if visit() else orders


def _string_choice_schema(candidates):
    return {
        "type": "object", "properties": {"phrase": {"type": "string", "enum": candidates}},
        "required": ["phrase"], "additionalProperties": False,
    }


def _phrase_pattern(inventory, count):
    # Escape regex operators, leaving spaces inside multi-word tiles literal.
    alternatives = "|".join(re.sub(r"([\\.^$|?*+(){}\[\]])", r"\\\1", word) for word in inventory)
    if (len(alternatives) + 3) * count + 1 > 8192:
        return None
    return "^" + " ".join(["(" + alternatives + ")"] * count) + "$"


def _too_long(value, limit):
    if isinstance(value, str):
        return len(value) > limit
    if isinstance(value, list):
        return len(value) > limit or sum(len(part) for part in value if isinstance(part, str)) > limit
    return False


def _invalid_preview(value):
    # Escape control characters before truncating, so one reply occupies one log line.
    text = json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, str):
        text = text[1:-1]
    marker = "…（已截断）"
    return text if len(text) <= 160 else text[:160 - len(marker)] + marker


def _phrase_payload(schema, instruction, question):
    return {
        "model": "english-tutor:4b", "stream": False,
        "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(question, ensure_ascii=False)},
        ],
        "format": schema, "options": {"temperature": 0, "num_predict": 256},
    }


# Budget the selector's messages before adapters append optional word references.
_REVIEW_MAX_BYTES = 8192
_REVIEW_BATCH_SIZE = 32
# Count logical selections; each callback retains the transport's retry policy.
_REVIEW_MAX_CALLS = 32


def _review_message_bytes(payload):
    return len(json.dumps(payload["messages"], ensure_ascii=False).encode("utf-8"))


def _set_phase_feedback(payload, question, rejected):
    feedback = list(rejected)
    while True:
        payload["messages"][-1]["content"] = json.dumps(
            {**question, "invalid_model_outputs": feedback}, ensure_ascii=False)
        if "eligible_candidates" not in question or _review_message_bytes(payload) <= _REVIEW_MAX_BYTES or not feedback:
            return
        # Optional correction examples must not displace the complete candidate list.
        feedback.pop(0)


def _candidate_review(question, eligible_orders):
    """Show a compact set of complete expressions, rather than only decoding choices."""
    candidates = [
        {"phrase": " ".join(order.split(",")), "answer": order}
        for order in sorted(eligible_orders)
    ]
    review_question = {key: value for key, value in question.items()
                       if key not in ("previously_graded_wrong_sequences", "invalid_model_outputs")}
    review_question.update(
        excluded_history_count=len(question.get("previously_graded_wrong_sequences", [])),
        eligible_candidates=candidates, invalid_model_outputs=[])
    payload = _phrase_payload(
        _string_choice_schema([candidate["answer"] for candidate in candidates]),
        "You are an English usage editor. Select the single candidate that is idiomatic English and "
        "matches the Chinese expression and its grammatical function. An ellipsis stands for an omitted "
        "argument. Read each candidate as a complete expression. Candidate order is not a quality ranking. "
        "The eligible candidates exclude this task's previously graded wrong full sequences. "
        "Return exactly one JSON object containing phrase, using the chosen candidate answer verbatim. "
        "Do not add an explanation.",
        review_question)
    return payload if _review_message_bytes(payload) <= _REVIEW_MAX_BYTES else None


def _candidate_batches(question, eligible_orders):
    """Cover every candidate without exceeding the review prompt's byte budget."""
    batches, current = [], []
    for order in sorted(eligible_orders):
        if _candidate_review(question, [order]) is None:
            return None
        if current and (len(current) >= _REVIEW_BATCH_SIZE
                        or _candidate_review(question, current + [order]) is None):
            batches.append(current)
            current = []
        current.append(order)
    if current:
        batches.append(current)
    return batches


def _choose_candidate_batches(question, eligible_orders, count, inventory, ask_model):
    """Compare local batch winners; only the final selection can be submitted."""
    pending, calls = sorted(eligible_orders), 0
    while len(pending) > 1:
        batches = _candidate_batches(question, pending)
        if not batches or len(batches) >= len(pending):
            raise ValueError("候选短语过长，无法在本地比较预算内完成选择。")
        print(f"    [组词比较] {len(pending)} 个候选分为 {len(batches)} 组，本地比较后再决定答案。")
        winners = []
        for batch in batches:
            if len(batch) == 1:
                winners.append(batch[0])
                continue
            payload = _candidate_review(question, batch)
            phase_question = json.loads(payload["messages"][-1]["content"])
            rejected = []
            for attempt in range(3):
                if calls >= _REVIEW_MAX_CALLS:
                    raise ValueError("本地候选比较已达到调用上限，未提交未确认的词序。")
                _set_phase_feedback(payload, phase_question, rejected)
                calls += 1
                raw = ask_model(payload)
                if raw is None:
                    raise RuntimeError("模型未返回可解析的组词答案，请查看上方 LLM error 日志。")
                max_chars = max(160, count * (max(map(len, inventory)) + 4) + 16)
                words = None if _too_long(raw, max_chars) else _sequence(raw, count, inventory, model_output=True)
                answer = ",".join(words) if words is not None else None
                if answer in batch:
                    winners.append(answer)
                    break
                rejected.append({"answer": _invalid_preview(raw), "reason": "必须返回本组候选中的完整词序。"})
                rejected = rejected[-2:]
                payload["options"]["temperature"] = 0.2
            else:
                raise ValueError("模型连续 3 次未返回本组候选中的完整词序，已停止本地比较。")
        pending = winners
    return pending[0]


def _choose_entries(question, count, inventory, wrong, ask_model):
    remaining = inventory.copy()
    prefix = []
    for index in range(count):
        candidates = [
            word for word, copies in remaining.items() if copies
            and (index + 1 < count or (*prefix, word) not in wrong)
        ]
        if not candidates:
            raise ValueError("当前词序的所有合法补全都已判错，请核对词序。")
        prompt = {**question, "prefix_in_reading_order": prefix, "next_entry_options": candidates}
        payload = _phrase_payload(_string_choice_schema(candidates),
                                  "Complete the English translation in reading order. Given the Chinese meaning "
                                  "and the existing prefix, choose exactly one next entry in phrase.", prompt)
        raw = ask_model(payload)
        if raw is None:
            raise RuntimeError("模型未返回可解析的组词答案，请查看上方 LLM error 日志。")
        if _too_long(raw, max(160, max(map(len, candidates)) + 20)):
            raise ValueError(f"模型第 {index + 1} 项输出超过候选词条的长度。")
        selected = _sequence(raw, 1, Counter(candidates))
        if selected is None:
            raise ValueError(f"模型第 {index + 1} 项没有选择当前允许的一个词条。")
        word = selected[0]
        prefix.append(word)
        remaining[word] -= 1
    words = _sequence(prefix, count, inventory)
    if words is None or words in wrong:
        raise ValueError("逐项组词未得到合规的新词序。")
    return words


def choose_phrase(history, task_id, release_id, topic, ask_model):
    """Return the exact ordered selection. The callback returns CSV text or a list of entries."""
    if any(value is None or not str(value).strip() for value in (task_id, release_id)):
        raise ValueError("请选择班级任务 ID 和发布 ID。")
    meaning, choices, count = _word_bank(topic)
    inventory = Counter(choices)
    correct = set()
    wrong = {}
    for row in history.lookup(task_id, release_id, topic):
        status = row["result"]
        if status not in ("correct", "wrong") or row["answer"] is None:
            continue
        words = _sequence(row["answer"], count, inventory)
        if words is None:
            continue
        if status == "correct":
            correct.add(words)
        else:
            wrong[words] = None

    if len(correct) > 1 or any(words in wrong for words in correct):
        raise ValueError("同一道组词题的历史判分冲突，请核对记录。")
    excluded = [",".join(words) for words in wrong]
    if correct:
        return {"answer": ",".join(next(iter(correct))), "source": "history", "excluded": excluded}

    question = {
        "Chinese expression": meaning,
        "displayed_template": topic["stem"]["content"],
        "number of entries": count,
        "word bank": choices,
        "previously_graded_wrong_sequences": list(wrong),
    }
    orders = _small_orders(inventory, count)
    review = None
    if orders is not None:
        eligible_orders = [",".join(order) for order in orders if order not in wrong]
        if not eligible_orders:
            raise ValueError("本题所有合法词序都有错答记录，请核对题目和历史判分。")
        schema = _string_choice_schema(eligible_orders)
        review = _candidate_review(question, eligible_orders)
        if wrong and review is None:
            batches = _candidate_batches(question, eligible_orders)
            if batches is not None and len(batches) > 1:
                answer = _choose_candidate_batches(question, eligible_orders, count, inventory, ask_model)
                return {"answer": answer, "source": "model", "excluded": excluded}
        instruction = ("Give the idiomatic English translation in phrase, separating the chosen "
                       "word-bank entries with commas in reading order.")
    else:
        items = {
            "type": "array", "items": {"type": "string", "enum": list(inventory)},
            "minItems": count, "maxItems": count,
        }
        if len(inventory) == len(choices):
            items["uniqueItems"] = True
        schema = {
            "type": "object", "properties": {"words": items},
            "required": ["words"], "additionalProperties": False,
        }
        instruction = ("Translate the Chinese expression into idiomatic English using the word-bank entries. "
                       "Return them in reading order in words. Observe the count and available copies. "
                       "Previously graded wrong sequences exclude only those full sequences.")
    constrained = review or _phrase_payload(schema, instruction, question)
    phases = [(constrained, 3)]
    if wrong and review is not None:
        print(f"    [组词比较] 对照 {len(eligible_orders)} 个未判错的完整词序。")
    pattern = _phrase_pattern(inventory, count)
    # Once the model has a graded mistake, compare complete remaining expressions
    # first instead of inviting the same unconstrained word order again.
    if pattern is not None and not (wrong and review is not None):
        natural_schema = {
            "type": "object", "properties": {"phrase": {"type": "string", "pattern": pattern}},
            "required": ["phrase"], "additionalProperties": False,
        }
        natural = _phrase_payload(
            natural_schema,
            "Arrange the selected word-bank entries into one idiomatic English expression with the given "
            "Chinese meaning. Return natural English in phrase, separated by spaces. "
            f"Use exactly {count} entries, with each entry used at most as many times as it appears in the bank. "
            "The bank may contain distractors. Preserve the spelling and punctuation of each chosen entry. "
            "Include the articles required by the expression. Avoid the full sequences already graded wrong.",
            question)
        phases.insert(0, (natural, 2))
    rejected = []
    attempt = 0
    total = sum(budget for _, budget in phases)
    # Leave room for separators, outer quotes and punctuation accepted by the decoder.
    max_chars = max(160, count * (max(map(len, inventory)) + 4) + 16)
    for payload, budget in phases:
        phase_question = json.loads(payload["messages"][-1]["content"])
        for _ in range(budget):
            attempt += 1
            _set_phase_feedback(payload, phase_question, rejected)
            raw = ask_model(payload)
            if raw is None:
                raise RuntimeError("模型未返回可解析的组词答案，请查看上方 LLM error 日志。")
            too_long = _too_long(raw, max_chars)
            words = None if too_long else _sequence(raw, count, inventory, model_output=True)
            if words is not None and words not in wrong:
                return {"answer": ",".join(words), "source": "model", "excluded": excluded}
            if too_long:
                reason = "模型输出超过当前词库可能需要的长度。"
            elif words is not None:
                reason = "该完整词序已有明确错答记录"
            else:
                reason = describe_invalid_sequence(raw, count, inventory)
            preview = _invalid_preview(raw)
            correction = {"answer": preview, "reason": reason}
            if not too_long and count == sum(inventory.values()):
                for partial_count in range(1, count):
                    partial = _sequence(raw, partial_count, inventory, model_output=True)
                    if partial is not None:
                        correction["missing_entries"] = list((inventory - Counter(partial)).elements())
                        break
                if "missing_entries" not in correction and all(len(word.split()) == 1 for word in inventory):
                    parts = []
                    if isinstance(raw, list):
                        parts = raw
                    elif isinstance(raw, str):
                        parts = re.split(r"[,，\s]+", raw.strip())
                    recognized = Counter()
                    for part in parts:
                        if not isinstance(part, str):
                            continue
                        matches = [word for word in inventory if _entry_key(word) == _entry_key(part)]
                        if len(matches) == 1:
                            recognized[matches[0]] += 1
                    correction["missing_entries"] = list((inventory - recognized).elements())
            rejected.append(correction)
            rejected = rejected[-2:]
            print(f"    [组词修正 {attempt}/{total}] {reason} 模型输出 {preview}")
            payload["options"]["temperature"] = 0.2
    if orders is None:
        words = _choose_entries(question, count, inventory, wrong, ask_model)
        return {"answer": ",".join(words), "source": "model", "excluded": excluded}
    print(f"    [组词失败] {meaning}，需要 {count} 个词条，词库 {json.dumps(choices, ensure_ascii=False)}")
    raise ValueError(f"模型连续 {total} 次未返回合规的新词序。最后原因：{reason}")
