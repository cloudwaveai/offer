"""Versioned, transactional backfill; keep post IDs and historical JSON intact."""
import json

MIGRATION='baidu-identity-v1'
SCHEMA=(
    '''CREATE TABLE baidu_articles(post_id INTEGER PRIMARY KEY REFERENCES posts(id),
       identity_key TEXT NOT NULL,identity_kind TEXT NOT NULL,canonical_url TEXT NOT NULL,
       first_seen REAL NOT NULL,last_seen REAL NOT NULL,seen_count INTEGER NOT NULL DEFAULT 0,
       latest_version_id INTEGER REFERENCES baidu_versions(id))''',
    '''CREATE TABLE baidu_keys(key TEXT PRIMARY KEY,post_id INTEGER NOT NULL REFERENCES posts(id))''',
    '''CREATE TABLE baidu_aliases(url TEXT PRIMARY KEY,post_id INTEGER NOT NULL REFERENCES posts(id))''',
    '''CREATE TABLE baidu_merges(post_id INTEGER PRIMARY KEY REFERENCES posts(id),canonical_post_id INTEGER NOT NULL REFERENCES posts(id),
       CHECK(post_id<>canonical_post_id))''',
    '''CREATE INDEX baidu_merge_root ON baidu_merges(canonical_post_id,post_id)''',
    '''CREATE TABLE baidu_versions(id INTEGER PRIMARY KEY,post_id INTEGER NOT NULL REFERENCES posts(id),
       content_hash TEXT NOT NULL,title TEXT NOT NULL,content TEXT NOT NULL,fingerprint TEXT NOT NULL,
       possible_duplicate_of INTEGER REFERENCES posts(id),similarity_kind TEXT NOT NULL,
       first_seen REAL NOT NULL,last_seen REAL NOT NULL,UNIQUE(post_id,content_hash))''',
    '''CREATE INDEX baidu_version_hash ON baidu_versions(content_hash,id)''',
    '''CREATE TABLE baidu_fingerprint_blocks(block_no INTEGER NOT NULL,block_value INTEGER NOT NULL,
       version_id INTEGER NOT NULL REFERENCES baidu_versions(id),PRIMARY KEY(block_no,block_value,version_id))''',
    '''CREATE TABLE baidu_occurrences(id INTEGER PRIMARY KEY,task_id INTEGER NOT NULL REFERENCES tasks(id),
       post_id INTEGER NOT NULL REFERENCES posts(id),version_id INTEGER NOT NULL REFERENCES baidu_versions(id),
       page_offset INTEGER NOT NULL,position INTEGER,source_key TEXT NOT NULL,source_url TEXT NOT NULL,
       data TEXT NOT NULL,captured_at REAL,legacy INTEGER NOT NULL DEFAULT 0)''',
    '''CREATE UNIQUE INDEX baidu_occurrence_identity ON baidu_occurrences(task_id,page_offset,COALESCE(position,0),source_key)''',
    '''CREATE INDEX baidu_occurrence_post ON baidu_occurrences(post_id,id)''',
    '''CREATE INDEX baidu_occurrence_task ON baidu_occurrences(task_id,page_offset,id)''',
    '''CREATE INDEX baidu_alias_post ON baidu_aliases(post_id)''',
)


def initialize(db,service,now):
    if db.execute('SELECT 1 FROM media_schema_migrations WHERE version=?',(MIGRATION,)).fetchone():return
    for statement in SCHEMA:db.execute(statement)
    for row in db.execute("SELECT * FROM posts WHERE platform='baidu' ORDER BY id").fetchall():
        service.index_existing(db,dict(row))
    for page in db.execute('SELECT * FROM baidu_page_results ORDER BY task_id,page_offset').fetchall():
        for row in json.loads(page['records_json']):
            if not db.execute('SELECT 1 FROM baidu_articles WHERE post_id=?',(row.get('id'),)).fetchone():continue
            item={**(row.get('data') or {}),'title':row.get('title',''),'content':row.get('content',''),
                  'source_url':row['source_url'],'author':row.get('author',''),
                  'published_at':row.get('published_at'),'search_offset':page['page_offset']}
            service.record_occurrence(db,page['task_id'],service.canonical(db,row['id']),item,
                row.get('crawled_at',page['captured_at']),legacy=0)
    for row in db.execute('''SELECT t.task_id,p.* FROM task_posts t JOIN posts p ON p.id=t.post_id
                            WHERE p.platform='baidu' ORDER BY t.task_id,p.id''').fetchall():
        root=service.canonical(db,row['id'])
        if not db.execute('SELECT 1 FROM baidu_articles WHERE post_id=?',(root,)).fetchone():continue
        found=db.execute('''SELECT 1 FROM baidu_occurrences WHERE task_id=? AND post_id IN
            (SELECT post_id FROM baidu_merges WHERE canonical_post_id=? UNION SELECT ?) LIMIT 1''',(row['task_id'],root,root)).fetchone()
        if not found:
            item={'title':row['title'],'content':row['content'],'source_url':row['source_url'],'search_offset':-1}
            service.record_occurrence(db,row['task_id'],root,item,None,legacy=1)
    # Old fuzzy decisions become suggestions, never hidden distinct source articles.
    db.execute("UPDATE posts SET duplicate_of=NULL WHERE platform='baidu'")
    db.execute('INSERT INTO media_schema_migrations VALUES (?,?)',(MIGRATION,now))
