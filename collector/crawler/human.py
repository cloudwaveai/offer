"""拟人操作工具:随机延时、鼠标轨迹、渐进滚动。

核心理念(见项目记忆 crawl-restraint):BOSS 风控严,必须模拟真人,
禁止短时间高频请求。所有节奏都加随机抖动,不用固定节拍。
"""
import asyncio
import random


async def sleep_between(lo: float = 6.0, hi: float = 16.0):
    """请求/翻页之间的随机停顿,默认 6~16 秒(已翻倍,宁慢勿快)"""
    await asyncio.sleep(random.uniform(lo, hi))


async def tiny_pause(lo: float = 0.6, hi: float = 2.4):
    """小动作之间的短随机停顿(已翻倍)"""
    await asyncio.sleep(random.uniform(lo, hi))


async def move_mouse_naturally(page, steps: int = None):
    """模拟真人鼠标移动:分多步,带随机落点,而非瞬间跳到目标"""
    steps = steps or random.randint(5, 12)
    w, h = 1440, 900
    x, y = random.randint(100, w - 100), random.randint(100, h - 100)
    for _ in range(steps):
        # 每步在当前位置附近随机偏移,轨迹更自然
        x = max(0, min(w, x + random.randint(-180, 180)))
        y = max(0, min(h, y + random.randint(-120, 120)))
        await page.mouse.move(x, y, steps=random.randint(3, 8))
        await asyncio.sleep(random.uniform(0.1, 0.5))


async def human_scroll(page, total: int = None):
    """渐进式滚动加载:小步滚 + 随机停顿,像人在看列表往下翻。

    虚拟列表(BOSS 搜索页用的)靠滚动触发渲染和翻页请求,
    所以要一段一段慢慢滚,给它时间加载。
    """
    total = total or random.randint(3, 6)
    for _ in range(total):
        # 每次滚一屏多一点,幅度随机
        delta = random.randint(400, 900)
        # 分几小步滚完,模拟滚轮连续转动
        micro = random.randint(3, 6)
        for _ in range(micro):
            await page.mouse.wheel(0, delta // micro)
            await asyncio.sleep(random.uniform(0.2, 0.7))
        # 偶尔往回滚一点,更像真人
        if random.random() < 0.2:
            await page.mouse.wheel(0, -random.randint(100, 300))
            await asyncio.sleep(random.uniform(0.6, 1.6))
        await asyncio.sleep(random.uniform(1.6, 4.0))
