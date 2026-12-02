"""本地采集器主程序:采集 BOSS 候选人,推送到云端入库。

独立轻量包,不依赖后端代码库。整套逻辑:
1. 复用 crawler(本目录副本)连本机 Chrome(9222)被动采集 geeks.json;
2. 采完用 HTTPS POST 把候选人推送到云端 /api/ingest/candidates(共享密钥鉴权)。

前提:先跑 start_browser.py 起 Chrome 并登录 BOSS;config.toml 配好云端地址和密钥。

用法:
  被动窗口采集(你在浏览器手动搜索/翻页,脚本被动收 N 秒):
    python collect.py passive --keyword Java --seconds 60
  筛选采集(脚本应用筛选 + 自动翻页):
    python collect.py search --keyword Java --pages 3 --degree 本科及以上
"""
import argparse
import asyncio
import sys

import httpx

from crawler.config import settings
from crawler import crawler
from crawler.filters import normalize_conditions


def _push(keyword: str, items: list) -> None:
    """把采到的候选人 POST 到云端入库。失败抛异常由 main 兜底提示。"""
    if not items:
        print("[采集] 本次没采到候选人,不推送。")
        return
    base = (settings.remote_api_url or "").rstrip("/")
    if not base:
        print("[错误] config.toml 未配 remote_api_url(云端地址),无法推送。")
        sys.exit(1)
    if not settings.ingest_key:
        print("[错误] config.toml 未配 ingest_key(推送密钥),无法推送。")
        sys.exit(1)

    url = base + "/api/ingest/candidates"
    headers = {"X-Ingest-Key": settings.ingest_key}
    payload = {"keyword": keyword, "items": items}
    print(f"[推送] {len(items)} 名候选人 -> {url}")
    with httpx.Client(timeout=60) as client:
        resp = client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    if data.get("success"):
        print(f"[完成] {data.get('message', '')}"
              f"(入库 {data.get('ingested', 0)},拦截 {data.get('skipped', 0)})")
    else:
        print(f"[失败] {data.get('message', '推送被拒绝')}")


async def _run_passive(keyword: str, seconds: int) -> None:
    """被动窗口采集:你在浏览器手动搜索/翻页,脚本被动收 seconds 秒。"""
    if not await crawler.check_browser():
        print("[错误] 未检测到浏览器(9222),请先跑 start_browser.py 并登录。")
        sys.exit(1)
    print(f"[采集] 被动收集 {seconds} 秒,请在浏览器里手动搜索、翻页...")
    items = await crawler.collect(keyword.strip(), seconds)
    print(f"[采集] 捕获 {len(items)} 名候选人。")
    _push(keyword, items)


async def _run_search(keyword: str, pages: int, conditions: dict,
                      auto_search: bool, auto_detail: bool) -> None:
    """筛选采集:脚本应用筛选 + 自动翻页(+ 可选抓详情)。"""
    if not await crawler.check_browser():
        print("[错误] 未检测到浏览器(9222),请先跑 start_browser.py 并登录。")
        sys.exit(1)
    print(f"[采集] 筛选采集:关键词={keyword} 翻页={pages} 条件={conditions or '无'}")
    items, report = await crawler.search_collect(
        keyword.strip(), conditions, pages,
        auto_search=auto_search, auto_detail=auto_detail,
    )
    print(f"[采集] 捕获 {len(items)} 名候选人。执行报告:{report}")
    _push(keyword, items)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="本地 BOSS 采集器(采完推送云端入库)")
    sub = p.add_subparsers(dest="mode", required=True)

    pp = sub.add_parser("passive", help="被动窗口采集(手动搜索/翻页)")
    pp.add_argument("--keyword", default="", help="本批数据的关键词标签")
    pp.add_argument("--seconds", type=int, default=60, help="收集窗口秒数(5~600)")

    ps = sub.add_parser("search", help="筛选采集(自动应用筛选+翻页)")
    ps.add_argument("--keyword", default="", help="搜索关键词")
    ps.add_argument("--pages", type=int, default=3, help="翻页数(硬上限 10)")
    ps.add_argument("--no-auto-search", action="store_true",
                    help="不自动搜索(需你已手动搜好停在搜索页)")
    ps.add_argument("--no-auto-detail", action="store_true",
                    help="只采列表摘要,不逐个点开抓详情")
    ps.add_argument("--degree", default=None, help="学历要求")
    ps.add_argument("--experience", default=None, help="工作经验")
    ps.add_argument("--age", default=None, help="年龄范围")
    ps.add_argument("--active", default=None, help="求职活跃度")
    return p


def main() -> None:
    args = _build_parser().parse_args()

    if args.mode == "passive":
        seconds = max(5, min(600, args.seconds))
        asyncio.run(_run_passive(args.keyword, seconds))
        return

    if args.mode == "search":
        raw = {"degree": args.degree, "experience": args.experience,
               "age": args.age, "active": args.active}
        raw = {k: v for k, v in raw.items() if v}
        conditions = normalize_conditions(raw) if raw else {}
        asyncio.run(_run_search(
            args.keyword, args.pages, conditions,
            auto_search=not args.no_auto_search,
            auto_detail=not args.no_auto_detail,
        ))
        return


if __name__ == "__main__":
    try:
        main()
    except httpx.HTTPStatusError as e:
        print(f"[错误] 推送失败,HTTP {e.response.status_code}:{e.response.text[:200]}")
        sys.exit(1)
    except Exception as e:
        print(f"[错误] {e}")
        sys.exit(1)
