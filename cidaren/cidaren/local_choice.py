"""Answer a local single-choice question using the task's own graded history."""

import argparse
from contextlib import closing
import http.client
import json
import re
from pathlib import Path
import sqlite3

if __package__:
    from .task_history import DEFAULT_PATH, TaskHistory
    from .question_identity import get_topic_mode, definition_option_keys
else:
    from task_history import DEFAULT_PATH, TaskHistory
    from question_identity import get_topic_mode, definition_option_keys


PARTS_OF_SPEECH = ("noun", "verb", "adjective", "adverb", "other")
_DEFINITION_CLASSES = {
    "n": "noun", "v": "verb", "vt": "verb", "vi": "verb", "aux": "verb",
    "a": "adjective", "adj": "adjective", "adv": "adverb",
}


def _part_of_speech_payload(sentence):
    return {
        "operation": "part_of_speech", "model": "english-tutor:4b", "stream": False,
        "messages": [
            {"role": "system", "content":
             "Identify the grammatical part of speech of the word inside braces in the given English sentence. "
             "Analyze how the word functions in this particular sentence. A noun heads a noun phrase and may be "
             "modified by a determiner or adjective. An adjective describes a noun or serves as its complement. "
             "A verb heads a verb phrase and may follow an auxiliary. An adverb modifies a verb, adjective, "
             "adverb, or clause. Return exactly one complete JSON object with the field part_of_speech. "
             "Use the other category only if none of the four named classes applies. Output no explanation."},
            {"role": "user", "content": sentence},
        ],
        "format": {"type": "object", "properties": {
            "part_of_speech": {"type": "string", "enum": list(PARTS_OF_SPEECH)},
        }, "required": ["part_of_speech"], "additionalProperties": False},
        "options": {"temperature": 0, "num_predict": 512},
    }


def ask_local_model(payload):
    with closing(http.client.HTTPConnection("127.0.0.1", 11435, timeout=120)) as connection:
        wire_payload = {key: value for key, value in payload.items() if key != "operation"}
        connection.request("POST", "/api/chat", json.dumps(wire_payload).encode("utf-8"),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"本机 Ollama 返回 HTTP {response.status}。")
        message = json.load(response)["message"]["content"]
    field = "part_of_speech" if payload.get("operation") == "part_of_speech" else "answer"
    return json.loads(message)[field]


