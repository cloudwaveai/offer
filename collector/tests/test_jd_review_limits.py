import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jd_review
from jd_evidence import extract


class ResumeLimitsTest(unittest.TestCase):
    def test_prior_datasets_supply_only_exclusions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / 'first.json', root / 'second.json'
            first.write_text(json.dumps([{'job_id':'old', 'jd':'previous JD'}]), encoding='utf-8')
            second.write_text(json.dumps({'jobs':[{'job_id':'old','jd':'previous JD'},
                                                  {'job_id':'other','jd':'other JD'}]}), encoding='utf-8')
            self.assertEqual(jd_review.excluded_ids([first, second]), {'old','other'})

    def run_case(self, count, fail=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / 'out'
            folder.mkdir()
            rows = [extract({'at': 1793088000, 'path': '/wapi/zpgeek/job/detail.json', 'data': {
                'code': 0, 'zpData': {'jobInfo': {'encryptId': str(i), 'jobName': '投放',
                'postDescription': '广告经验'}, 'brandComInfo': {'brandName': '测试企业'}}}})
                for i in range(count)]
            (folder / 'reviewed.json').write_text(json.dumps(rows), encoding='utf-8')
            runner = AsyncMock(side_effect=RuntimeError('risk_notice') if fail else None)
            with patch.object(jd_review, 'ROOT', root), patch.object(jd_review, 'review', runner), \
                    patch.object(sys, 'argv', ['jd_review.py', '--output', str(folder), '--target-total', '200']), \
                    patch.object(jd_review.sys, 'stdout'):
                code = jd_review.main()
            saved = json.loads((folder / 'reviewed.json').read_text(encoding='utf-8'))
            status = json.loads((folder / 'status.json').read_text(encoding='utf-8'))
            self.assertFalse((root / 'jd-review.lock').exists())
            return code, runner, saved, status

    def test_resume_five_only_requests_195(self):
        code, runner, saved, status = self.run_case(5)
        self.assertEqual(code, 0)
        self.assertEqual(runner.call_args.args[0].max_jobs, 195)
        self.assertEqual(len(saved), 5)

    def test_completed_target_never_attaches_browser(self):
        code, runner, saved, status = self.run_case(200)
        runner.assert_not_called()
        self.assertEqual(status['reason'], 'target_reached')
        self.assertEqual(len(saved), 200)

    def test_failure_keeps_existing_results_and_count(self):
        code, runner, saved, status = self.run_case(5, fail=True)
        self.assertEqual(code, 1)
        self.assertEqual(status['reason'], 'risk_notice')
        self.assertEqual(status['total_reviewed'], 5)
        self.assertEqual(len(saved), 5)


if __name__ == '__main__':
    unittest.main()
