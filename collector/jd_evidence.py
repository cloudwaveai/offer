"""离线整理被动取得的岗位详情，仅匹配 JD 正文；不访问 BOSS 或云端。"""
import argparse
import csv
from contextlib import closing
from datetime import datetime
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import unicodedata
from zoneinfo import ZoneInfo

KEYWORDS = ('半糖', '半糖去冰', '环平', '元保')


def read_jsonl(path):
    """NDJSON records end at LF; U+2028 inside a JD is valid JSON string content."""
    with Path(path).open(encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def sanitize(entry):
    """留存岗位证据，去掉账号、招聘者身份、会话标识和请求校验参数。"""
    data = entry.get('data', {})
    payload = data.get('zpData') or {}
    if entry.get('path') == '/wapi/zpgeek/job/detail.json':
        job_keys = ('encryptId', 'jobName', 'locationName', 'salaryDesc', 'postDescription', 'jobStatusDesc')
        job = payload.get('jobInfo') or {}
        brand = payload.get('brandComInfo') or {}
        cleaned = {'jobInfo': {key: job.get(key) for key in job_keys},
                   'brandComInfo': {key: brand.get(key) for key in ('brandName', 'companyName')}}
    elif entry.get('path') == '/wapi/zpgeek/search/joblist.json':
        cleaned = {key: payload.get(key) for key in ('hasMore', 'totalCount', 'resCount', 'filterString')}
        cleaned['jobList'] = [{key: job.get(key) for key in
            ('encryptJobId', 'jobName', 'brandName', 'cityName', 'salaryDesc')}
            for job in payload.get('jobList', [])]
    else:
        return None
    return {'at': entry['at'], 'path': entry['path'], 'data': {'code': data.get('code'), 'zpData': cleaned}}


def matches(text):
    normalized = unicodedata.normalize('NFKC', text or '')
    found = []
    for keyword in KEYWORDS:
        offset = 0
        while (at := normalized.find(keyword, offset)) >= 0:
            start = max(0, normalized.rfind('\n', 0, at) + 1)
            end = normalized.find('\n', at)
            snippet = normalized[start:end if end >= 0 else len(normalized)].strip()
            found.append({'keyword': keyword, 'offset': at, 'quote': snippet})
            offset = at + len(keyword)
    return found


def extract(entry):
    if entry.get('path') != '/wapi/zpgeek/job/detail.json': return None
    data = entry.get('data', {})
    if data.get('code') not in (0, '0'): return None
    payload = data.get('zpData') or {}
    job = payload.get('jobInfo') or {}
    brand = payload.get('brandComInfo') or {}
    job_id, jd = job.get('encryptId'), job.get('postDescription')
    if not job_id or not isinstance(jd, str): return None
    return {'job_id': job_id, 'job_title': job.get('jobName', ''),
            'company': brand.get('brandName', ''),
            'company_full_name': brand.get('companyName', ''),
            'city': job.get('locationName', ''), 'salary': job.get('salaryDesc', ''),
            'url': f'https://www.zhipin.com/job_detail/{job_id}.html',
            'captured_at': datetime.fromtimestamp(entry['at'], ZoneInfo('Asia/Shanghai')).isoformat(),
            'jd': jd, 'matches': matches(jd),
            'jd_sha256': hashlib.sha256(jd.encode('utf-8')).hexdigest()}


def consolidate(folder, relevant_only=False):
    folder = Path(folder)
    records = {}; searches = []
    path = folder / 'job-responses.jsonl'
    if path.exists():
        for entry in read_jsonl(path):
            record = extract(entry)
            if record and (not relevant_only or re.search('信息流|投放|运营|优化师', record['job_title'])):
                records[record['job_id']] = record
            if entry.get('path') == '/wapi/zpgeek/search/joblist.json':
                data = entry.get('data', {}).get('zpData') or {}
                searches.append({'at': entry['at'], 'returned': len(data.get('jobList', [])),
                                 'has_more': data.get('hasMore'), 'total_count': data.get('totalCount'),
                                 'filter': data.get('filterString', '')})
    with closing(sqlite3.connect(folder / 'jd-evidence.sqlite3')) as database, database:
        database.execute('CREATE TABLE IF NOT EXISTS job (job_id TEXT PRIMARY KEY, record TEXT NOT NULL)')
        # This is a derived export; keep SQLite in sync with the selected JSON/CSV scope.
        database.execute('DELETE FROM job')
        for job_id, record in records.items():
            database.execute('INSERT INTO job VALUES (?,?) ON CONFLICT(job_id) DO UPDATE SET record=excluded.record',
                             (job_id, json.dumps(record, ensure_ascii=False)))
    jobs = list(records.values()); hits = [job for job in jobs if job['matches']]
    summary = {'keywords': KEYWORDS, 'relevant_roles_only': relevant_only,
               'unique_jds_reviewed': len(jobs), 'matched_jobs': len(hits),
               'search_pages_observed': searches, 'jobs': jobs}
    (folder / 'evidence.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    with (folder / 'jd-matches.csv').open('w', encoding='utf-8-sig', newline='') as output:
        writer = csv.writer(output)
        writer.writerow(['公司', '岗位', '城市', '命中关键词', 'JD原文片段', '链接', '采集时间'])
        for job in hits:
            writer.writerow([job['company'], job['job_title'], job['city'],
                '、'.join(dict.fromkeys(x['keyword'] for x in job['matches'])),
                '\n'.join(dict.fromkeys(x['quote'] for x in job['matches'])), job['url'], job['captured_at']])
    return summary


if __name__ == '__main__':
    import sys
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser()
    parser.add_argument('folder')
    parser.add_argument('--relevant-only', action='store_true')
    args = parser.parse_args()
    result = consolidate(args.folder, args.relevant_only)
    print(json.dumps({'reviewed': result['unique_jds_reviewed'], 'matches': result['matched_jobs']}, ensure_ascii=False))
