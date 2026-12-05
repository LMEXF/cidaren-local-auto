"""Do not reopen answering when every word is already mastered."""

import unittest
from unittest.mock import Mock, patch

from cidaren import a


class CompletedClassTaskTests(unittest.TestCase):
    def client(self, score):
        client = Mock(spec_set=["task_info", "chose_word_list", "submit_chose_word", "signin"])
        client.task_info.return_value = {"data": {"task_name": "Offline sample"}}
        client.chose_word_list.return_value = {"data": {"word_list": [
            {"word": "sample", "score": score, "course_id": "course", "list_id": "list"},
        ]}}
        client.signin.return_value = {"data": {}}
        return client

    def test_completed_words_skip_selection_and_start_answer(self):
        client = self.client(10)
        with patch.object(a, "run_quiz") as quiz, patch.object(a, "_sleep"), patch("builtins.print"):
            a.run_full(client, task_id=11, release_id=22)
        client.submit_chose_word.assert_not_called()
        quiz.assert_not_called()
        client.signin.assert_called_once()

    def test_unfinished_word_still_selects_and_opens_the_same_task(self):
        client = self.client(9)
        with patch.object(a, "run_quiz") as quiz, patch.object(a, "_sleep"), patch("builtins.print"):
            a.run_full(client, task_id=11, release_id=22)
        client.submit_chose_word.assert_called_once_with(11, {"course:list": ["sample"]})
        quiz.assert_called_once_with(client, 11, 22)
