"""Conservative action budgets, not a promise that a website will never challenge."""
import asyncio
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class SafetyPolicy:
    action_interval: int = 120
    hourly_actions: int = 12
    daily_actions: int = 40
    task_cooldown: int = 900
    anomaly_cooldown: int = 3600


POLICY = SafetyPolicy()
ACTION_KINDS = frozenset(('search', 'scroll', 'next_page', 'filter'))


class SafetyPause(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


class ActionGate:
    def __init__(self, store, task, checkpoint, *, policy=POLICY, now=time.time, sleep=asyncio.sleep):
        self.store, self.task, self.checkpoint = store, task, checkpoint
        self.policy, self.now, self.sleep = policy, now, sleep
        self.attention_check = None

    async def perform(self, kind, operation):
        # Poll local state only while waiting. No website mutation has been sent.
        while True:
            if self.attention_check: await self.attention_check()
            if not self.checkpoint('正在核对访问预算'):
                from .media_collector import MediaPaused
                raise MediaPaused('已暂停，已保存结果保留')
            decision = self.store.reserve_action(self.task['id'], kind, self.policy, self.now())
            if decision['state'] == 'allowed':
                break
            if decision['state'] != 'wait':
                raise SafetyPause(decision['reason'], decision['message'])
            while self.now() < decision['until']:
                if self.attention_check: await self.attention_check()
                remaining = decision['until'] - self.now()
                if not self.checkpoint(f'访问保护等待中，剩余不超过 {(int(remaining)//15+1)*15} 秒'):
                    from .media_collector import MediaPaused
                    raise MediaPaused('已暂停，已保存结果保留')
                await self.sleep(min(1, max(.05, remaining)))
        action_id = decision['action_id']
        try:
            if self.attention_check: await self.attention_check()
        except BaseException as error:
            self.store.finish_action(action_id,'blocked_before_send',type(error).__name__)
            raise
        try:
            result = await operation()
        except BaseException as error:
            # A timeout/cancellation is never evidence that the input did not occur.
            self.store.finish_action(action_id, 'blocked_before_send' if getattr(error,'not_sent',False) else 'uncertain', type(error).__name__)
            raise
        self.store.finish_action(action_id, 'acknowledged')
        return result
