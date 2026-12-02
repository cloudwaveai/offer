"""Jobseeker adaptation of the existing SafeSession visible-card walk."""
import asyncio
import json
import os
from pathlib import Path
import random
import re
import time
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import httpx

from crawler.safe_session import SafeSession
from jd_evidence import extract, sanitize, read_jsonl
from jd_review_page import cards, detail_record, page_risk, scope
from jd_window import ensure_background_window

DETAIL = '/wapi/zpgeek/job/detail.json'
LIST = '/wapi/zpgeek/search/joblist.json'


class ReadUnavailable(RuntimeError):
    pass


class JobSession(SafeSession):
    """Reuse original connection, routing, DOM lookup, click and wheel implementations."""
    def __init__(self, target_id, url, folder):
        super().__init__(target_id, lambda url: urlsplit(url).path in (DETAIL, LIST),
                         self.receive, endpoint='http://127.0.0.1:9223')
        self.folder = folder
        self.url = url
        self.stopped = ''
        self.details = {}
        self.received_at = {}
        response_file = folder / 'job-responses.jsonl'
        if response_file.exists():
            for entry in read_jsonl(response_file):
                record = extract(entry)
                if record:
                    self.details[record['job_id']] = record

    def receive(self, url, body):
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            self.stopped = 'job_response_unreadable'
            return
        if data.get('code') not in (0, '0'):
            self.stopped = 'job_response_non_success'
            return
        entry = sanitize({'at': time.time(), 'path': urlsplit(url).path, 'data': data})
        if entry:
            with (self.folder / 'job-responses.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + '\n')
            record = extract(entry)
            if record:
                self.details[record['job_id']] = record
                self.received_at[record['job_id']] = time.time()

    def _fail_pending(self, error):
        self.stopped = 'cdp_connection_failed: ' + type(error).__name__
        super()._fail_pending(error)

    def _dispatch_event(self, event):
        if event.get('sessionId') not in (None, self._session_id):
            return
        method, params = event.get('method'), event.get('params', {})
        if method == 'Page.frameNavigated' and not params.get('frame', {}).get('parentId'):
            self.url = params.get('frame', {}).get('url', self.url)
        elif method == 'Page.navigatedWithinDocument':
            self.url = params.get('url', self.url)
        elif method == 'Network.responseReceived':
            response = params.get('response', {})
            if urlsplit(response.get('url', '')).path in (DETAIL, LIST) and response.get('status') in (401,403,429):
                self.stopped = 'job_access_rejected'
        super()._dispatch_event(event)

    async def document(self):
        if not await self._refresh_doc():
            raise ReadUnavailable('DOM document not ready')
        html = await self._node_html(self._doc_root)
        if not html:
            raise ReadUnavailable('DOM HTML not ready')
        return BeautifulSoup(html, 'html.parser')

    async def visible_cards(self, soup, viewport):
        # Original browser._safe_card_centers: enumerate fresh nodes, get current
        # coordinates and identity, discard them after each scroll/re-render.
        by_id = {c['job_id']: c for c in cards(soup)}
        result = []
        for node in await self._search_nodes('.job-list-container .job-info'):
            center = await self._box_center(node)
            if not center or not (180 < center['y'] < viewport['height'] - 50):
                continue
            html = await self._node_html(node)
            link = re.search(r'href="/job_detail/([A-Za-z0-9_~-]+)\.html"', html or '')
            card = by_id.get(link[1]) if link else None
            if card:
                result.append({**card, 'center': center})
        return sorted(result, key=lambda c: c['center']['y'])

    async def nearest_unread(self, soup, viewport, done):
        """Original scroll_to_visible strategy: use the nearest unread node, including above us."""
        by_id = {c['job_id']:c for c in cards(soup) if c['job_id'] not in done}
        best = None
        for node in await self._search_nodes('.job-list-container .job-info'):
            html = await self._node_html(node)
            link = re.search(r'href="/job_detail/([A-Za-z0-9_~-]+)\.html"',html or '')
            if not link or link[1] not in by_id:
                continue
            center = await self._box_center(node)
            if not center or not 0 < center['x'] < viewport['width']:
                continue
            distance = max(180-center['y'], center['y']-(viewport['height']-50), 0)
            if best is None or distance < best['distance']:
                best = {**by_id[link[1]],'center':center,'distance':distance}
        return best

    async def page_scroll(self, downward=True):
        """A targeted native PageDown/PageUp, never a system keyboard or focus change."""
        key, code = ('PageDown',34) if downward else ('PageUp',33)
        for kind in ('keyDown','keyUp'):
            await self._session_cmd('Input.dispatchKeyEvent', {'type':kind,'key':key,'code':key,
                'windowsVirtualKeyCode':code,'nativeVirtualKeyCode':code})

    async def loaded_frontier_distance(self, viewport):
        """Distance to the final loaded card, so a long read section isn't mistaken for the end."""
        nodes = await self._search_nodes('.job-list-container .job-info')
        if not nodes:
            return None
        center = await self._box_center(nodes[-1])
        if not center:
            return None
        return max(0, center['y'] - (viewport['height'] - 50))


async def run(args, status, records, export, write_json, validate_browser):
    root = Path(os.environ['LOCALAPPDATA']) / 'OfferJd'
    pid = validate_browser()
    ensure_background_window(pid)
    with httpx.Client(trust_env=False, timeout=5) as client:
        targets = client.get('http://127.0.0.1:9223/json/list').json()
    pages = [p for p in targets if p['type'] == 'page' and urlsplit(p['url']).hostname == 'www.zhipin.com']
    if args.target_id:
        pages = [p for p in pages if p['id'] == args.target_id]
    if len(pages) != 1 or urlsplit(pages[0]['url']).path != '/web/geek/jobs':
        raise RuntimeError('exactly_one_existing_job_list_required')
    baseline_url = pages[0]['url']
    started = time.monotonic()
    baseline_scope = None
    empty_rounds = 0
    read_failures = 0
    wheel_x = None
    deferred = {}
    no_response_streak = 0
    previous_scroll_target = None
    previous_frontier_distance = None
    last_window_check = 0
    excluded = set(getattr(args, 'excluded_ids', ()))
    encountered_excluded = set()

    def progress(phase):
        status.update(phase=phase, total_reviewed=len(records),
                      matched_jobs=sum(bool(r['matches']) for r in records.values()),
                      heartbeat_at=time.time())
        write_json(args.output / 'status.json', status)

    async with JobSession(pages[0]['id'], baseline_url, args.output) as session:
        def check():
            nonlocal last_window_check
            if (root / 'STOP_JD_REVIEW').exists():
                raise RuntimeError('user_stop_file')
            if session.target_gone or session.stopped:
                raise RuntimeError(session.target_gone_reason or session.stopped)
            if time.monotonic() - started > (10800 if args.target_total else 900):
                raise RuntimeError('session_time_limit')
            if session.url != baseline_url:
                raise RuntimeError('page_or_filters_changed')
            if time.monotonic()-last_window_check > 5:
                ensure_background_window(pid)
                last_window_check = time.monotonic()

        async def pause(seconds):
            end = time.monotonic() + seconds
            while (remaining := end - time.monotonic()) > 0:
                check()
                await asyncio.sleep(min(1, remaining))

        async def page():
            check()
            soup = await session.document()
            reason = page_risk(soup, session.url)
            if reason:
                raise RuntimeError(reason)
            if baseline_scope is not None and scope(soup) != baseline_scope:
                raise RuntimeError('intent_or_filters_changed')
            return soup

        async def scroll(amount, use_key=False):
            if status['scrolls'] >= args.max_scrolls:
                raise RuntimeError('scroll_limit')
            check()
            progress('scrolling')
            viewport = await session.viewport_size()
            if use_key:
                await session.page_scroll(amount > 0)
            else:
                await session.wheel_scroll(wheel_x, min(viewport['height'] - 100, 500), amount)
            status['scrolls'] += 1
            # Just like the original virtual-list loop: inspect the next rendered
            # cards, tolerate temporary empty rounds, do not classify a missing ack
            # as a site rejection or replay the previous click.
            await pause(random.uniform(2.0, 3.5))

        while status['new_reviewed'] < args.max_jobs:
            try:
                soup = await page()
                if baseline_scope is None:
                    baseline_scope = scope(soup)
                    status.update(url=baseline_url, scope=baseline_scope,
                                  engine='crawler.safe_session.SafeSession')
                viewport = await session.viewport_size()
                visible = await session.visible_cards(soup, viewport)
                loaded_ids = {c['job_id'] for c in cards(soup)}
                encountered_excluded.update(loaded_ids & excluded)
                status.update(loaded_unique_jobs=len(loaded_ids),
                              skipped_prior_jobs=len(encountered_excluded))
                read_failures = 0
            except ReadUnavailable:
                read_failures += 1
                if read_failures >= 3:
                    raise
                progress('waiting_for_dom')
                await pause(random.uniform(1.0, 2.0))
                continue
            if visible:
                wheel_x = visible[0]['center']['x']
            if wheel_x is None:
                raise RuntimeError('visible_job_column_unavailable')
            candidate = next((c for c in visible if c['job_id'] not in records
                              and c['job_id'] not in deferred and c['job_id'] not in excluded), None)
            if candidate is None:
                empty_rounds += 1
                status['empty_scroll_rounds'] = empty_rounds
                target = await session.nearest_unread(soup,viewport,set(records)|set(deferred)|excluded)
                if target:
                    wheel_x = target['center']['x']
                    direction = -1 if target['center']['y'] <= 180 else 1
                    status['scroll_target'] = {k:target[k] for k in ('job_id','job_title')}
                    if (previous_scroll_target and previous_scroll_target[0] == target['job_id']
                            and target['distance'] < previous_scroll_target[1]-5):
                        empty_rounds = 1  # Real progress towards an offscreen target is not an empty loop.
                    previous_scroll_target = (target['job_id'],target['distance'])
                else:
                    direction = 1
                    status.pop('scroll_target',None)
                    previous_scroll_target = None
                    distance = await session.loaded_frontier_distance(viewport)
                    status['loaded_frontier_distance'] = distance
                    if (distance is not None and distance > 0
                            and previous_frontier_distance is not None
                            and distance < previous_frontier_distance - 5):
                        empty_rounds = 1
                    previous_frontier_distance = distance
                status['empty_scroll_rounds'] = empty_rounds
                if empty_rounds >= 12:
                    status['reason'] = 'no_new_visible_cards_after_12_scroll_rounds'
                    return
                # The original walker tolerates transient no-op wheels. A bounded
                # native key step can move the viewport without replaying that wheel.
                await scroll(650*direction,use_key=empty_rounds in (3,6,9))
                continue
            empty_rounds = 0
            status['empty_scroll_rounds'] = 0
            status['current_candidate'] = {k: candidate[k] for k in ('job_id','job_title','company')}
            progress('reading_detail')
            clicked_at = time.time()
            if not candidate['active']:
                # Original browser._safe_collect_details uses the freshly enumerated
                # card coordinates directly. A second performSearch with :has can
                # select another/offscreen box and previously caused endless retries.
                center = candidate['center']
                await session.real_click(center['x'], center['y'])
                status['clicks'] += 1
            status['detail_dwell_seconds'] = random.uniform(8.0, 15.0)
            await pause(status['detail_dwell_seconds'])
            soup = await page()
            observed = session.details.get(candidate['job_id'])
            if observed and session.received_at.get(candidate['job_id'], 0) >= clicked_at:
                # Original company collector: the complete passive response is
                # bound to the clicked job ID; DOM title decoration is not evidence.
                record = dict(observed)
                record['capture_method'] = 'passive_detail_response_job_id_verified'
            else:
                record = detail_record(soup, candidate, time.time(), observed)
            if record is None:
                # Read-only settling check; never click the same job twice to fix a lagging panel.
                await pause(2)
                soup = await page()
                record = detail_record(soup, candidate, time.time(), session.details.get(candidate['job_id']))
            if record is None:
                no_response_streak += 1
                deferred[candidate['job_id']] = {k:candidate[k] for k in ('job_id','job_title','company')}
                status.update(pending_jobs=list(deferred.values()),
                              consecutive_missing_details=no_response_streak)
                progress('detail_pending')
                if no_response_streak >= 4:
                    raise RuntimeError('four_consecutive_details_missing')
                # Never repeat an uncertain click. Keep this job out of reviewed
                # and continue with another ID, as in the original per-job state loop.
                await scroll(random.uniform(220, 360))
                continue
            no_response_streak = 0
            status['consecutive_missing_details'] = 0
            records[record['job_id']] = record
            status['new_reviewed'] += 1
            status['last_saved_at'] = time.time()
            export(args.output, records)
            progress('detail_saved')
            print(json.dumps({'total_reviewed':len(records), 'company':record['company'],
                  'title':record['job_title'], 'keywords':list(dict.fromkeys(m['keyword']
                  for m in record['matches']))}, ensure_ascii=False), flush=True)
            if status['new_reviewed'] < args.max_jobs:
                if args.target_total and status['new_reviewed'] % 20 == 0:
                    progress('batch_cooldown')
                    await pause(random.uniform(90.0, 180.0))
                # A small wheel movement after each saved card, as in the original walker.
                await scroll(random.uniform(220, 360))
        status['reason'] = 'target_reached' if args.target_total else 'batch_limit'
