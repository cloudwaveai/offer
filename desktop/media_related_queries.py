"""Parameterised local queries; source appearances remain immutable page evidence."""


def appearances(service,task_id=None,q='',keyword=''):
    source,where,args=service.query(task_id,q,keyword)
    if service.store.is_mysql:
        columns='p.task_id,p.keyword,p.page_offset,p.page_url,p.captured_at,p.term,p.url,p.region,p.position,p.section'
    else:
        columns="""p.task_id,p.keyword,p.page_offset,p.page_url,p.captured_at,
            json_extract(j.value,'$.term') AS term,json_extract(j.value,'$.url') AS url,
            json_extract(j.value,'$.region') AS region,json_extract(j.value,'$.position') AS position,
            COALESCE(json_extract(j.value,'$.section'),'related_search') AS section"""
    return 'SELECT '+columns+' FROM '+source+' WHERE '+where,args


def grouped(service,task_id=None,q='',keyword=''):
    sql,args=appearances(service,task_id,q,keyword)
    prefix='''WITH appearances AS ('''+sql+'''), counts AS (
        SELECT keyword,term,COUNT(*) AS seen_count,COUNT(DISTINCT task_id) AS task_count,
          MIN(captured_at) AS first_seen,MAX(captured_at) AS last_seen,
          MAX(CASE WHEN section='related_search' THEN 1 ELSE 0 END) AS has_related,
          MAX(CASE WHEN section='people_also_search' THEN 1 ELSE 0 END) AS has_people,
          MAX(CASE WHEN region='right' THEN 1 ELSE 0 END) AS has_right,
          MAX(CASE WHEN region='bottom' THEN 1 ELSE 0 END) AS has_bottom,
          MAX(CASE WHEN region='inline' THEN 1 ELSE 0 END) AS has_inline
        FROM appearances GROUP BY keyword,term), ranked AS (
        SELECT appearances.*,ROW_NUMBER() OVER(PARTITION BY keyword,term
          ORDER BY captured_at DESC,task_id DESC,page_offset,region DESC,section,position) AS occurrence_rank
        FROM appearances) '''
    select='''SELECT r.*,c.seen_count,c.task_count,c.first_seen,c.last_seen,
        c.has_related,c.has_people,c.has_right,c.has_bottom,c.has_inline
        FROM ranked r JOIN counts c ON c.keyword=r.keyword AND c.term=r.term
        WHERE r.occurrence_rank=1
        ORDER BY c.last_seen DESC,r.task_id DESC,r.page_offset,r.region DESC,r.section,r.position,r.keyword,r.term'''
    return prefix,select,args


def summary(row):
    item=dict(row);item.pop('occurrence_rank',None)
    item['sections']=[name for name,flag in [('related_search','has_related'),('people_also_search','has_people')] if item.pop(flag)]
    item['regions']=[name for name,flag in [('right','has_right'),('bottom','has_bottom'),('inline','has_inline')] if item.pop(flag)]
    return item
