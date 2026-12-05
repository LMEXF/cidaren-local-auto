"""Run with python -m cidaren.test_local_choice_rounds to test the installed local model."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .local_choice import choose_local
from .task_history import TaskHistory


# Put the answer key outside the topic sent to the model.
QUESTIONS = [
    ("guest", "Choose the correct form for formal written English: The chair asked ___ of the two guests the host thought had arrived first.",
     ["whom", "whose", "who", "whomever"], "who"),
    ("award", "In formal written English: The award should go to ___ the panel believes will best represent the team.",
     ["whomever", "whoever", "whom", "whose"], "whoever"),
    ("consultant", "Choose the form for formal written English: The consultant, not the two technicians who had supplied the figures, ___ responsible for today's estimate.",
     ["are", "have been", "is", "were being"], "is"),
    ("hearing", "Choose the grammatical completion: Not until the last of the witnesses had left ___ the hearing.",
     ["the chair did adjourn", "did the chair adjourn", "had the chair adjourn", "the chair has adjourned"], "did the chair adjourn"),
    ("admission", "A note says: Nobody who signed both the red form and the blue form was admitted. Inez signed only the red form. Which follows from the note?",
     ["Inez must have been admitted.", "Inez must have been refused.", "The note alone does not determine whether Inez was admitted."],
     "The note alone does not determine whether Inez was admitted."),
    ("candidate", "Choose the pronoun for formal written English: He invited the only candidate ___ the judges conceded had satisfied all the requirements.",
     ["whom", "who", "whose", "which of"], "who"),
]


def topic_for(stem, options):
    return {"topic_mode": 11, "stem": {"content": stem, "remark": ""},
            "options": [{"content": text, "answer_tag": i} for i, text in enumerate(options)]}


def check_rounds(path):
    history = TaskHistory(path)
    mistakes = []
    for name, stem, options, gold in QUESTIONS:
        topic = topic_for(stem, options)
        first = choose_local(history, "class-A", "release-1", topic)
        assert first["source"] == "model" and not first["excluded"]
        entry = history.begin("class-A", "release-1", topic, first["index"])
        history.set_result(entry, int(first["answer"] == gold))
        if first["answer"] != gold:
            mistakes.append((name, stem, options, gold, first))
    if not mistakes:
        raise SystemExit("首轮全部答对，本次没有可用于验证第二轮的错题。")

    # Reopen the persisted history, then present only first-round mistakes.
    history = TaskHistory(path)
    corrected = 0
    for name, stem, options, gold, first in mistakes:
        shuffled = options[1:] + options[:1]
        topic = topic_for(stem, shuffled)
        # Deliberately contradictory feedback in a separate synthetic task.
        foreign = history.begin("class-B", "release-1", topic, shuffled.index(gold))
        history.set_result(foreign, 0)
        second = choose_local(history, "class-A", "release-1", topic)
        assert second["source"] == "model"
        assert shuffled.index(first["answer"]) != first["index"]
        assert second["excluded"] == [first["answer"]]
        assert second["answer"] != first["answer"] and shuffled[second["index"]] == second["answer"]
        entry = history.begin("class-A", "release-1", topic, second["index"])
        history.set_result(entry, int(second["answer"] == gold))
        other = choose_local(history, "class-B", "release-1", topic)
        assert other["source"] == "model" and other["excluded"] == [gold] and other["answer"] != gold
        corrected += second["answer"] == gold
        print(json.dumps({"question": name, "round1": first["answer"], "first_position": first["index"] + 1,
                          "old_answer_position_in_round2": shuffled.index(first["answer"]) + 1,
                          "round2": second["answer"], "gold": gold, "other_task_excluded": other["excluded"]},
                         ensure_ascii=False), flush=True)
    print(json.dumps({"round1_total": len(QUESTIONS), "round2_mistakes_only": len(mistakes),
                      "avoided_previous_wrong": len(mistakes), "corrected": corrected,
                      "task_isolation_checks": len(mistakes)}))


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        check_rounds(Path(directory) / "history.sqlite3")
