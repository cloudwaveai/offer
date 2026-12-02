import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jd_evidence import extract, consolidate, matches, sanitize, read_jsonl


class JdEvidenceTest(unittest.TestCase):
    def test_unicode_line_separator_inside_jd_does_not_split_json_record(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            entry=self.entry('职责\u2028有元保经验优先')
            path=folder/'job-responses.jsonl'
            path.write_text(json.dumps(entry,ensure_ascii=False)+'\n',encoding='utf-8')
            self.assertEqual(len(list(read_jsonl(path))),1)
            result=consolidate(folder)
            self.assertEqual(result['unique_jds_reviewed'],1)
            self.assertEqual(result['matched_jobs'],1)

    def entry(self, jd, company='测试企业', code=0):
        return {'at': 1793088000, 'path': '/wapi/zpgeek/job/detail.json', 'data': {
            'code': code, 'zpData': {'jobInfo': {'encryptId': 'job-1', 'jobName': '投放优化师',
            'postDescription': jd}, 'brandComInfo': {'brandName': company},
            'securityId': 'not-for-export', 'bossInfo': {'name': 'not-for-export'}}}}

    def test_only_jd_text_is_evidence(self):
        result = extract(self.entry('熟悉广告投放', '半糖元保科技'))
        self.assertEqual(result['matches'], [])
        result = extract(self.entry('加分项\n有元保、水滴、众安、半糖等同赛道保险投放经验'))
        self.assertEqual({hit['keyword'] for hit in result['matches']}, {'半糖', '元保'})
        self.assertNotIn('not-for-export', json.dumps(result))

    def test_overlapping_keywords_and_failed_response(self):
        self.assertEqual({hit['keyword'] for hit in matches('半糖去冰及环平')}, {'半糖', '半糖去冰', '环平'})
        self.assertIsNone(extract(self.entry('元保', code=37)))

    def test_saved_response_drops_session_and_recruiter_data(self):
        cleaned = sanitize(self.entry('半糖'))
        self.assertNotIn('not-for-export', json.dumps(cleaned))
        self.assertEqual(extract(cleaned)['matches'][0]['keyword'], '半糖')

    def test_duplicate_job_is_one_record_and_csv_has_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            entries = [self.entry('无关键词'), self.entry('有半糖经验优先')]
            (path / 'job-responses.jsonl').write_text('\n'.join(json.dumps(x) for x in entries), encoding='utf-8')
            result = consolidate(path)
            self.assertEqual(result['unique_jds_reviewed'], 1)
            self.assertEqual(result['matched_jobs'], 1)
            self.assertTrue((path / 'jd-matches.csv').read_bytes().startswith(b'\xef\xbb\xbf'))

    def test_relevant_scope_excludes_network_engineer_even_if_keyword_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            entries = [self.entry('有半糖经验优先'), self.entry('元保项目')]
            entries[1]['data']['zpData']['jobInfo'].update(encryptId='network-2', jobName='网络工程师')
            (path / 'job-responses.jsonl').write_text('\n'.join(json.dumps(x) for x in entries), encoding='utf-8')
            self.assertEqual(consolidate(path)['unique_jds_reviewed'], 2)
            result = consolidate(path, relevant_only=True)
            self.assertEqual(result['unique_jds_reviewed'], 1)
            self.assertEqual(result['matched_jobs'], 1)


if __name__ == '__main__': unittest.main()
