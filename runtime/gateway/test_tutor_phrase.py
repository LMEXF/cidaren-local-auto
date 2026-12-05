"""Offline coverage of the legacy word-bank adapter."""

import copy
import json
import re
import unittest

from tutor_phrase import INSTRUCTION, QUESTION, prepare_phrase, render_phrase


def request(tiles, count, **params):
    options = "\n".join(f"{index}. {tile}" for index, tile in enumerate(tiles))
    prompt = f"{QUESTION}充分利用」\n空格数: {count}\n选项:\n{options}\n\n{INSTRUCTION}"
    return {"model": "english-tutor:4b", "messages": [{"role": "user", "content": prompt}], **params}


class LegacyPhraseTests(unittest.TestCase):
    def test_single_word_tiles_generate_only_a_constrained_phrase(self):
        tiles = ["of", "the", "make", "most", "C++"]
        payload = request(tiles, 4)
        plan = prepare_phrase(payload, "data_annotation")
        self.assertEqual(plan.choices, tuple(tiles))
        schema = payload["response_format"]["json_schema"]["schema"]
        self.assertEqual(list(schema["properties"]), ["phrase"])
        self.assertEqual(schema["required"], ["phrase"])
        self.assertFalse(schema["additionalProperties"])
        pattern = schema["properties"]["phrase"]["pattern"]
        self.assertIsNotNone(re.fullmatch(pattern, "make the most of"))
        self.assertIsNone(re.fullmatch(pattern, "make the most of. Here is an explanation"))
        self.assertIsNone(re.fullmatch(pattern, "CCCC the most of"))
        self.assertEqual(json.loads(payload["messages"][1]["content"]), {
            "Chinese expression": "充分利用", "number of entries": 4, "word bank": tiles,
        })
        self.assertEqual(payload["max_tokens"], 256)
        self.assertEqual(render_phrase(plan, '{"phrase":"make the most of"}'), "make,the,most,of")

    def test_multi_word_entries_use_only_a_fixed_size_word_array(self):
        tiles = ["look forward", "to", "seeing", "to"]
        payload = request(tiles, 3)
        plan = prepare_phrase(payload, "data_annotation")
        schema = payload["response_format"]["json_schema"]["schema"]
        self.assertEqual(list(schema["properties"]), ["words"])
        self.assertEqual(schema["required"], ["words"])
        self.assertFalse(schema["additionalProperties"])
        words = schema["properties"]["words"]
        self.assertEqual((words["minItems"], words["maxItems"]), (3, 3))
        self.assertEqual(words["items"]["enum"], ["look forward", "to", "seeing"])
        self.assertEqual(json.loads(payload["messages"][1]["content"])["word bank"], tiles)
        self.assertEqual(render_phrase(plan, '{"words":["look forward","to","seeing"]}'),
                         "look forward,to,seeing")

    def test_legacy_examples_keep_existing_low_token_limit_and_cap_high_limits(self):
        cases = [
            (["make", "use", "of"], 3, 32, 32),
            (["a"*100, "b", "c"], 3, 900, 388),
            (["a"*2100], 1, 4096, 2048),
        ]
        for tiles, count, incoming, expected in cases:
            with self.subTest(incoming=incoming):
                payload = request(tiles, count, max_tokens=incoming)
                prepare_phrase(payload, "data_annotation")
                self.assertEqual(payload["max_tokens"], expected)

    def test_structured_or_untagged_request_passes_through_unchanged(self):
        for tag, extras in [("data_annotation", {"response_format": {"type": "json_object"}}), ("", {})]:
            with self.subTest(tag=tag):
                payload = request(["make", "use"], 2, max_tokens=4096, **extras)
                original = copy.deepcopy(payload)
                self.assertIsNone(prepare_phrase(payload, tag))
                self.assertEqual(payload, original)

    def test_render_accepts_old_fields_and_rejects_unavailable_copies(self):
        plan = prepare_phrase(request(["face", "to", "face"], 3), "data_annotation")
        for old in [{"translation": "face to face"}, {"meaning": "directly", "phrase": "face to face"}]:
            self.assertEqual(render_phrase(plan, json.dumps(old)), "face,to,face")
        for bad in [{"phrase": "face face face"}, {"words": ["face", "to", "to"]}]:
            with self.assertRaises(ValueError):
                render_phrase(plan, json.dumps(bad))
