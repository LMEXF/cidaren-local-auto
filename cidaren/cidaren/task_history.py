"""Local SQLite history of individual answers and their verification results."""

from collections import Counter
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3

if __package__:
    from .question_identity import describe_selection, get_topic_mode, question_identity, definition_option_key, definition_option_keys
else:
    from question_identity import describe_selection, get_topic_mode, question_identity, definition_option_key, definition_option_keys


DEFAULT_PATH = Path(os.environ.get("CIDAREN_HISTORY_FILE") or (Path(__file__).resolve().parents[1] / "task_history.sqlite3"))


def _displayed_options(topic):
    """Preserve display order and answer tags, omitting unrelated platform data."""
    options = []
    for option in topic.get("options") or []:
        shown = {}
        if isinstance(option, str):
            shown["content"] = option
        elif isinstance(option, dict):
            if isinstance(option.get("content"), str):
                shown["content"] = option["content"]
            if type(option.get("answer_tag")) in (str, int):
                shown["answer_tag"] = option["answer_tag"]
        options.append(shown)
    return options


def _submitted_answer(answer):
    if type(answer) in (str, int):
        return answer
    if isinstance(answer, (list, tuple)) and all(type(item) in (str, int) for item in answer):
        return list(answer)
    return None


def _used_displayed_tiles(submitted_json, options_json):
    """Check the exact CSV sent in this attempt against its own displayed tiles."""
    try:
        answer = json.loads(submitted_json)
        options = json.loads(options_json)
    except (TypeError, ValueError):
        return False
    if not isinstance(answer, str) or not answer or not isinstance(options, list):
        return False
    used = Counter(answer.split(","))
    available = Counter(option["content"] for option in options
                        if isinstance(option, dict) and isinstance(option.get("content"), str))
    return "" not in used and used <= available


def _task_ids(task_id, release_id):
    if task_id is None or not str(task_id).strip():
        raise ValueError("A task identifier is required for answer history.")
    return str(task_id), None if release_id is None else str(release_id)


class TaskHistory:
    def __init__(self, path=DEFAULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    release_id TEXT,
                    question_id TEXT NOT NULL,
                    displayed_options TEXT NOT NULL,
                    submitted_answer TEXT NOT NULL,
                    answer_text TEXT,
                    result INTEGER CHECK (result IN (0, 1)),
                    result_code TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
            if "result_code" not in columns:
                db.execute("ALTER TABLE attempts ADD COLUMN result_code TEXT")
            db.execute("""
                CREATE INDEX IF NOT EXISTS attempts_by_question
                ON attempts (task_id, release_id, question_id)
            """)

    @contextmanager
    def _database(self):
        # Each operation owns its connection and transaction, including across processes.
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            yield db

    def begin(self, task_id, release_id, topic, answer) -> int:
        """Insert a new attempt; repeated submissions of one answer get distinct IDs."""
        task_id, release_id = _task_ids(task_id, release_id)
        question = question_identity(topic)
        options = json.dumps(_displayed_options(topic), ensure_ascii=False)
        submitted = json.dumps(_submitted_answer(answer), ensure_ascii=False)
        description = describe_selection(topic, answer)
        with self._database() as db:
            cursor = db.execute("""
                INSERT INTO attempts
                    (task_id, release_id, question_id, displayed_options, submitted_answer, answer_text)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (task_id, release_id, question, options, submitted, description))
            return cursor.lastrowid

    def set_result(self, attempt_id, result) -> None:
        """Attach explicit verification to this attempt without changing its answer."""
        # The quiz service reports 1 for correct and 2 for wrong. Local exercises use 0 for wrong.
        verdict = {0: 0, 1: 1, 2: 0}.get(result) if type(result) is int else None
        raw = json.dumps(result, ensure_ascii=False)
        with self._database() as db:
            db.execute("UPDATE attempts SET result = COALESCE(?, result), result_code = ? WHERE id = ?",
                       (verdict, raw, attempt_id))

    def lookup(self, task_id, release_id, topic) -> list[dict]:
        """Group earlier attempts by answer text and result, most recent first.

        An unresolved selection has answer=None. It is kept for review and must be
        omitted when selecting examples for a model prompt.
        """
        task_id, release_id = _task_ids(task_id, release_id)
        question = question_identity(topic)
        definition_keys = definition_option_keys(topic)
        with self._database() as db:
            if get_topic_mode(topic) == 32:
                # Preserve each presentation's original pool when assessing what
                # was sent, even though distractors may vary across presentations.
                attempts = db.execute("""
                    SELECT answer_text, result, submitted_answer, displayed_options
                    FROM attempts
                    WHERE task_id = ? AND release_id IS ?
                      AND json_extract(question_id, '$.topic_mode') IN (32, '32')
                      AND json_remove(question_id, '$.options', '$.topic_mode') =
                          json_remove(?, '$.options', '$.topic_mode')
                    ORDER BY id DESC
                """, (task_id, release_id, question))
                groups = Counter()
                for answer, result, submitted, displayed in attempts:
                    if result == 0 and not _used_displayed_tiles(submitted, displayed):
                        result = None
                    groups[answer, result] += 1
                # Encounter order is the most recent attempt in each resulting group.
                rows = [(answer, result, count) for (answer, result), count in groups.items()]
            elif definition_keys is not None:
                # Re-read old signatures through the same strict normalization.
                # Keep every stored question, displayed option and grade unchanged.
                attempts = db.execute("""
                    SELECT question_id, answer_text, result
                    FROM attempts
                    WHERE task_id = ? AND release_id IS ?
                      AND json_extract(question_id, '$.topic_mode') IN (11, '11')
                      AND json_remove(question_id, '$.options', '$.topic_mode') =
                          json_remove(?, '$.options', '$.topic_mode')
                    ORDER BY id DESC
                """, (task_id, release_id, question))
                current_options = {key: option["content"] for key, option in zip(definition_keys, topic["options"])}
                groups = Counter()
                for old_question, answer, result in attempts:
                    previous = json.loads(old_question)
                    if question_identity(previous) != question:
                        continue
                    mapped = current_options.get(definition_option_key(answer))
                    groups[mapped, result] += 1
                rows = [(answer, result, count) for (answer, result), count in groups.items()]
            else:
                rows = db.execute("""
                    SELECT answer_text, result, COUNT(*)
                    FROM attempts
                    WHERE task_id = ? AND release_id IS ? AND question_id = ?
                    GROUP BY answer_text, result
                    ORDER BY MAX(id) DESC
                """, (task_id, release_id, question)).fetchall()
        statuses = {None: "unknown", 0: "wrong", 1: "correct"}
        return [
            {"answer": answer, "result": statuses[result], "count": count}
            for answer, result, count in rows
        ]
