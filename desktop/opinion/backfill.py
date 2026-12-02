"""Durable, bounded scanning of a frozen local result scope."""
import json
import time
from uuid import uuid4


class Backfill:
    def __init__(self,store):self.store=store

    @staticmethod
    def normalize(scope):
        scope={key:value for key,value in scope.items() if value is not None and value!=''}
        if scope.get('recognition')=='all':scope.pop('recognition')
        if 'post_ids' in scope:
            ids=scope['post_ids']
            if not isinstance(ids,list) or not 1<=len(ids)<=1000 or any(type(i) is not int or i<1 for i in ids):
                raise ValueError('请选择1至1000条记录')
            scope['post_ids']=sorted(set(ids))
        return scope

    def query(self,db,scope,eligible=False):
        platform=scope.get('platform');task=scope.get('task_id')
        if task is not None:
            current=db.execute('SELECT platform FROM tasks WHERE id=?',(task,)).fetchone()
            if current is None:raise KeyError('任务不存在')
            if platform and current['platform']!=platform:raise ValueError('任务不属于所选平台')
            platform=current['platform']
        snapshot=platform=='baidu' and task is not None and db.execute('SELECT 1 FROM baidu_page_results WHERE task_id=? LIMIT 1',(task,)).fetchone() is not None
        if snapshot:
            prefix,where,args=self.store.baidu_results.record_query(task,scope.get('q',''),False,scope.get('keyword',''),scope.get('recognition','all'))
            source='snapshots';ident="CAST(json_extract(value,'$.id') AS "+('UNSIGNED' if self.store.is_mysql else 'INTEGER')+')'
        else:
            prefix='';ident='p.id'
            source,where,args=self.store.post_query(platform,task,scope.get('q',''),False,scope.get('keyword',''),scope.get('recognition','all'))
        if scope.get('post_ids'):
            where+=' AND '+ident+' IN ('+','.join('?' for _ in scope['post_ids'])+')';args+=scope['post_ids']
        if eligible:
            where+=" AND NOT EXISTS (SELECT 1 FROM opinion_jobs skip_job WHERE skip_job.post_id="+ident+" AND (skip_job.status IN ('done','running') OR (skip_job.status='pending' AND skip_job.origin<>'auto')))"
        return prefix,source,where,args,ident,snapshot

    def rows(self,db,scope,cursor=0,upper=None):
        prefix,source,where,args,ident,snapshot=self.query(db,scope,eligible=True)
        where+=' AND '+ident+'>?';args.append(cursor)
        if upper is not None:where+=' AND '+ident+'<=?';args.append(upper)
        rows=db.execute(prefix+' SELECT '+('value' if snapshot else 'p.*')+' FROM '+source+' WHERE '+where+' ORDER BY '+ident+' LIMIT 100',args)
        return [self.store.row(json.loads(row[0]) if snapshot else row) for row in rows]

    def describe(self,db,scope):
        scope=self.normalize(scope)
        requested=scope.pop('max_id',None)
        upper=db.execute('SELECT COALESCE(MAX(id),0) FROM posts').fetchone()[0]
        if requested is not None:
            if type(requested) is not int or requested<0:raise ValueError('范围上界无效')
            upper=min(upper,requested)
        prefix,source,where,args,ident,_=self.query(db,scope)
        matched=db.execute(prefix+' SELECT COUNT(*) FROM '+source+' WHERE '+where+' AND '+ident+'<=?',[*args,upper]).fetchone()[0]
        if 'post_ids' in scope and matched!=len(scope['post_ids']):raise ValueError('所选记录不属于当前筛选范围，请重新选择')
        prefix,source,where,args,ident,_=self.query(db,scope,eligible=True)
        total=db.execute(prefix+' SELECT COUNT(*) FROM '+source+' WHERE '+where+' AND '+ident+'<=?',[*args,upper]).fetchone()[0]
        return {'scope':scope,'total':total,'matched':matched,'skipped':matched-total,'max_id':upper}

    def preview(self,scope):
        with self.store.connect() as db:
            db.execute('BEGIN')
            return self.describe(db,scope)

    def create(self,scope):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            description=self.describe(db,scope);scope=description['scope'];upper=description['max_id'];total=description['total']
            if not total:return {'id':None,'status':'done','total':0,'queued':0,'scanned':0,'max_id':upper}
            encoded=json.dumps(scope,sort_keys=True,ensure_ascii=False)
            existing=db.execute("SELECT * FROM opinion_batches WHERE filters_json=? AND max_id=? AND status IN ('pending','running')",
                (encoded,upper)).fetchone()
            if existing:return dict(existing)
            key=uuid4().hex;now=time.time()
            db.execute('''INSERT INTO opinion_batches(id,filters_json,max_id,total,status,created_at)
                VALUES (?,?,?,?,'pending',?)''',(key,encoded,upper,total,now))
            return dict(db.execute('SELECT * FROM opinion_batches WHERE id=?',(key,)).fetchone())

    def scan_one(self):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            batch=db.execute("SELECT * FROM opinion_batches WHERE status IN ('pending','running') ORDER BY created_at LIMIT 1").fetchone()
            if batch is None:return False
            try:rows=self.rows(db,json.loads(batch['filters_json']),batch['cursor_id'],batch['max_id'])
            except (KeyError,ValueError):
                db.execute("UPDATE opinion_batches SET status='failed',error='补齐范围已失效，请重新选择',finished_at=? WHERE id=?",(time.time(),batch['id']))
                return True
            queued=sum(self.store.opinion.enqueue(db,row,'backfill') for row in rows)
            done=len(rows)<100
            db.execute('''UPDATE opinion_batches SET cursor_id=?,scanned=scanned+?,queued=queued+?,status=?,finished_at=? WHERE id=?''',
                (max((row['id'] for row in rows),default=batch['cursor_id']),len(rows),queued,
                 'done' if done else 'running',time.time() if done else None,batch['id']))
            return True
