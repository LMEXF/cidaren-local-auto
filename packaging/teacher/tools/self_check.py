"""Run offline checks without contacting the classroom platform."""
import importlib
import sys
import unittest

MODULES = (
    'test_request_backpressure', 'test_platform_transport', 'test_web_recovery',
    'test_definition_pos', 'test_definition_history', 'test_phrase_review_batches',
    'test_class_completed_task', 'test_phrase_candidate_review', 'test_phrase_output_bounds',
    'test_model_recovery', 'test_phrase_submission', 'test_phrase_submission_history',
    'test_phrase_natural', 'test_phrase_history_pools', 'test_phrase_placeholders',
    'test_topic_modes', 'test_task_history', 'test_local_choice', 'test_phrase_history',
    'test_phrase_model_recovery', 'test_class_history', 'test_class_task_memory', 'test_class_transport',
)


def run_checks(root):
    for name in ('flask', 'requests', 'certifi', 'waitress', 'ssl', 'sqlite3', 'markupsafe', 'charset_normalizer'):
        importlib.import_module(name)
    suite = unittest.TestSuite()
    suite.addTests(unittest.defaultTestLoader.loadTestsFromNames(['cidaren.' + name for name in MODULES]))
    suite.addTests(unittest.defaultTestLoader.discover(str(root / 'tests' / 'gateway'), pattern='test_*.py'))
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=0, buffer=True).run(suite)
    if not result.wasSuccessful():
        raise RuntimeError('离线自检未通过，请查看以上检查结果。')
    print(f'离线程序自检通过：{result.testsRun} 项，无需登录词达人。', flush=True)
