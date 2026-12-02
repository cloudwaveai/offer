"""Bounded browsing of one already-loaded Weibo batch, using the owned page only."""
import asyncio
import logging
import math
import random
import time


async def browse_loaded(session, keyword, perform=None, *, check=None, pause=None, on_view=None,
                        max_seconds=90, max_segments=120, allow_partial=False, stop_when=None):
    from .media_collector import MediaRisk, MediaTransport, search_page_matches

    async def inspect():
        if check:
            await check('正在分段浏览微博结果')
        if getattr(session, 'risk', ''):
            raise MediaRisk(session.risk)
        if getattr(session, 'target_gone', False) or getattr(session, 'transport_problem', ''):
            raise MediaTransport('微博页面或控制连接已中断，已停止浏览')
        if not search_page_matches('weibo', session.url, keyword):
            raise MediaRisk('微博搜索页面已变化，未继续滚动')
        metrics = await session._session_cmd('Page.getLayoutMetrics', {})
        scroll = metrics.get('scrollState', {})
        viewport = metrics.get('cssVisualViewport', {})
        numbers = [scroll.get(key) for key in ('top', 'height', 'total')]
        numbers += [viewport.get('clientWidth'), viewport.get('clientHeight')]
        if (not scroll.get('containerId') or
                not all(isinstance(n, (int, float)) and math.isfinite(n) and n >= 0 for n in numbers) or
                min(numbers[1:]) <= 0):
            raise MediaTransport('微博滚动容器或视口不可用，未继续操作')
        return metrics

    async def wait(seconds):
        if pause:
            await pause(seconds)
        else:
            await asyncio.sleep(seconds)

    def at_bottom(scroll):
        return scroll['total'] - scroll['height'] - scroll['top'] <= .5

    initial = await inspect()
    if stop_when and stop_when():
        return 'images_saved'
    if at_bottom(initial['scrollState']):
        return 'no_more_results'

    async def browse():
        # The gate may have waited locally. Verify the same page/container again
        # before sending any input, rather than acting on stale geometry.
        before = await inspect()
        first = initial['scrollState']
        if before['scrollState']['containerId'] != first['containerId']:
            raise MediaTransport('微博滚动容器已变化，未继续操作')
        session.pending_scroll = before
        baseline_total = before['scrollState']['total']
        pending = len(session.payloads)
        started, last_capture = time.monotonic(), before['scrollState']['top']
        for _ in range(max_segments):
            if stop_when and stop_when():
                return 'images_saved'
            if time.monotonic() - started > max_seconds:
                if allow_partial:
                    return 'browse_limit'
                raise MediaTransport('微博本轮浏览达到时间上限，已保留进度并停止')
            fresh = await inspect()
            if fresh['scrollState']['containerId'] != before['scrollState']['containerId']:
                raise MediaTransport('微博滚动容器已变化，未继续操作')
            before = fresh
            scroll, viewport = before['scrollState'], before['cssVisualViewport']
            remaining = scroll['total'] - scroll['height'] - scroll['top']
            if remaining <= .5:
                return 'scroll'
            distance = remaining if remaining <= 160 else random.uniform(80, 140)
            await session.wheel_scroll(viewport['clientWidth'] * .55,
                                       viewport['clientHeight'] * .65, distance)
            await wait(random.uniform(.25, .65))
            after = await inspect()
            current = after['scrollState']
            if current['containerId'] != scroll['containerId']:
                raise MediaTransport('微博滚动容器已变化，已停止且不会重试')
            if current['top'] <= scroll['top'] + .5:
                raise MediaTransport('微博滚动后实际位置未推进，已停止且不会重复盲滚')
            loaded = len(session.payloads) > pending or current['total'] > baseline_total + 4
            if loaded or at_bottom(current) or current['top'] - last_capture >= current['height'] * .5:
                if on_view:
                    await on_view()
                last_capture = current['top']
                await wait(random.uniform(.8, 1.6))
            if loaded or at_bottom(current):
                return 'scroll'
            before = after
        if allow_partial:
            return 'browse_limit'
        raise MediaTransport('微博本轮浏览达到距离上限，已保留进度并停止')

    return await perform('scroll', browse) if perform else await browse()


async def finish_loaded_media(session, keyword, perform, check, pause, on_view, has_pending):
    """One optional tail pass, never a reason to restart a completed text task."""
    from .media_safety import SafetyPause
    try:
        return await browse_loaded(session, keyword, perform, check=check, pause=pause, on_view=on_view,
            max_seconds=30, max_segments=80, allow_partial=True, stop_when=lambda:not has_pending())
    except SafetyPause as error:
        if error.reason not in ('hourly_budget', 'daily_budget'):
            raise
        logging.getLogger(__name__).info('Skipped optional image tail pass: %s', error.reason)
        return error.reason
