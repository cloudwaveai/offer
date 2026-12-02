"""Baidu article identity, aliases and immutable per-search hits."""
import hashlib
import json
import time
from .baidu_identity import evidence, canonical_url
from .baidu_similarity import save_version
from .baidu_storage import metadata
from .media_legacy import dedup, entity


class BaiduStore:
    def __init__(self,store):
        self.store=store
        if store.is_mysql:return
        from .baidu_migration import initialize
        from .baidu_storage import initialize as initialize_storage
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE');initialize(db,self,time.time())
            initialize_storage(db,time.time())

    @staticmethod
    def canonical(db,post_id):
        found=db.execute('SELECT canonical_post_id FROM baidu_merges WHERE post_id=?',(post_id,)).fetchone()
        return found[0] if found else post_id

    def _merge(self,db,winner,loser):
        if winner==loser:return
        db.execute('UPDATE baidu_merges SET canonical_post_id=? WHERE canonical_post_id=?',(winner,loser))
        db.execute('INSERT INTO baidu_merges VALUES (?,?) ON CONFLICT(post_id) DO UPDATE SET canonical_post_id=excluded.canonical_post_id',(loser,winner))
        for table in ('baidu_keys','baidu_aliases'):db.execute('UPDATE '+table+' SET post_id=? WHERE post_id=?',(winner,loser))
        db.execute('INSERT OR IGNORE INTO task_posts SELECT old_link.task_id,? FROM task_posts old_link WHERE old_link.post_id=?',(winner,loser))
        previous=db.execute('SELECT first_seen,last_seen,seen_count FROM baidu_articles WHERE post_id=?',(loser,)).fetchone()
        db.execute('''UPDATE baidu_articles SET first_seen=MIN(first_seen,?),last_seen=MAX(last_seen,?),
            seen_count=seen_count+? WHERE post_id=?''',(previous['first_seen'],previous['last_seen'],previous['seen_count'],winner))

    @staticmethod
    def key(db,value):
        return db.identity_key(value) if getattr(db,'dialect',None)=='mysql' else value

    def resolve(self,db,meta,existing=None):
        roots={existing} if existing else set()
        primary=db.execute('SELECT post_id FROM baidu_keys WHERE `key`=?',(self.key(db,meta['key']),)).fetchone()
        if primary:roots.add(primary[0])
        for url in meta['aliases']:
            normalized=canonical_url(url)
            row=db.execute('''SELECT a.* FROM baidu_keys k JOIN baidu_articles a ON a.post_id=k.post_id WHERE k.`key`=?''',(self.key(db,'url:'+normalized),)).fetchone()
            if row and (normalized==meta['canonical_url'] or row['identity_kind']=='redirect' or row['identity_key']==meta['key']):roots.add(row['post_id'])
        if not roots:return None
        roots={self.canonical(db,key) for key in roots};winner=min(roots)
        for loser in sorted(roots-{winner}):self._merge(db,winner,loser)
        return winner

    def _article(self,db,post_id,meta,now):
        db.execute('''INSERT OR IGNORE INTO baidu_articles(post_id,identity_key,identity_kind,canonical_url,first_seen,last_seen)
            VALUES (?,?,?,?,?,?)''',(post_id,meta['key'],meta['kind'],meta['canonical_url'],now,now))

    def bind(self,db,post_id,meta):
        current=db.execute('SELECT * FROM baidu_articles WHERE post_id=?',(post_id,)).fetchone()
        if {'redirect':0,'url':1,'article':2}[meta['kind']]>{'redirect':0,'url':1,'article':2}[current['identity_kind']]:
            db.execute('UPDATE baidu_articles SET identity_key=?,identity_kind=?,canonical_url=? WHERE post_id=?',
                (meta['key'],meta['kind'],meta['canonical_url'],post_id))
        keys=[meta['key'],*('url:'+canonical_url(url) for url in meta['aliases'])]
        for key in keys:db.execute('INSERT OR IGNORE INTO baidu_keys (`key`,post_id) VALUES (?,?)',(self.key(db,key),post_id))
        for url in meta['aliases']:
            owner=db.execute('SELECT post_id FROM baidu_keys WHERE `key`=?',(self.key(db,'url:'+canonical_url(url)),)).fetchone()
            if owner and owner[0]==post_id:db.execute('INSERT OR IGNORE INTO baidu_aliases (url,post_id) VALUES (?,?)',(url,post_id))

    def index_existing(self,db,row):
        data=json.loads(row['data'])
        item={**data,'title':row['title'],'content':row['content'],'source_url':row['source_url']}
        try:meta=evidence(item)
        except ValueError:return  # Invalid legacy links remain untouched, without invented identity.
        self._article(db,row['id'],meta,row['crawled_at'])
        root=self.resolve(db,meta,row['id']);self.bind(db,root,meta)
        version=save_version(db,root,item,row['crawled_at'])
        current=db.execute('SELECT crawled_at FROM posts WHERE id=?',(root,)).fetchone()
        if row['crawled_at']>=current['crawled_at']:
            db.execute('''UPDATE posts SET title=?,content=?,author=?,source_url=?,published_at=?,crawled_at=?,fingerprint=?,data=? WHERE id=?''',
                (row['title'],row['content'],row['author'],row['source_url'],row['published_at'],row['crawled_at'],
                 dedup.fingerprint_hex(row['content']),row['data'],root))
            db.execute('UPDATE baidu_articles SET latest_version_id=? WHERE post_id=?',(version,root))

    def record_occurrence(self,db,task_id,post_id,item,captured_at,legacy=0,fingerprint=None):
        article=db.execute('SELECT * FROM baidu_articles WHERE post_id=?',(post_id,)).fetchone()
        moment=captured_at if captured_at is not None else article['last_seen']
        version=save_version(db,post_id,item,moment,fingerprint)
        position=item.get('search_rank');offset=item.get('search_offset',-1)
        position=position if type(position) is int and position>0 else None
        offset=offset if type(offset) is int and -1<=offset<=1000 else -1
        key=hashlib.sha256(evidence(item)['key'].encode()).hexdigest()
        cursor=db.execute('''INSERT OR IGNORE INTO baidu_occurrences(task_id,post_id,version_id,page_offset,position,
            source_key,source_url,data,captured_at,legacy) VALUES (?,?,?,?,?,?,?,?,?,?)''',
            (task_id,post_id,version,offset,position,key,item['source_url'],json.dumps(metadata(item),ensure_ascii=False),captured_at,legacy))
        if not cursor.rowcount and item.get('media'):
            current=db.execute('SELECT status FROM tasks WHERE id=?',(task_id,)).fetchone()
            if current and current[0]=='running':
                occurrence=db.execute('''SELECT id,data FROM baidu_occurrences WHERE task_id=? AND page_offset=?
                    AND source_key=? AND (position=? OR (position IS NULL AND ? IS NULL))''',
                    (task_id,offset,key,position,position)).fetchone()
                if occurrence:
                    from .media_assets import merge_saved_media
                    old=json.loads(occurrence['data']);incoming={'media':item['media']}
                    merge_saved_media(old,incoming)
                    db.execute('UPDATE baidu_occurrences SET data=? WHERE id=?',
                               (json.dumps({**old,'media':incoming['media']},ensure_ascii=False),occurrence['id']))
        db.execute('''UPDATE baidu_articles SET seen_count=seen_count+?,
            latest_version_id=CASE WHEN ?>=last_seen THEN ? ELSE latest_version_id END,
            first_seen=MIN(first_seen,?),last_seen=MAX(last_seen,?) WHERE post_id=?''',
            (cursor.rowcount,moment,version,moment,moment,post_id))
        return version

    def _save(self,db,task,item):
        meta=evidence(item);now=time.time();post_id=self.resolve(db,meta)
        created=post_id is None
        prior=db.execute('SELECT content,fingerprint,data FROM media_post_records WHERE id=?',(post_id,)).fetchone() if post_id else None
        if prior:
            from .media_assets import merge_saved_media
            merge_saved_media(json.loads(prior['data']),item)
        fingerprint=prior['fingerprint'] if prior and prior['content']==item['content'] else dedup.fingerprint_hex(item['content'])
        if created:
            pid=hashlib.sha256(meta['key'].encode()).hexdigest()
            cursor=db.execute('''INSERT INTO posts(platform,platform_id,title,content,author,source_url,crawled_at,
                sentiment,sentiment_score,fingerprint,data) VALUES ('baidu',?,?,?,?,?,?,'',0,?,?)''',
                (pid,'','',item.get('author',''),item['source_url'],now,
                 fingerprint,json.dumps(metadata(item),ensure_ascii=False)))
            post_id=cursor.lastrowid;self._article(db,post_id,meta,now)
        self.bind(db,post_id,meta)
        source_url=item['source_url']
        if meta['kind']=='redirect':
            current=db.execute('SELECT p.source_url,a.identity_kind FROM posts p JOIN baidu_articles a ON a.post_id=p.id WHERE p.id=?',(post_id,)).fetchone()
            if current['identity_kind']!='redirect':source_url=current['source_url']
        db.execute('''UPDATE posts SET title=?,content=?,author=?,source_url=?,published_at=?,crawled_at=?,
            data=?,fingerprint=?,duplicate_of=NULL WHERE id=?''',('','',item.get('author',''),
            source_url,item.get('published_at'),now,json.dumps(metadata(item),ensure_ascii=False),fingerprint,post_id))
        fp=int(fingerprint,16)
        for dependent in db.execute('SELECT id,fingerprint FROM posts WHERE duplicate_of=?',(post_id,)).fetchall():
            if len(item['content'])<30 or dedup.hamming(fp,int(dependent['fingerprint'],16))>3:
                db.execute('UPDATE posts SET duplicate_of=NULL WHERE id=?',(dependent['id'],))
        self.record_occurrence(db,task['id'],post_id,item,now,fingerprint=fingerprint)
        linked=db.execute('INSERT OR IGNORE INTO task_posts VALUES (?,?)',(task['id'],post_id)).rowcount
        return linked,int(created and linked),int(not created and linked)

    def ingest(self,db,task,records):
        options=json.loads(task['options']);added=saved=duplicates=irrelevant=0
        for raw in records:
            content=str(raw.get('content') or raw.get('title') or '').strip()
            if not content or not raw.get('source_url'):continue
            try:evidence(raw)
            except ValueError:continue
            if options.get('strict_entity',True) and not entity.match_company(content,task['keyword'],options.get('aliases',[])):
                irrelevant+=1;continue
            count,new,repeat=self._save(db,task,{**raw,'content':content})
            added+=count;saved+=new;duplicates+=repeat
        db.execute('UPDATE tasks SET collected=collected+?,saved=saved+?,duplicates=duplicates+?,irrelevant=irrelevant+? WHERE id=?',
            (added,saved,duplicates,irrelevant,task['id']))
        return added

    def occurrences(self,post_id,page=1,page_size=20):
        from .baidu_queries import occurrences
        return occurrences(self,post_id,page,page_size)
