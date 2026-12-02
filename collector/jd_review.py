"""Bounded, visible CDP JD review. No API requests, login, navigation or page JS."""
import argparse
import asyncio
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(os.environ.get('LOCALAPPDATA', '.')) / 'OfferJd'



def browser_pid():
    script = r'''
$ErrorActionPreference='Stop'
$listeners=@(Get-NetTCPConnection -LocalPort 9223 -State Listen)
if (!$listeners.Count) { throw 'Existing Chrome on port 9223 is required' }
$expected=[IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'OfferJd\browser'))
foreach ($listener in $listeners) {
 if ($listener.LocalAddress -notin @('127.0.0.1','::1')) { throw 'Non-local debugger' }
 $process=Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
 $pattern='--user-data-dir="?'+[regex]::Escape($expected)+'(?=["\s]|$)'
 if ($process.Name -ne 'chrome.exe' -or $process.CommandLine -notmatch $pattern) {
  throw 'Unexpected browser profile'
 }
}
$listeners[0].OwningProcess
'''
    completed = subprocess.run(['powershell', '-NoProfile', '-Command', script],
                               capture_output=True, text=True, check=True)
    return int(completed.stdout.strip())



def write_json(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)



def export(folder, records):
    jobs = list(records.values())
    write_json(folder / 'reviewed.json', jobs)
    for name, selected in [('reviewed.csv', jobs), ('matches.csv', [r for r in jobs if r['matches']])]:
        with (folder / name).open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['公司', '岗位', '城市', '命中词', 'JD原文片段', '链接', '核对时间', '正文'])
            for r in selected:
                writer.writerow([r['company'], r['job_title'], r['city'],
                    '、'.join(dict.fromkeys(m['keyword'] for m in r['matches'])),
                    '\n'.join(dict.fromkeys(m['quote'] for m in r['matches'])),
                    r['url'], r['captured_at'], r['jd']])


def excluded_ids(paths):
    result = set()
    for path in paths:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        rows = value['jobs'] if isinstance(value, dict) else value
        if not isinstance(rows, list):
            raise ValueError(f'Invalid reviewed source: {path}')
        for row in rows:
            if not isinstance(row, dict) or not row.get('job_id') or not row.get('jd'):
                raise ValueError(f'Incomplete JD in reviewed source: {path}')
            result.add(row['job_id'])
    return result


async def review(args, status, records):
    from jd_walk import run
    return await run(args, status, records, export, write_json, browser_pid)


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'jd-review')
    parser.add_argument('--max-jobs', type=int, default=5, choices=range(1, 11))
    parser.add_argument('--max-scrolls', type=int, default=20, choices=range(0, 1001))
    parser.add_argument('--exclude-reviewed', type=Path, action='append', default=[],
                        help='Previously reviewed JSON datasets to skip without counting toward this target')
    parser.add_argument('--target-total', type=int, choices=range(1, 201),
                        help='Explicit cumulative target, including previously saved jobs; batches of 20')
    parser.add_argument('--target-id', help='Explicit existing CDP page id when more than one BOSS tab is open')
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    ROOT.mkdir(parents=True, exist_ok=True)
    lock = ROOT / 'jd-review.lock'
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        parser.exit(1, 'Another review may be running; inspect jd-review.lock before restarting.\n')
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    status = {'started_at': time.time(), 'new_reviewed': 0, 'clicks': 0, 'scrolls': 0,
              'reason': '', 'max_jobs': args.max_jobs, 'max_scrolls': args.max_scrolls}
    records = {}
    exit_code = 0
    cooldown = ROOT / 'jd-review-last-finished.json'
    try:
        args.excluded_ids = excluded_ids(args.exclude_reviewed)
        status.update(excluded_prior_jobs=len(args.excluded_ids),
                      exclusion_sources=[str(p.resolve()) for p in args.exclude_reviewed])
        previous = args.output / 'reviewed.json'
        if previous.exists():
            records = {r['job_id']: r for r in json.loads(previous.read_text(encoding='utf-8'))}
        if args.target_total:
            args.max_jobs = max(0, args.target_total - len(records))
            status.update(target_total=args.target_total, max_jobs=args.max_jobs)
        status.update(total_reviewed=len(records), matched_jobs=sum(bool(r['matches']) for r in records.values()))
        if cooldown.exists() and time.time() - json.loads(cooldown.read_text())['at'] < 180:
            raise RuntimeError('batch_cooldown_180_seconds')
        if args.max_jobs:
            asyncio.run(review(args, status, records))
        else:
            status['reason'] = 'target_reached'
    except KeyboardInterrupt:
        status['reason'] = 'user_interrupt'
        exit_code = 130
    except Exception as error:
        status['reason'] = str(error) or type(error).__name__
        status['error_type'] = type(error).__name__
        if getattr(error, 'method', None):
            status['failed_command'] = error.method
            status['command_timeout_seconds'] = error.timeout
        exit_code = 1
    finally:
        status.update(finished_at=time.time(), total_reviewed=len(records),
                      matched_jobs=sum(bool(r['matches']) for r in records.values()), phase='finished')
        # Never replace an older export with an empty one if startup failed before loading it.
        if records:
            export(args.output, records)
        write_json(args.output / 'status.json', status)
        with (args.output / 'batches.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(status, ensure_ascii=False) + '\n')
        if status['new_reviewed'] or status['clicks'] or status['scrolls']:
            write_json(cooldown, {'at': time.time()})
        lock.unlink(missing_ok=True)
        print(json.dumps(status, ensure_ascii=False), flush=True)
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
