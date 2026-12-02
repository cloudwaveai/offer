"""Versioned Baidu page metadata, separate from collected post counts."""
import json
import time
from urllib.parse import parse_qs, urlsplit


def search_identity(url):
    parsed=urlsplit(url)
    if (parsed.scheme!='https' or parsed.netloc!='www.baidu.com' or parsed.path!='/s'
            or parsed.username or parsed.password): raise ValueError('相关搜索来源不是百度搜索页')
    query=parse_qs(parsed.query)
    keyword=(query.get('wd') or query.get('word') or [''])[0]
    offset=int(query.get('pn',['0'])[0])
    if not keyword or not 0<=offset<=1000: raise ValueError('百度搜索页身份无效')
    return keyword,offset


class RelatedSearchStore:
    def __init__(self,store):
        self.store=store
        if store.is_mysql:return
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS media_schema_migrations (version TEXT PRIMARY KEY, applied_at REAL NOT NULL)')
            if not db.execute("SELECT 1 FROM media_schema_migrations WHERE version='baidu-related-v1'").fetchone():
                db.execute('''CREATE TABLE baidu_search_pages (
                    task_id INTEGER NOT NULL REFERENCES tasks(id), page_offset INTEGER NOT NULL,
                    keyword TEXT NOT NULL, page_url TEXT NOT NULL, captured_at REAL NOT NULL,
                    related_json TEXT NOT NULL, PRIMARY KEY(task_id,page_offset))''')
                db.execute("INSERT INTO media_schema_migrations VALUES ('baidu-related-v1',?)",(time.time(),))

    def ingest_page(self,task_id,snapshot,records):
        keyword,offset=search_identity(snapshot['url'])
        if type(snapshot.get('page')) is not int or snapshot['page']!=offset: raise ValueError('百度页码不一致')
        values=snapshot.get('related_searches',[])
        if not isinstance(values,list) or len(values)>100: raise ValueError('相关搜索数量无效')
        cleaned=[];seen=set();positions={}
        for item in values:
            if not isinstance(item,dict):raise ValueError('相关搜索词条格式无效')
            term=str(item.get('term') or '').strip();url=str(item.get('url') or '')
            region=item.get('region');position=item.get('position')
            section=item.get('section','related_search')
            link_term,_=search_identity(url)
            if (not term or len(term)>200 or term!=link_term or region not in ('right','bottom','inline') or
                    section not in ('related_search','people_also_search') or
                    type(position) is not int or position<1): raise ValueError('相关搜索词条无效')
            if (region,section,term) in seen: continue
            seen.add((region,section,term));group=(region,section)
            positions[group]=positions.get(group,0)+1
            if position!=positions[group]: raise ValueError('相关搜索顺序无效')
            cleaned.append(dict(term=term,url=url,region=region,section=section,position=position))
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            task=db.execute('SELECT platform,keyword,status,cancel_requested FROM tasks WHERE id=?',(task_id,)).fetchone()
            if task is None or task['platform']!='baidu' or task['keyword']!=keyword: raise ValueError('百度任务身份不一致')
            if task['status']!='running' or task['cancel_requested']: raise ValueError('任务已停止，未写入新页面')
            records=[{**row,'search_offset':offset} for row in records]
            self.store.ingest(task_id,records,db=db)
            db.execute('''INSERT INTO baidu_search_pages VALUES (?,?,?,?,?,?)
                ON CONFLICT(task_id,page_offset) DO UPDATE SET
                page_url=excluded.page_url,captured_at=excluded.captured_at,related_json=excluded.related_json''',
                (task_id,offset,keyword,snapshot['url'],time.time(),json.dumps(cleaned,ensure_ascii=False)))
            self.store.baidu_results.capture(task_id,offset,records,db)

    def query(self,task_id=None,q='',keyword=''):
        where=['1=1'];args=[]
        if task_id is not None: where.append('p.task_id=?');args.append(task_id)
        if keyword:where.append('p.keyword=?');args.append(keyword)
        if q: where.append("(p.term LIKE ? OR p.keyword LIKE ?)" if self.store.is_mysql else "(json_extract(j.value,'$.term') LIKE ? OR p.keyword LIKE ?)");args+=['%'+q+'%']*2
        source='baidu_related_records p' if self.store.is_mysql else 'baidu_search_pages p,json_each(p.related_json) j'
        return source,' AND '.join(where),args

    def list(self,task_id=None,q='',page=1,page_size=20,deduplicate=True,keyword=''):
        source,where,args=self.query(task_id,q,keyword)
        with self.store.connect() as db:
            db.execute('BEGIN')
            occurrences=db.execute('SELECT COUNT(*) FROM '+source+' WHERE '+where,args).fetchone()[0]
            if deduplicate:
                from .media_related_queries import grouped
                prefix,_,parameters=grouped(self,task_id,q,keyword)
                total=db.execute(prefix+' SELECT COUNT(*) FROM counts',parameters).fetchone()[0]
            else:total=occurrences
            page=min(page,max(1,(total+page_size-1)//page_size))
            read=self.summary_rows if deduplicate else self.rows
            items=[dict(row) for row in read(db,task_id,q,limit=page_size,offset=(page-1)*page_size,keyword=keyword)]
            page_where=['1=1'];page_args=[]
            if task_id is not None:page_where.append('task_id=?');page_args.append(task_id)
            if keyword:page_where.append('keyword=?');page_args.append(keyword)
            pages=db.execute('SELECT COUNT(*) FROM baidu_search_pages WHERE '+' AND '.join(page_where),page_args).fetchone()[0]
        return dict(items=items,total=total,page=page,pages_captured=pages,occurrences_total=occurrences)

    def summary_rows(self,db,task_id=None,q='',limit=None,offset=0,keyword=''):
        from .media_related_queries import grouped,summary
        prefix,sql,args=grouped(self,task_id,q,keyword)
        if limit is not None:sql+=' LIMIT ? OFFSET ?';args=[*args,limit,offset]
        for row in getattr(db,'stream',db.execute)(prefix+sql,args):yield summary(row)

    def occurrences(self,keyword,term,task_id=None,page=1,page_size=20):
        from .media_related_queries import appearances
        sql,args=appearances(self,task_id)
        prefix='WITH appearances AS ('+sql+') '
        where=' WHERE keyword=? AND term=?';args=[*args,keyword,term]
        with self.store.connect() as db:
            db.execute('BEGIN')
            total=db.execute(prefix+'SELECT COUNT(*) FROM appearances'+where,args).fetchone()[0]
            page=min(page,max(1,(total+page_size-1)//page_size))
            rows=db.execute(prefix+'SELECT * FROM appearances'+where+
                ' ORDER BY captured_at DESC,task_id DESC,page_offset,region DESC,section,position LIMIT ? OFFSET ?',
                [*args,page_size,(page-1)*page_size])
            return dict(items=[dict(row) for row in rows],total=total,page=page)

    def rows(self,db,task_id=None,q='',limit=None,offset=0,keyword=''):
        from .media_related_queries import appearances
        sql,args=appearances(self,task_id,q,keyword)
        sql+=' ORDER BY task_id DESC,page_offset,region DESC,section,position'
        if limit is not None: sql+=' LIMIT ? OFFSET ?';args += [limit,offset]
        return db.execute(sql,args)