def choose_local(history, task_id, release_id, topic, *, ask_model=None, selected=None):
    if any(value is None or not str(value).strip() for value in (task_id, release_id)):
        raise ValueError("请选择班级任务 ID 和发布 ID。")
    if not isinstance(topic, dict):
        raise ValueError("题目需要包含题干和选项。")
    mode = get_topic_mode(topic)
    if mode == 32:
        raise ValueError("按序组词题需要使用组词选择流程。")
    if mode is not None and type(mode) is not int:
        raise ValueError(f"无法识别题型编号 {mode!r}。")
    stem = topic.get("stem")
    if not isinstance(stem, dict) or not isinstance(stem.get("content"), str) or not stem["content"].strip():
        raise ValueError("单选题需要题干文本。")
    multiple = selected is not None
    remark = stem.get("remark") or ""
    known_mode = mode in (0, 11, 22, 31)
    answer_num = topic.get("answer_num", 1 if known_mode else None)
    single_answer = (type(answer_num) is int and answer_num == 1) or answer_num == "1"
    if known_mode and answer_num is None:
        single_answer = True
    if not known_mode and not multiple and not single_answer:
        raise ValueError(f"题型 {mode!r} 未明确声明单选，无法确定答案格式。")
    if not multiple and (not isinstance(remark, str) or not single_answer):
        raise ValueError("此题需要多个答案，不能按单选题处理。")
    options = topic.get("options")
    if not isinstance(options, list) or len(options) < 2:
        raise ValueError("单选题需要至少两个选项。")
    choices = [option.get("content") if isinstance(option, dict) else None for option in options]
    if any(not isinstance(text, str) or not text.strip() for text in choices):
        raise ValueError("每个选项都需要显示文本。")
    if len({text.strip() for text in choices}) != len(choices):
        raise ValueError("选项文本重复，无法按内容区分。")

    rows = history.lookup(task_id, release_id, topic)
    correct = {row["answer"] for row in rows if row["result"] == "correct" and row["answer"] in choices}
    wrong = {row["answer"] for row in rows if row["result"] == "wrong" and row["answer"] in choices}
    if (not multiple and len(correct) > 1) or correct & wrong:
        raise ValueError("同一道单选题的历史判分冲突，请核对本地记录。")
    excluded = [text for text in choices if text in wrong]
    selected = set(selected or [])
    reusable = [text for text in choices if text in correct and text not in selected]
    if reusable:
        answer = reusable[0]
        return {"answer": answer, "index": choices.index(answer), "source": "history", "excluded": excluded}

    candidates = [text for text in choices if text not in wrong and text not in selected]
    if not candidates:
        raise ValueError("所有选项都有明确的错答记录，请核对本地题目和判分。")
    classification = None
    definition_keys = definition_option_keys(topic)
    if definition_keys is not None and not multiple and len(re.findall(r"\{[^{}]+\}", stem["content"])) == 1:
        classes = {
            text: _DEFINITION_CLASSES.get(key.split(".", 1)[0], "other")
            for text, key in zip(choices, definition_keys)
        }
        if len({classes[text] for text in candidates}) > 1:
            classification = (ask_model or ask_local_model)(_part_of_speech_payload(stem["content"]))
            if not isinstance(classification, str) or classification not in PARTS_OF_SPEECH:
                raise ValueError("模型未返回有效的句中词性，未选择或提交释义答案。")
            matching = [text for text in candidates if classes[text] == classification]
            if matching:
                candidates = matching
                print(f"    [句中词性] {classification}，匹配 {len(candidates)} 个未判错释义。")
                if len(candidates) == 1:
                    answer = candidates[0]
                    return {"answer": answer, "index": choices.index(answer), "source": "model", "excluded": excluded}
    question = {
        "topic_mode": mode,
        "question": stem["content"], "context": remark,
        "choices_in_display_order": choices,
        "previously_graded_wrong": excluded, "eligible_choices": candidates,
    }
    if classification is not None and candidates and all(classes[text] == classification for text in candidates):
        question["target_part_of_speech"] = classification
    if multiple:
        question["already_selected"] = [text for text in choices if text in selected]
    context_instruction = ""
    if mode == 11:
        context_instruction = (
            "The target word is enclosed in braces in the sentence. Identify its grammatical role "
            "and the sense it has in this sentence, using the Chinese context when available. "
            "Match that contextual sense and part of speech to the option. "
        )
    payload = {
        "model": "english-tutor:4b", "stream": False,
        "messages": [
            {"role": "system", "content": "You are an English tutor. Read the question in full. " + context_instruction +
             "Use the grammatical role and textual evidence to select the best eligible choice. "
             "Previously graded wrong choices are excluded. "
             "Return the exact option text in the answer field."},
            {"role": "user", "content": json.dumps(question, ensure_ascii=False)},
        ],
        "format": {
            "type": "object",
            "properties": {"answer": {"type": "string", "enum": candidates}},
            "required": ["answer"], "additionalProperties": False,
        },
        "options": {"temperature": 0, "num_predict": 256},
    }
    answer = (ask_model or ask_local_model)(payload)
    if answer not in candidates:
        raise ValueError("本机模型返回了已排除的答案或题目以外的内容。")
    return {"answer": answer, "index": choices.index(answer), "source": "model", "excluded": excluded}


def main():
    parser = argparse.ArgumentParser(description="用本机模型和指定班级任务的记录回答一道本地单选题。")
    parser.add_argument("question", type=Path, help="包含 topic_mode、stem 和 options 的 JSON 文件")
    parser.add_argument("--task", required=True, help="班级任务 ID")
    parser.add_argument("--release", required=True, help="发布 ID")
    parser.add_argument("--history", type=Path, default=DEFAULT_PATH, help="本地作答历史 SQLite 文件")
    args = parser.parse_args()
    try:
        topic = json.loads(args.question.read_text(encoding="utf-8-sig"))
        result = choose_local(TaskHistory(args.history), args.task, args.release, topic)
    except (OSError, http.client.HTTPException, sqlite3.Error, ValueError, RuntimeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
