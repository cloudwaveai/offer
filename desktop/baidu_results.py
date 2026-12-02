"""Durable per-task Baidu results and local archive status."""
import json
from pathlib import Path
import time

from .result_archive import write_archive


class BaiduResultsStore:
    def __init__(self,store):
        self.store=store
        self.root=Path(store.path).resolve().parent
        if store.is_mysql:return
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM media_schema_migrations WHERE version='baidu-results-v1'").fetchone():
                db.execute('''CREATE TABLE baidu_page_results (
                    task_id INTEGER NOT NULL,page_offset INTEGER NOT NULL,records_json TEXT NOT NULL,
                    captured_at REAL NOT NULL,PRIMARY KEY(task_id,page_offset),
                    FOREIGN KEY(task_id,page_offset) REFERENCES baidu_search_pages(task_id,page_offset))''')
                db.execute('''CREATE TABLE baidu_result_archives (
                    task_id INTEGER PRIMARY KEY REFERENCES tasks(id),state TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',updated_at REAL NOT NULL)''')
                db.execute("INSERT INTO media_schema_migrations VALUES ('baidu-results-v1',?)",(time.time(),))

    def capture(self,task_id,offset,records,db):
        prior=db.execute('SELECT records_json FROM baidu_page_results WHERE task_id=? AND page_offset=?',(task_id,offset)).fetchone()
        saved=[self.store.row(item) for item in json.loads(prior[0])] if prior else []
        seen={self.store.baidu.canonical(db,row['id']) for row in saved}
        from .baidu_queries import snapshot_rows
        for row in snapshot_rows(self.store.baidu,db,task_id,offset):
            if row['id'] not in seen:saved.append(row);seen.add(row['id'])
        if prior:
            db.execute('UPDATE baidu_page_results SET records_json=? WHERE task_id=? AND page_offset=?',
                       (json.dumps(saved,ensure_ascii=False),task_id,offset))
        else:
            db.execute('INSERT INTO baidu_page_results VALUES (?,?,?,?)',
                       (task_id,offset,json.dumps(saved,ensure_ascii=False),time.time()))

    def read(self,task_id):
        with self.store.connect() as db:
            db.execute('BEGIN')
            task=self.store.row(db.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone())
            if task is None:raise KeyError('任务不存在')
            if task['platform']!='baidu':raise ValueError('此结果包仅用于百度任务')
            pages=[];results=[];seen=set();snapshot_pages=0
            snapshots={}
            for item in db.execute('SELECT page_offset,value FROM baidu_snapshot_records WHERE task_id=? ORDER BY page_offset',(task_id,)):
                snapshots.setdefault(item['page_offset'],[]).append(self.store.row(json.loads(item['value'])))
            for row in db.execute('''SELECT p.*,r.records_json,r.captured_at AS results_captured_at FROM baidu_search_pages p
                LEFT JOIN baidu_page_results r ON r.task_id=p.task_id AND r.page_offset=p.page_offset
                WHERE p.task_id=? ORDER BY p.page_offset''',(task_id,)):
                snapshot_pages+=int(row['records_json'] is not None)
                page_results=snapshots.get(row['page_offset'],[])
                pages.append(dict(page_offset=row['page_offset'],page_url=row['page_url'],captured_at=row['captured_at'],
                    results_captured_at=row['results_captured_at'],snapshot_saved=row['records_json'] is not None))
                for item in page_results:
                    root=self.store.baidu.canonical(db,item['id'])
                    if root not in seen:results.append(item);seen.add(root)
            fallback=0
            for row in db.execute('SELECT p.* FROM task_posts t JOIN media_post_records p ON p.id=t.post_id WHERE t.task_id=? ORDER BY p.id',(task_id,)):
                root=self.store.baidu.canonical(db,row['id'])
                if root not in seen:
                    results.append(self.store.row(row));seen.add(root);fallback+=1
            related=[dict(row) for row in self.store.related.rows(db,task_id)]
            from .baidu_queries import enrich
            enrich(db,results)
        complete=bool(pages) and snapshot_pages==len(pages) and fallback==0
        return dict(format_version=1,task=task,pages=pages,results=results,related_searches=related,
            snapshot_complete=complete,legacy_current_record_count=fallback,
            snapshot_source='task_snapshot' if complete else 'legacy_current_records' if fallback else 'no_complete_snapshot')

    def has_snapshot(self,task_id):
        with self.store.connect() as db:
            return db.execute('SELECT 1 FROM baidu_page_results WHERE task_id=? LIMIT 1',(task_id,)).fetchone() is not None

    @staticmethod
    def record_query(task_id,q='',include_duplicates=False,keyword='',recognition='all'):
        sql='''WITH snapshots AS (
            SELECT r.value,ROW_NUMBER() OVER (PARTITION BY
                COALESCE((SELECT canonical_post_id FROM baidu_merges WHERE post_id=json_extract(r.value,'$.id')),
                    json_extract(r.value,'$.id'),json_extract(r.value,'$.platform_id')) ORDER BY r.page_offset) AS snapshot_rank
            FROM baidu_snapshot_records r WHERE r.task_id=?)'''
        clauses=['snapshot_rank=1'];args=[task_id]
        if q:
            clauses.append("(json_extract(value,'$.content') LIKE ? OR json_extract(value,'$.author') LIKE ?)")
            args+=['%'+q+'%']*2
        if keyword:
            clauses.append('EXISTS (SELECT 1 FROM tasks keyword_task WHERE keyword_task.id=? AND keyword_task.keyword=?)')
            args += [task_id,keyword]
        from .opinion.query import recognition_clause
        recognized=recognition_clause(recognition,"json_extract(value,'$.id')")
        if recognized:clauses.append(recognized)
        # Different-source similar snippets remain visible. Identity aliases are grouped above.
        return sql,' AND '.join(clauses),args

    def rows(self,db,task_id,q='',include_duplicates=False,keyword=''):
        sql,where,args=self.record_query(task_id,q,include_duplicates,keyword)
        read=getattr(db,'stream',db.execute)
        order="CAST(json_extract(value,'$.id') AS UNSIGNED)" if self.store.is_mysql else "json_extract(value,'$.id')"
        for row in read(sql+" SELECT value FROM snapshots WHERE "+where+" ORDER BY "+order,args):
            yield self.store.row(json.loads(row[0]))

    def posts(self,task_id,page,page_size,q,include_duplicates,summary,keyword='',recognition='all'):
        sql,where,args=self.record_query(task_id,q,include_duplicates,keyword,recognition)
        columns=['id','platform','title','content','author','published_at','crawled_at','duplicate_of']
        projection=','.join("json_extract(value,'$."+name+"') AS "+name for name in columns) if summary else 'value'
        if summary: projection+=",json_extract(value,'$.data.media') AS media"
        if summary and self.store.is_mysql:
            for name,kind in [('id','UNSIGNED'),('crawled_at','DOUBLE'),('duplicate_of','UNSIGNED')]:
                expression="json_extract(value,'$."+name+"')"
                projection=projection.replace(expression+' AS '+name,'CAST('+expression+' AS '+kind+') AS '+name)
        order="CAST(json_extract(value,'$.id') AS UNSIGNED)" if self.store.is_mysql else "json_extract(value,'$.id')"
        with self.store.connect() as db:
            db.execute('BEGIN')
            total=db.execute(sql+' SELECT COUNT(*) FROM snapshots WHERE '+where,args).fetchone()[0]
            page=min(page,max(1,(total+page_size-1)//page_size))
            rows=db.execute(sql+' SELECT '+projection+' FROM snapshots WHERE '+where+
                ' ORDER BY '+order+' DESC LIMIT ? OFFSET ?',[*args,page_size,(page-1)*page_size])
            items=[self.store.row(row) if summary else self.store.row(json.loads(row[0])) for row in rows]
            from .baidu_queries import enrich
            enrich(db,items)
            self.store.opinion.enrich(db,items)
            if summary:
                for item in items:item.update(title=(item.get('title') or '')[:240],content=(item.get('content') or '')[:300])
        return dict(items=items,total=total,page=page)

    def post(self,task_id,post_id):
        with self.store.connect() as db:
            row=db.execute('''SELECT value FROM baidu_snapshot_records
                WHERE task_id=? AND json_extract(value,'$.id')=? ORDER BY page_offset LIMIT 1''',(task_id,post_id)).fetchone()
            if not row:return None
            result=self.store.row(json.loads(row[0]))
            from .baidu_queries import enrich
            enrich(db,[result]);self.store.opinion.enrich(db,[result]);return result

    def path(self,task_id):
        if type(task_id) is not int or task_id<1:raise ValueError('任务编号无效')
        return self.root/'results'/'baidu'/f'task-{task_id}.zip'

    def info(self,task_id):
        with self.store.connect() as db:
            row=db.execute('SELECT * FROM baidu_result_archives WHERE task_id=?',(task_id,)).fetchone()
        if row is None:return dict(state='not_generated',path='',error='')
        result=dict(row);result['path']=str(self.path(task_id))
        if result['state']=='saved' and not self.path(task_id).is_file():
            result.update(state='missing',error='结果包不存在，可从本地数据重新保存')
        return result

    def mark(self,task_id,state,error=''):
        with self.store.connect() as db:
            db.execute('''INSERT INTO baidu_result_archives VALUES (?,?,?,?) ON CONFLICT(task_id)
                DO UPDATE SET state=excluded.state,error=excluded.error,updated_at=excluded.updated_at''',
                (task_id,state,error,time.time()))

    def archive(self,task_id):
        payload=self.read(task_id)
        if payload['task']['status'] in ('pending','running'):raise ValueError('请先结束或暂停任务，再保存结果包')
        self.mark(task_id,'saving')
        try:
            destination=write_archive(self.path(task_id),payload)
            self.mark(task_id,'saved')
            return destination
        except Exception:
            self.mark(task_id,'error','结果包保存失败，采集数据仍保留在本地数据库')
            raise
