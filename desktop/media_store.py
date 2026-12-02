"""Local durable search plans, tasks and source records; independent of the BOSS database."""
from contextlib import contextmanager, nullcontext
import json
import hashlib
import sqlite3
import time

from . import state
from .platforms import MEDIA_PLATFORMS
from .media_legacy import dedup, entity
from .media_dedup import FingerprintIndex


def encode(value):
    return json.dumps(value, ensure_ascii=False)


class MediaStore:
    def __init__(self, path=None, *, mysql_config=None):
        self.path = path or state.data_root() / 'media.sqlite3'
        from .database_config import connection_settings
        self.mysql_config=mysql_config or (connection_settings() if path is None else None)
        self.is_mysql=bool(self.mysql_config and self.mysql_config['mode']=='mysql')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.is_mysql:
            from .media_mysql_schema import initialize
            initialize(self.mysql_config)
            self._services()
            return
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
              CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY, platform TEXT NOT NULL, keyword TEXT NOT NULL,
                options TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
                interval_minutes INTEGER NOT NULL DEFAULT 1440, next_run REAL NOT NULL DEFAULT 0,
                watermark TEXT NOT NULL DEFAULT '', UNIQUE(platform,keyword));
              CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY, plan_id INTEGER, platform TEXT NOT NULL,
                keyword TEXT NOT NULL, options TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                created_at REAL NOT NULL, started_at REAL, finished_at REAL,
                heartbeat_at REAL, collected INTEGER NOT NULL DEFAULT 0,
                saved INTEGER NOT NULL DEFAULT 0, duplicates INTEGER NOT NULL DEFAULT 0,
                irrelevant INTEGER NOT NULL DEFAULT 0, cancel_requested INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
                report_url TEXT NOT NULL DEFAULT '', report_state TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(plan_id) REFERENCES plans(id) ON DELETE SET NULL);
              CREATE INDEX IF NOT EXISTS task_status ON tasks(status,created_at);
              CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY, platform TEXT NOT NULL, platform_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL, published_at TEXT, crawled_at REAL NOT NULL,
                sentiment TEXT NOT NULL, sentiment_score REAL NOT NULL,
                fingerprint TEXT NOT NULL, duplicate_of INTEGER, data TEXT NOT NULL,
                UNIQUE(platform,platform_id));
              CREATE INDEX IF NOT EXISTS post_source_time ON posts(platform,crawled_at);
              CREATE TABLE IF NOT EXISTS task_posts (
                task_id INTEGER NOT NULL, post_id INTEGER NOT NULL,
                PRIMARY KEY(task_id,post_id),
                FOREIGN KEY(task_id) REFERENCES tasks(id), FOREIGN KEY(post_id) REFERENCES posts(id));
              CREATE TABLE IF NOT EXISTS platform_state (
                platform TEXT PRIMARY KEY, blocked INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL);
              CREATE TABLE IF NOT EXISTS worker_state (
                id INTEGER PRIMARY KEY CHECK(id=1), heartbeat_at REAL NOT NULL);
              CREATE TABLE IF NOT EXISTS safety_state (
                platform TEXT PRIMARY KEY, next_action_at REAL NOT NULL DEFAULT 0,
                next_task_at REAL NOT NULL DEFAULT 0, anomalies INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS safety_actions (
                id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL, platform TEXT NOT NULL,
                kind TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL,
                outcome TEXT NOT NULL DEFAULT 'reserved', detail TEXT NOT NULL DEFAULT '');
              CREATE INDEX IF NOT EXISTS safety_actions_window ON safety_actions(platform,started_at);
              CREATE INDEX IF NOT EXISTS tasks_platform_id ON tasks(platform,id);
              CREATE INDEX IF NOT EXISTS tasks_active_keyword ON tasks(platform,keyword) WHERE status IN ('pending','running');
              CREATE INDEX IF NOT EXISTS tasks_pending_id ON tasks(id) WHERE status='pending';
              CREATE INDEX IF NOT EXISTS tasks_plan ON tasks(plan_id);
              CREATE INDEX IF NOT EXISTS plans_due ON plans(next_run) WHERE enabled=1;
              CREATE INDEX IF NOT EXISTS posts_platform_id ON posts(platform,id);
              CREATE INDEX IF NOT EXISTS posts_visible_platform ON posts(platform,id) WHERE duplicate_of IS NULL;
              CREATE INDEX IF NOT EXISTS posts_fingerprint_time ON posts(crawled_at,id) WHERE duplicate_of IS NULL;
              CREATE INDEX IF NOT EXISTS posts_dependents ON posts(duplicate_of) WHERE duplicate_of IS NOT NULL;
            ''')
        self._services()

    def _services(self):
        from .media_related import RelatedSearchStore
        self.related = RelatedSearchStore(self)
        from .baidu_results import BaiduResultsStore
        self.baidu_results = BaiduResultsStore(self)
        from .baidu_store import BaiduStore
        self.baidu = BaiduStore(self)
        from .opinion.repository import OpinionRepository
        self.opinion = OpinionRepository(self)

    @contextmanager
    def connect(self):
        if self.is_mysql:
            from .media_mysql import connect
            with connect(self.mysql_config) as db:yield db
            return
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def row(row):
        if row is None:
            return None
        result = dict(row)
        for key in ('options', 'data', 'media'):
            if key in result and isinstance(result[key], str):
                result[key] = json.loads(result[key])
        if 'media' in result and not isinstance(result['media'], list): result['media'] = []
        result.pop('sentiment', None)
        result.pop('sentiment_score', None)
        return result

    def heartbeat(self):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO worker_state VALUES (1,?)', (time.time(),))

    def sources(self):
        from .media_safety import POLICY
        now=time.time()
        with self.connect() as db:
            states = {r['platform']: dict(r) for r in db.execute('SELECT * FROM platform_state')}
            heartbeat = db.execute('SELECT heartbeat_at FROM worker_state WHERE id=1').fetchone()
            active = {r['platform']:r['n'] for r in db.execute("SELECT platform,COUNT(*) AS n FROM tasks WHERE status IN ('pending','running') GROUP BY platform")}
            safety={r['platform']:dict(r) for r in db.execute('SELECT * FROM safety_state')}
            usage={r['platform']:dict(r) for r in db.execute('''SELECT platform,COUNT(*) AS day,
                SUM(CASE WHEN started_at>? THEN 1 ELSE 0 END) AS hour FROM safety_actions WHERE started_at>? GROUP BY platform''',
                (now-3600,now-86400))}
        online = bool(heartbeat and time.time() - heartbeat[0] < 90)
        return [{'platform': key, 'label': value['label'], 'home': value['home'],
                 'worker_online': online, 'active_tasks':active.get(key,0),
                 'safety':{'next_task_at':safety.get(key,{}).get('next_task_at',0),
                           'action_interval':POLICY.action_interval,
                           'hour_remaining':max(0,POLICY.hourly_actions-usage.get(key,{}).get('hour',0)),
                           'day_remaining':max(0,POLICY.daily_actions-usage.get(key,{}).get('day',0))},
                 **states.get(key, {'blocked': 0, 'message': ''})}
                for key, value in MEDIA_PLATFORMS.items()]

    def set_blocked(self, platform, blocked, message=''):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO platform_state VALUES (?,?,?,?)',
                       (platform, int(blocked), message, time.time()))

    def reserve_action(self, task_id, kind, policy, now):
        from .media_safety import ACTION_KINDS
        if kind not in ACTION_KINDS:
            raise ValueError('未知自动操作类型')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            task = db.execute('SELECT platform,status,cancel_requested FROM tasks WHERE id=?', (task_id,)).fetchone()
            if task is None or task['status'] != 'running' or task['cancel_requested']:
                return {'state':'stop','reason':'task_inactive','message':'任务已停止，未发送页面操作'}
            return self._reserve_site_action(db, task['platform'], task_id, kind, policy, now)

    def reserve_manual_search(self, platform='douyin'):
        from .media_safety import POLICY
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            busy = db.execute("SELECT 1 FROM tasks WHERE platform=? AND status IN ('pending','running') LIMIT 1",
                              (platform,)).fetchone()
            if busy:
                return {'state': 'stop', 'reason': 'platform_busy', 'message': '该平台有正在执行或排队的采集任务'}
            # A manual navigation has an action log but no collection task.
            return self._reserve_site_action(db, platform, 0, 'manual_search', POLICY, time.time())

    @staticmethod
    def _reserve_site_action(db, platform, task_id, kind, policy, now):
        blocked = db.execute('SELECT blocked FROM platform_state WHERE platform=?', (platform,)).fetchone()
        if blocked and blocked[0]:
            return {'state':'stop','reason':'platform_paused','message':'平台已暂停，未发送页面操作'}
        db.execute('INSERT OR IGNORE INTO safety_state(platform) VALUES (?)', (platform,))
        state = db.execute('SELECT * FROM safety_state WHERE platform=?', (platform,)).fetchone()
        for seconds, limit, reason in ((3600, policy.hourly_actions, 'hourly_budget'), (86400, policy.daily_actions, 'daily_budget')):
            used = db.execute('SELECT COUNT(*) FROM safety_actions WHERE platform=? AND started_at>?',
                              (platform, now-seconds)).fetchone()[0]
            if used >= limit:
                return {'state':'stop','reason':reason,'message':'已达到本站点固定会话的访问预算，保留进度并暂停'}
        until = max(state['next_action_at'], state['next_task_at'])
        if until > now:
            return {'state':'wait','until':until}
        cursor = db.execute('INSERT INTO safety_actions(task_id,platform,kind,started_at) VALUES (?,?,?,?)',
                            (task_id, platform, kind, now))
        db.execute('UPDATE safety_state SET next_action_at=? WHERE platform=?', (now+policy.action_interval, platform))
        return {'state':'allowed','action_id':cursor.lastrowid}

    def finish_action(self, action_id, outcome, detail=''):
        if outcome not in ('acknowledged','uncertain','blocked_before_send'):
            raise ValueError('未知操作结果')
        with self.connect() as db:
            db.execute("UPDATE safety_actions SET finished_at=?,outcome=?,detail=? WHERE id=? AND outcome='reserved'",
                       (time.time(), outcome, detail[:100], action_id))

    def defer_until(self,platform,deadline):
        import math
        if not isinstance(deadline,(int,float)) or not math.isfinite(deadline) or deadline<=time.time():return
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO safety_state(platform) VALUES (?)',(platform,))
            db.execute('UPDATE safety_state SET next_task_at=MAX(next_task_at,?) WHERE platform=?',(deadline,platform))

    def finish_safety_task(self, platform, anomaly=False, policy=None, now=None, successful=True):
        from .media_safety import POLICY
        policy = policy or POLICY
        now = time.time() if now is None else now
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO safety_state(platform) VALUES (?)', (platform,))
            state = db.execute('SELECT * FROM safety_state WHERE platform=?', (platform,)).fetchone()
            count = min(state['anomalies']+1, 6) if anomaly else (0 if successful else state['anomalies'])
            cooldown = min(86400, policy.anomaly_cooldown * 2**(count-1)) if anomaly else policy.task_cooldown
            db.execute('UPDATE safety_state SET next_task_at=?,anomalies=? WHERE platform=?',
                       (max(state['next_task_at'], now+cooldown), count, platform))

    def plans(self, platform):
        with self.connect() as db:
            return [self.row(r) for r in db.execute('SELECT * FROM plans WHERE platform=? ORDER BY id', (platform,))]

    def save_plan(self, body, plan_id=None):
        from .media_options import collection_options
        body={**body,'options':collection_options(body['platform'],body['options'])}
        values = (body['platform'], body['keyword'], encode(body['options']),
                  int(body['enabled']), body['interval_minutes'], time.time())
        with self.connect() as db:
            if plan_id is None:
                cursor = db.execute('INSERT INTO plans(platform,keyword,options,enabled,interval_minutes,next_run) VALUES (?,?,?,?,?,?)', values)
                plan_id = cursor.lastrowid
            else:
                old = db.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
                if old and (old['platform'] != body['platform'] or old['keyword'] != body['keyword'] or
                            old['options'] != encode(body['options'])):
                    db.execute("UPDATE plans SET watermark='' WHERE id=?", (plan_id,))
                cursor = db.execute('UPDATE plans SET platform=?,keyword=?,options=?,enabled=?,interval_minutes=?,next_run=? WHERE id=?', values + (plan_id,))
                if not cursor.rowcount:
                    raise KeyError('计划不存在')
            return self.row(db.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone())

    def delete_plan(self, plan_id):
        with self.connect() as db:
            if not db.execute('DELETE FROM plans WHERE id=?', (plan_id,)).rowcount:
                raise KeyError('计划不存在')

    def enqueue(self, platform, keyword, options, plan_id=None, db=None):
        from .media_options import collection_options
        options=collection_options(platform,options)
        if db is None:
            with self.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return self.enqueue(platform, keyword, options, plan_id, connection)
        blocked = db.execute('SELECT blocked FROM platform_state WHERE platform=?', (platform,)).fetchone()
        if blocked and blocked[0]:
            raise ValueError('该平台已暂停，请先在平台页处理登录或验证，再解除暂停')
        existing = db.execute("SELECT * FROM tasks WHERE platform=? AND keyword=? AND status IN ('pending','running')", (platform, keyword)).fetchone()
        if existing:
            return self.row(existing)
        if plan_id is not None:
            plan = db.execute('SELECT * FROM plans WHERE id=? AND platform=? AND keyword=?', (plan_id, platform, keyword)).fetchone()
            if not plan:
                raise KeyError('计划不存在')
            options = {**options, 'since': plan['watermark']}
        cursor = db.execute('INSERT INTO tasks(plan_id,platform,keyword,options,created_at) VALUES (?,?,?,?,?)',
                            (plan_id, platform, keyword, encode(options), time.time()))
        protection=db.execute('SELECT next_task_at FROM safety_state WHERE platform=?',(platform,)).fetchone()
        if protection and protection[0]>time.time():
            db.execute("UPDATE tasks SET message='访问保护冷却中，结束后按队列执行' WHERE id=?",(cursor.lastrowid,))
        return self.row(db.execute('SELECT * FROM tasks WHERE id=?', (cursor.lastrowid,)).fetchone())

    def schedule_due(self):
        with self.connect() as db:
            query='''SELECT p.* FROM plans p LEFT JOIN platform_state s ON s.platform=p.platform
                     WHERE p.enabled=1 AND p.next_run<=? AND COALESCE(s.blocked,0)=0'''
            if db.execute(query+' LIMIT 1',(time.time(),)).fetchone() is None: return
            db.execute('BEGIN IMMEDIATE')
            due = db.execute(query, (time.time(),)).fetchall()
            for row in due:
                blocked = db.execute('SELECT blocked FROM platform_state WHERE platform=?', (row['platform'],)).fetchone()
                if blocked and blocked[0]:
                    continue
                self.enqueue(row['platform'], row['keyword'], json.loads(row['options']), row['id'], db)
                db.execute('UPDATE plans SET next_run=? WHERE id=?',
                           (time.time()+row['interval_minutes']*60, row['id']))

    def recover(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in db.execute("SELECT DISTINCT platform FROM tasks WHERE status='running'").fetchall():
                db.execute('INSERT OR REPLACE INTO platform_state VALUES (?,?,?,?)',
                           (row['platform'],1,'软件上次退出时操作未确认，需人工检查后继续',time.time()))
                db.execute('''INSERT INTO safety_state(platform,next_task_at,anomalies) VALUES (?,?,1)
                    ON CONFLICT(platform) DO UPDATE SET next_task_at=MAX(next_task_at,excluded.next_task_at),anomalies=MIN(anomalies+1,6)''',
                           (row['platform'],time.time()+3600))
            db.execute("UPDATE safety_actions SET outcome='uncertain',detail='interrupted',finished_at=? WHERE outcome='reserved'", (time.time(),))
            db.execute("UPDATE tasks SET status='paused',message='软件上次退出时采集未结束；已保存的结果保留',finished_at=? WHERE status='running'", (time.time(),))

    def worker_stopped(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            platforms = db.execute("SELECT DISTINCT platform FROM tasks WHERE status='running'").fetchall()
            for row in platforms:
                db.execute('INSERT OR REPLACE INTO platform_state VALUES (?,?,?,?)',
                           (row['platform'],1,'采集进程异常退出；请检查平台页并重启软件',time.time()))
                db.execute('''INSERT INTO safety_state(platform,next_task_at,anomalies) VALUES (?,?,1)
                    ON CONFLICT(platform) DO UPDATE SET next_task_at=MAX(next_task_at,excluded.next_task_at),anomalies=MIN(anomalies+1,6)''',
                           (row['platform'], time.time()+3600))
            db.execute("UPDATE safety_actions SET outcome='uncertain',detail='worker_exit',finished_at=? WHERE outcome='reserved'", (time.time(),))
            db.execute("UPDATE tasks SET status='failed',reason='worker_exit',message='采集进程异常退出，已保存结果保留',finished_at=? WHERE status='running'", (time.time(),))
            db.execute('DELETE FROM worker_state')

    def claim(self):
        with self.connect() as db:
            query="""SELECT t.* FROM tasks t LEFT JOIN platform_state s ON s.platform=t.platform
                LEFT JOIN safety_state g ON g.platform=t.platform WHERE t.status='pending' AND COALESCE(s.blocked,0)=0
                AND COALESCE(g.next_task_at,0)<=?
                AND NOT EXISTS (SELECT 1 FROM safety_actions a WHERE a.platform=t.platform
                    AND a.kind='manual_search' AND a.outcome='reserved' AND a.started_at>?)
                ORDER BY t.id LIMIT 1"""
            now = time.time()
            if db.execute(query,(now,now-120)).fetchone() is None: return None
            db.execute('BEGIN IMMEDIATE')
            now = time.time()
            row = db.execute(query,(now,now-120)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE tasks SET status='running',started_at=?,heartbeat_at=? WHERE id=?", (time.time(),time.time(),row['id']))
            return self.row(db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone())

    def get_task(self, task_id):
        with self.connect() as db:
            return self.row(db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())

    def tasks(self, platform, page=1, page_size=20, summary=False):
        with self.connect() as db:
            db.execute('BEGIN')
            total = db.execute('SELECT COUNT(*) FROM tasks WHERE platform=?', (platform,)).fetchone()[0]
            columns='id,plan_id,platform,keyword,status,created_at,started_at,finished_at,heartbeat_at,collected,saved,duplicates,irrelevant,cancel_requested,message,reason' if summary else '*'
            columns+=', (SELECT state FROM baidu_result_archives a WHERE a.task_id=tasks.id) AS result_save_state'
            page=min(page,max(1,(total+page_size-1)//page_size))
            items = [self.row(r) for r in db.execute('SELECT '+columns+' FROM tasks WHERE platform=? ORDER BY id DESC LIMIT ? OFFSET ?', (platform,page_size,(page-1)*page_size))]
        return {'items': items, 'total': total, 'page':page}

    def pause(self, task_id):
        with self.connect() as db:
            row = db.execute('SELECT status FROM tasks WHERE id=?', (task_id,)).fetchone()
            if row is None:
                raise KeyError('任务不存在')
            db.execute("UPDATE tasks SET cancel_requested=1,status=CASE WHEN status='pending' THEN 'paused' ELSE status END WHERE id=? AND status IN ('pending','running')", (task_id,))

    def checkpoint(self, task_id, message=''):
        with self.connect() as db:
            row = db.execute('SELECT cancel_requested,status,heartbeat_at,message FROM tasks WHERE id=?', (task_id,)).fetchone()
            if row is None or row['cancel_requested'] or row['status'] != 'running':
                return False
            now=time.time()
            if now-(row['heartbeat_at'] or 0)>=20 or (message and message!=row['message']):
                db.execute("UPDATE tasks SET heartbeat_at=?,message=CASE WHEN ?<>'' THEN ? ELSE message END WHERE id=?",
                           (now,message,message,task_id))
        return True

    def ingest(self, task_id, records, db=None):
        with (self.connect() if db is None else nullcontext(db)) as db:
            if not db.in_transaction: db.execute('BEGIN IMMEDIATE')
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if task is None or task['status'] != 'running' or task['cancel_requested']:
                return 0
            if task['platform']=='baidu':
                added=self.baidu.ingest(db,task,records)
                self.opinion.on_ingest(db,task_id)
                return added
            options = json.loads(task['options']); seen = set()
            fingerprints = FingerprintIndex(db.execute('SELECT id,fingerprint,length(content) AS content_length FROM media_post_records WHERE duplicate_of IS NULL AND crawled_at>=? ORDER BY id LIMIT 5000', (time.time()-86400,)))
            added = 0
            saved=duplicates=irrelevant=0
            text_changed=False
            for item in records:
                pid = str(item.get('platform_id') or '')
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                content = str(item.get('content') or item.get('title') or '').strip()
                if (not content and not item.get('media')) or not item.get('source_url'):
                    continue
                if options.get('strict_entity', True) and not entity.match_company(content, task['keyword'], options.get('aliases', [])):
                    irrelevant+=1;continue
                prior = db.execute('SELECT id,title,content,fingerprint,data FROM posts WHERE platform=? AND platform_id=?', (task['platform'],pid)).fetchone()
                text_changed = text_changed or not prior or prior['content']!=content or prior['title']!=item.get('title','')
                if prior and task['platform'] == 'weibo':
                    from .media_assets import merge_saved_media
                    merge_saved_media(json.loads(prior['data']), item)
                fp = prior['fingerprint'] if prior and prior['content'] == content else dedup.fingerprint_hex(content)
                # Retired NOT NULL columns remain for database compatibility; blank is not a sentiment label.
                label, score = '', 0.0
                duplicate_of = fingerprints.match(fp,len(content),prior['id'] if prior else None)
                if prior:
                    post_id = prior['id']
                    # Retain the earliest matching record as the representative; never form cycles.
                    if duplicate_of and duplicate_of >= post_id: duplicate_of = None
                    db.execute('''UPDATE posts SET title=?,content=?,author=?,source_url=?,published_at=?,
                               data=?,crawled_at=?,sentiment=?,sentiment_score=?,fingerprint=?,duplicate_of=? WHERE id=?''',
                               (item.get('title',''),content,item.get('author',''),item['source_url'],item.get('published_at'),
                                encode(item),time.time(),label,score,fp,duplicate_of,post_id))
                    for dependent in db.execute('SELECT id,fingerprint,length(content) AS content_length FROM posts WHERE duplicate_of=?',(post_id,)).fetchall():
                        if len(content)<30 or dedup.hamming(int(fp,16),int(dependent['fingerprint'],16))>3:
                            db.execute('UPDATE posts SET duplicate_of=NULL WHERE id=?',(dependent['id'],))
                            fingerprints.add(dependent['id'],dependent['fingerprint'],dependent['content_length'])
                    fingerprints.remove(post_id)
                else:
                    cursor = db.execute('''INSERT INTO posts(platform,platform_id,title,content,author,source_url,published_at,crawled_at,sentiment,sentiment_score,fingerprint,duplicate_of,data)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''', (task['platform'],pid,item.get('title',''),content,item.get('author',''),item['source_url'],item.get('published_at'),time.time(),label,score,fp,duplicate_of,encode(item)))
                    post_id=cursor.lastrowid
                if duplicate_of is None:
                    fingerprints.add(post_id,fp,len(content))
                linked = db.execute('INSERT OR IGNORE INTO task_posts VALUES (?,?)',(task_id,post_id)).rowcount
                if linked:
                    added += 1
                    saved+=int(not prior and not duplicate_of)
                    duplicates+=int(bool(prior or duplicate_of))
            if added or irrelevant:
                db.execute('UPDATE tasks SET collected=collected+?,saved=saved+?,duplicates=duplicates+?,irrelevant=irrelevant+? WHERE id=?',
                           (added,saved,duplicates,irrelevant,task_id))
            if added or text_changed:self.opinion.on_ingest(db,task_id)
        return added

    def save_visible_snapshot(self, source_task_id, records):
        """Import an already loaded page atomically; never enqueue browser actions."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            source=self.row(db.execute('SELECT * FROM tasks WHERE id=?',(source_task_id,)).fetchone())
            if not source or source['platform']!='douyin' or source['status']!='risk' or source['message']!='搜索响应无法读取，请查看平台页':
                raise ValueError('原任务不是可检查当前页面的抖音响应读取异常')
            options=source['options']
            if options.get('sort',2)!=0 or any(options.get(key) for key in ('publish_time','duration','scope','content_type')):
                raise ValueError('当前页快照无法证明指定筛选已生效')
            if db.execute("SELECT 1 FROM tasks WHERE platform='douyin' AND status IN ('pending','running')").fetchone():
                raise ValueError('抖音还有活动任务，不读取当前页面')
            records=records[:max(1,min(200,options.get('max_items',40)))]
            if not records: raise ValueError('当前页面没有可保存的结果卡片')
            signature=hashlib.sha256(encode([(row.get('platform_id'),row.get('source_url'),row.get('content')) for row in records]).encode()).hexdigest()
            previous=db.execute("SELECT * FROM tasks WHERE platform='douyin' AND reason='visible_snapshot_saved' AND json_extract(options,'$.source_task_id')=? AND json_extract(options,'$.snapshot_signature')=?",(source_task_id,signature)).fetchone()
            if previous: return self.row(previous)
            now=time.time();options={**options,'capture_mode':'existing_page','source_task_id':source_task_id,'snapshot_signature':signature}
            cursor=db.execute("""INSERT INTO tasks(platform,keyword,options,status,created_at,started_at,heartbeat_at)
                VALUES (?,?,?,'running',?,?,?)""",('douyin',source['keyword'],encode(options),now,now,now))
            task_id=cursor.lastrowid
            if not self.ingest(task_id,records,db=db): raise ValueError('当前页面没有满足保存条件的内容')
            db.execute("UPDATE tasks SET status='done',reason='visible_snapshot_saved',message='已保存当前搜索页卡片；未重新搜索或翻页',finished_at=? WHERE id=?",(time.time(),task_id))
            return self.row(db.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone())

    def finish(self, task_id, status, reason='', message='', watermark=''):
        if status not in ('done','paused','risk','failed'):
            raise ValueError('无效任务状态')
        with self.connect() as db:
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if task is None:
                raise KeyError('任务不存在')
            if task['cancel_requested']:
                status,reason,message='paused','user_pause','已暂停，已保存结果保留'
            db.execute('UPDATE tasks SET status=?,reason=?,message=?,finished_at=?,heartbeat_at=? WHERE id=?', (status,reason,message,time.time(),time.time(),task_id))
            if status=='done' and watermark and task['plan_id']:
                db.execute('UPDATE plans SET watermark=? WHERE id=? AND platform=? AND keyword=? AND options=?',
                           (watermark,task['plan_id'],task['platform'],task['keyword'],
                            encode({k:v for k,v in json.loads(task['options']).items() if k!='since'})))

    @staticmethod
    def post_query(platform,task_id=None,q='',include_duplicates=False,keyword='',recognition='all'):
        clauses=['p.platform=?'] if platform else ["p.platform IN ('baidu','weibo','douyin','toutiao')"]
        args=[platform] if platform else []
        table='media_post_records' if platform in ('baidu',None) else 'posts'
        source=table+' p'
        if task_id is not None:
            source='task_posts t JOIN '+table+' p ON p.id=t.post_id'
            clauses.append('t.task_id=?');args.append(task_id)
        if q:
            clauses.append('(p.content LIKE ? OR p.author LIKE ?)');args += ['%'+q+'%']*2
        if keyword:
            clauses.append('p.id IN (SELECT kp.post_id FROM task_posts kp JOIN tasks kt ON kt.id=kp.task_id WHERE '+('kt.platform=? AND ' if platform else '')+'kt.keyword=?'+(' AND kt.id=?' if task_id is not None else '')+')')
            args += [platform,keyword] if platform else [keyword]
            if task_id is not None:args.append(task_id)
        if platform in ('baidu',None):
            if not include_duplicates:clauses.append('NOT EXISTS (SELECT 1 FROM baidu_merges bm WHERE bm.post_id=p.id)')
        if platform!='baidu' and not include_duplicates:
            clauses.append('p.duplicate_of IS NULL')
        from .opinion.query import recognition_clause
        recognized=recognition_clause(recognition,'p.id')
        if recognized:clauses.append(recognized)
        return source,' AND '.join(clauses),args

    def posts(self, platform, page=1, page_size=20, task_id=None, q='', include_duplicates=False, summary=False,keyword='',recognition='all'):
        if platform=='baidu' and task_id is not None and self.baidu_results.has_snapshot(task_id):
            return self.baidu_results.posts(task_id,page,page_size,q,include_duplicates,summary,keyword=keyword,recognition=recognition)
        source,where,args=self.post_query(platform,task_id,q,include_duplicates,keyword,recognition)
        columns='p.id,p.platform,p.title,p.content,p.author,p.published_at,p.crawled_at,p.duplicate_of' if summary else 'p.*'
        if summary: columns+=",json_extract(p.data,'$.media') AS media"
        with self.connect() as db:
            db.execute('BEGIN')
            total=db.execute('SELECT COUNT(*) FROM '+source+' WHERE '+where,args).fetchone()[0]
            page=min(page,max(1,(total+page_size-1)//page_size))
            items=[self.row(r) for r in db.execute('SELECT '+columns+' FROM '+source+' WHERE '+where+' ORDER BY p.id DESC LIMIT ? OFFSET ?',args+[page_size,(page-1)*page_size])]
            if platform=='baidu':
                from .baidu_queries import enrich
                enrich(db,items)
            self.opinion.enrich(db,items)
            if summary:
                for item in items:item.update(title=(item.get('title') or '')[:240],content=(item.get('content') or '')[:300])
        return {'items':items,'total':total,'page':page}

    def keywords(self,platform,q='',page=1,page_size=50):
        where=['t.platform=?',"t.keyword<>''"];args=[platform]
        linked='EXISTS (SELECT 1 FROM task_posts tp WHERE tp.task_id=t.id)'
        if platform=='baidu':linked='('+linked+' OR EXISTS (SELECT 1 FROM baidu_search_pages bp WHERE bp.task_id=t.id))'
        where.append(linked)
        if q:where.append('INSTR(t.keyword,?)>0');args.append(q)
        grouped='SELECT t.keyword,MAX(t.id) AS latest_task FROM tasks t WHERE '+' AND '.join(where)+' GROUP BY t.keyword'
        with self.connect() as db:
            db.execute('BEGIN')
            total=db.execute('SELECT COUNT(*) FROM ('+grouped+') keyword_choices',args).fetchone()[0]
            page=min(page,max(1,(total+page_size-1)//page_size))
            rows=db.execute(grouped+' ORDER BY latest_task DESC,t.keyword LIMIT ? OFFSET ?',args+[page_size,(page-1)*page_size])
            return {'items':[{'keyword':row['keyword']} for row in rows],'total':total,'page':page}

    def post(self, post_id):
        with self.connect() as db:
            row=self.row(db.execute('SELECT * FROM media_post_records WHERE id=?',(post_id,)).fetchone())
            if row and row['platform']=='baidu':
                from .baidu_queries import enrich
                enrich(db,[row])
            if row:self.opinion.enrich(db,[row])
            return row
