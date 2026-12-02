"""Store a body once per content version; search hits contain references only."""
import json

MIGRATION='baidu-content-references-v1'
CONTENT_FIELDS=frozenset(('title','content','snippet','summary','abstract'))


def metadata(item):
    return {key:value for key,value in item.items() if key not in CONTENT_FIELDS}


def initialize(db,now):
    if db.execute('SELECT 1 FROM media_schema_migrations WHERE version=?',(MIGRATION,)).fetchone():return
    # The existing posts contract stays readable, without a second stored body.
    db.execute('''CREATE VIEW media_post_records AS SELECT p.id,p.platform,p.platform_id,
        COALESCE(v.title,p.title) AS title,COALESCE(v.content,p.content) AS content,
        p.author,p.source_url,p.published_at,p.crawled_at,p.sentiment,p.sentiment_score,
        p.fingerprint,p.duplicate_of,
        CASE WHEN v.id IS NULL THEN p.data ELSE
            json_patch(p.data,json_object('title',v.title,'content',v.content)) END AS data
        FROM posts p LEFT JOIN baidu_articles a ON a.post_id=p.id AND p.platform='baidu'
        LEFT JOIN baidu_versions v ON v.id=a.latest_version_id''')
    # New page snapshots persist only occurrence IDs. Old full snapshots are read
    # unchanged for compatibility; neither old JSON nor existing ZIPs are rewritten.
    db.execute('''CREATE VIEW baidu_snapshot_records AS SELECT r.task_id,r.page_offset,
        CASE WHEN json_type(j.value,'$.occurrence_id')='integer' THEN
          json_set(j.value,'$.id',o.post_id,'$.platform','baidu','$.platform_id',p.platform_id,
            '$.title',v.title,'$.content',v.content,'$.author',COALESCE(json_extract(o.data,'$.author'),''),
            '$.source_url',o.source_url,'$.published_at',json_extract(o.data,'$.published_at'),
            '$.crawled_at',o.captured_at,'$.duplicate_of',NULL,
            '$.data',json_patch(o.data,json_object('title',v.title,'content',v.content)),
            '$.page_offset',o.page_offset,'$.position',o.position) ELSE j.value END AS value
        FROM baidu_page_results r,json_each(r.records_json) j
        LEFT JOIN baidu_occurrences o ON o.id=json_extract(j.value,'$.occurrence_id')
            AND o.task_id=r.task_id AND o.page_offset=r.page_offset
        LEFT JOIN posts p ON p.id=o.post_id LEFT JOIN baidu_versions v ON v.id=o.version_id''')
    for row in db.execute('''SELECT p.id,p.data FROM posts p JOIN baidu_articles a ON a.post_id=p.id
                            JOIN baidu_versions v ON v.id=a.latest_version_id WHERE p.platform='baidu' ''').fetchall():
        db.execute("UPDATE posts SET title='',content='',data=? WHERE id=?",
                   (json.dumps(metadata(json.loads(row['data'])),ensure_ascii=False),row['id']))
    db.execute("UPDATE baidu_occurrences SET data=json_remove(data,'$.title','$.content','$.snippet','$.summary','$.abstract')")
    db.execute('INSERT INTO media_schema_migrations VALUES (?,?)',(MIGRATION,now))
