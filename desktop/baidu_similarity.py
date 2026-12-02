"""Persistent snippet versions and candidate-only similarity over all history."""
import hashlib
import json
import re
import unicodedata
from .media_legacy import dedup


def content_hash(title,content):
    def clean(value):return re.sub(r'\s+',' ',unicodedata.normalize('NFC',value)).strip()
    return hashlib.sha256(json.dumps([clean(title),clean(content)],ensure_ascii=False).encode()).hexdigest()


def candidate(db,post_id,digest,fingerprint,length):
    match=db.execute('''SELECT COALESCE(m.canonical_post_id,v.post_id) AS root FROM baidu_versions v
        LEFT JOIN baidu_merges m ON m.post_id=v.post_id WHERE v.content_hash=?
        AND COALESCE(m.canonical_post_id,v.post_id)<>? ORDER BY v.id LIMIT 1''',(digest,post_id)).fetchone()
    if match:return match['root'],'exact_snippet'
    if length<30:return None,''
    value=int(fingerprint,16)
    # With <=6 changed bits, at least one of four blocks differs by <=1 bit.
    # Enumerating that block's 16 neighbors retains indexed lookup and recall.
    blocks=[(index,(value>>(index*16))&65535) for index in range(4)]
    where=' OR '.join('(b.block_no=? AND b.block_value IN ('+','.join('?' for _ in range(17))+'))' for _ in blocks)
    args=[]
    for index,block in blocks:args.extend([index,block,*(block^(1<<bit) for bit in range(16))])
    rows=db.execute('''SELECT DISTINCT v.id,v.fingerprint,COALESCE(m.canonical_post_id,v.post_id) AS root
        FROM baidu_fingerprint_blocks b JOIN baidu_versions v ON v.id=b.version_id
        LEFT JOIN baidu_merges m ON m.post_id=v.post_id WHERE ('''+where+''')
        AND COALESCE(m.canonical_post_id,v.post_id)<>? AND length(v.content)>=30 ORDER BY v.id''',[*args,post_id])
    for row in rows:
        if dedup.hamming(value,int(row['fingerprint'],16))<=6:return row['root'],'similar_snippet'
    return None,''


def save_version(db,post_id,item,now,fingerprint=None):
    title=str(item.get('title') or '');content=str(item.get('content') or '')
    digest=content_hash(title,content)
    prior=db.execute('''SELECT v.id FROM baidu_versions v WHERE v.content_hash=? AND v.post_id IN
        (SELECT post_id FROM baidu_merges WHERE canonical_post_id=? UNION SELECT ?) ORDER BY v.id LIMIT 1''',
        (digest,post_id,post_id)).fetchone()
    if prior:
        db.execute('UPDATE baidu_versions SET last_seen=MAX(last_seen,?) WHERE id=?',(now,prior['id']))
        return prior['id']
    fp=fingerprint or dedup.fingerprint_hex(content);similar,kind=candidate(db,post_id,digest,fp,len(content))
    cursor=db.execute('''INSERT INTO baidu_versions(post_id,content_hash,title,content,fingerprint,
        possible_duplicate_of,similarity_kind,first_seen,last_seen) VALUES (?,?,?,?,?,?,?,?,?)''',
        (post_id,digest,title,content,fp,similar,kind,now,now))
    value=int(fp,16)
    db.executemany('INSERT INTO baidu_fingerprint_blocks VALUES (?,?,?)',
        [(index,(value>>(index*16))&65535,cursor.lastrowid) for index in range(4)])
    return cursor.lastrowid
