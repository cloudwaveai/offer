"""Read identities and bounded hit history without changing saved snapshots."""


def enrich(db,rows):
    if not rows:return rows
    ids=list(dict.fromkeys(row['id'] for row in rows));marks=','.join('?' for _ in ids)
    data={row['requested_id']:dict(row) for row in db.execute('''SELECT p.id AS requested_id,a.*,
        COALESCE(s.canonical_post_id,v.possible_duplicate_of) AS possible_duplicate_of,v.similarity_kind,
        (SELECT COUNT(*) FROM baidu_aliases x WHERE x.post_id=a.post_id) AS alias_count
        FROM posts p LEFT JOIN baidu_merges m ON m.post_id=p.id
        JOIN baidu_articles a ON a.post_id=COALESCE(m.canonical_post_id,p.id)
        LEFT JOIN baidu_versions v ON v.id=a.latest_version_id
        LEFT JOIN baidu_merges s ON s.post_id=v.possible_duplicate_of WHERE p.id IN ('''+marks+')',ids)}
    for row in rows:
        item=data.get(row['id'])
        if not item:continue
        row['dedup']={key:item[key] for key in ('identity_key','identity_kind','canonical_url','first_seen','last_seen','seen_count','alias_count')}
        row['dedup'].update(canonical_post_id=item['post_id'],identity_version=1)
        row['possible_duplicate_of']=item['possible_duplicate_of'] if item['possible_duplicate_of']!=item['post_id'] else None
        row['similarity_kind']=item['similarity_kind'] if row['possible_duplicate_of'] else ''
    return rows


def occurrences(service,post_id,page,page_size):
    if type(page) is not int or page<1 or type(page_size) is not int or not 1<=page_size<=100:raise ValueError('分页参数无效')
    with service.store.connect() as db:
        db.execute('BEGIN')
        root=service.canonical(db,post_id)
        if not db.execute('SELECT 1 FROM baidu_articles WHERE post_id=?',(root,)).fetchone():raise KeyError('百度记录不存在')
        where='o.post_id IN (SELECT post_id FROM baidu_merges WHERE canonical_post_id=? UNION SELECT ?)'
        args=[root,root]
        total=db.execute('SELECT COUNT(*) FROM baidu_occurrences o WHERE '+where,args).fetchone()[0]
        page=min(page,max(1,(total+page_size-1)//page_size))
        rows=db.execute('''SELECT o.id,o.task_id,t.keyword,o.page_offset,o.position,o.source_url,o.captured_at,o.legacy,
            v.content_hash,v.title,v.content FROM baidu_occurrences o JOIN tasks t ON t.id=o.task_id
            JOIN baidu_versions v ON v.id=o.version_id WHERE '''+where+' ORDER BY o.id DESC LIMIT ? OFFSET ?',
            [*args,page_size,(page-1)*page_size])
        items=[dict(row) for row in rows]
    return dict(items=items,total=total,page=page,page_size=page_size,post_id=root)


def snapshot_rows(service,db,task_id,offset):
    rows=db.execute('''SELECT o.id,o.post_id
        FROM baidu_occurrences o
        WHERE o.task_id=? AND o.page_offset=? ORDER BY o.position,o.id''',(task_id,offset))
    saved=[];seen=set()
    for row in rows:
        root=service.canonical(db,row['post_id'])
        if root in seen:continue
        seen.add(root)
        saved.append(dict(id=root,occurrence_id=row['id']))
    return saved
