"""Versioned assessments and compare-and-set job ownership, without network calls."""
import json
from pathlib import Path
import time
from uuid import uuid4
from .contracts import content_hash, input_snapshot


def encode(value):return json.dumps(value,ensure_ascii=False)


class OpinionRepository:
    def __init__(self,store):
        self.store=store;self.root=Path(store.path).resolve().parent
        if store.is_mysql:return
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM media_schema_migrations WHERE version='opinion-v1'").fetchone():
                sql=Path(__file__).resolve().parents[1]/'migrations/sqlite/001_opinion.sql'
                for statement in sql.read_text(encoding='utf-8').split(';'):
                    if statement.strip():db.execute(statement)
                db.execute('INSERT INTO media_schema_migrations VALUES (?,?)',('opinion-v1',time.time()))

    def enqueue(self,db,row,origin,force=False):
        key=content_hash(row);post_id=row['id']
        if origin!='manual' and db.execute("SELECT 1 FROM opinion_jobs WHERE post_id=? AND status='done' LIMIT 1",(post_id,)).fetchone():
            return False
        prior=db.execute('SELECT status,origin FROM opinion_jobs WHERE post_id=? AND input_hash=?',(post_id,key)).fetchone()
        if prior and not force:
            if prior['status'] in ('pending','running','done'):
                if prior['status']=='pending' and prior['origin']=='auto' and origin!='auto':
                    db.execute('UPDATE opinion_jobs SET origin=? WHERE post_id=? AND input_hash=?',(origin,post_id,key))
                    return True
                return False
            if origin=='auto':return False
        values=(uuid4().hex,origin,'pending',encode(input_snapshot(row)),'',time.time(),'','', '{}',post_id,key)
        if prior:
            db.execute('''UPDATE opinion_jobs SET token=?,origin=?,status=?,input_json=?,prompt_text=?,requested_at=?,
                result_json=?,error=?,model_json=?,started_at=NULL,finished_at=NULL,risk_level='',is_negative=0
                WHERE post_id=? AND input_hash=?''',values)
        else:
            db.execute('''INSERT INTO opinion_jobs(token,origin,status,input_json,prompt_text,requested_at,
                result_json,error,model_json,post_id,input_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',values)
        return True

    def on_ingest(self,db,task_id):
        from .settings import OpinionSettings
        import logging
        try:enabled=OpinionSettings(self.root).load()['auto_enabled']
        except (OSError,ValueError):
            logging.getLogger(__name__).warning('Automatic opinion analysis unavailable: settings unreadable')
            return
        if not enabled:return
        for row in db.execute('''SELECT p.* FROM media_post_records p JOIN task_posts t ON t.post_id=p.id
            WHERE t.task_id=? AND p.duplicate_of IS NULL AND NOT EXISTS
            (SELECT 1 FROM baidu_merges m WHERE m.post_id=p.id) ORDER BY p.id''',(task_id,)).fetchall():
            self.enqueue(db,self.store.row(row),'auto')

    def recover(self):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE opinion_jobs SET status='failed',error='上次AI分析中断，请手动重判',finished_at=? WHERE status='running'",(time.time(),))
            db.execute("UPDATE opinion_batches SET status='pending' WHERE status='running'")

    def claim(self,auto_enabled,prompt,exclude=()):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""UPDATE opinion_jobs SET status='skipped',error='',finished_at=?
                WHERE status='pending' AND origin<>'manual' AND post_id IN
                (SELECT post_id FROM (SELECT DISTINCT post_id FROM opinion_jobs WHERE status='done') completed_posts)""",(time.time(),))
            where="status='pending' AND (origin<>'auto' OR ?=1)";args=[int(auto_enabled)]
            where+=" AND (origin='manual' OR NOT EXISTS (SELECT 1 FROM opinion_jobs busy WHERE busy.post_id=opinion_jobs.post_id AND busy.status='running'))"
            if exclude:
                where+=' AND post_id NOT IN ('+','.join('?' for _ in exclude)+')'
                args.extend(post_id for post_id,_ in exclude)
            row=db.execute('SELECT * FROM opinion_jobs WHERE '+where+"""
                ORDER BY CASE WHEN requested_at<=? THEN 0 WHEN origin='manual' THEN 1 WHEN origin='auto' THEN 2 ELSE 3 END,
                requested_at,post_id LIMIT 1""",[*args,time.time()-60]).fetchone()
            if row is None:return None
            db.execute("UPDATE opinion_jobs SET status='running',started_at=?,prompt_text=? WHERE post_id=? AND input_hash=? AND token=?",
                (time.time(),prompt,row['post_id'],row['input_hash'],row['token']))
            return dict(row)|{'status':'running','prompt_text':prompt}

    def pending_backfill(self):
        with self.store.connect() as db:
            return db.execute("SELECT COUNT(*) FROM opinion_jobs WHERE status='pending' AND origin='backfill'").fetchone()[0]

    def finish(self,job,result=None,metadata=None,error=''):
        with self.store.connect() as db:
            return bool(db.execute('''UPDATE opinion_jobs SET status=?,result_json=?,model_json=?,error=?,finished_at=?,
                risk_level=?,is_negative=? WHERE post_id=? AND input_hash=? AND token=? AND status='running' ''',
                ('failed' if error else 'done',encode(result) if result is not None else '',encode(metadata or {}),error[:500],
                 time.time(),result['risk_level'] if result else '',int(result['is_negative']) if result else 0,
                 job['post_id'],job['input_hash'],job['token'])).rowcount)

    def set_prompt(self,job,prompt):
        with self.store.connect() as db:
            return bool(db.execute("UPDATE opinion_jobs SET prompt_text=? WHERE post_id=? AND input_hash=? AND token=? AND status='running'",
                (prompt,job['post_id'],job['input_hash'],job['token'])).rowcount)

    @staticmethod
    def public(row):
        if not row:return {'status':'unanalysed','result':None,'error':''}
        return {'status':row['status'],'result':json.loads(row['result_json']) if row['result_json'] else None,
                'error':row['error'],'analysed_at':row['finished_at'],'model':json.loads(row['model_json']),
                'input_hash':row['input_hash']}

    def enrich(self,db,rows):
        if not rows:return rows
        keys=list(dict.fromkeys((row['id'],content_hash(row)) for row in rows))
        where=' OR '.join('(post_id=? AND input_hash=?)' for _ in keys)
        jobs={(r['post_id'],r['input_hash']):r for r in db.execute('''SELECT post_id,input_hash,status,result_json,error,
            model_json,finished_at FROM opinion_jobs WHERE '''+where,[value for key in keys for value in key])}
        ids=list(dict.fromkeys(row['id'] for row in rows))
        query="""SELECT * FROM (SELECT post_id,input_hash,status,result_json,error,model_json,finished_at,
            ROW_NUMBER() OVER (PARTITION BY post_id ORDER BY finished_at DESC,input_hash) AS completed_rank
            FROM opinion_jobs WHERE status='done' AND post_id IN ("""+','.join('?' for _ in ids)+')) completed WHERE completed_rank=1'
        previous={job['post_id']:job for job in db.execute(query,ids)}
        for row in rows:
            current=jobs.get((row['id'],content_hash(row)))
            if current is None or current['status']=='skipped':current=previous.get(row['id'])
            row['ai_analysis']=self.public(current)
            row['ai_analysis']['input_changed']=bool(current and current['input_hash']!=content_hash(row))
            row['ai_analysis']['has_completed']=row['id'] in previous
        return rows

    def summary(self):
        with self.store.connect() as db:
            counts={row['status']:row['n'] for row in db.execute('SELECT status,COUNT(*) AS n FROM opinion_jobs GROUP BY status')}
            batches=[dict(row) for row in db.execute('''SELECT id,status,total,scanned,queued,error,created_at,finished_at
                FROM opinion_batches ORDER BY created_at DESC LIMIT 5''')]
        return {'counts':counts,'batches':batches}
