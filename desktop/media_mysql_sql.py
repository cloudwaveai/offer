"""Compile the media repository's bounded SQL subset to the MySQL dialect.

Only static application SQL enters here. User values remain bound parameters.
JSON table/view definitions live in versioned MySQL migrations.
"""
import re

PRIMARY_KEYS={'task_posts':'task_id','safety_state':'platform','baidu_keys':'key',
              'baidu_aliases':'post_id','baidu_articles':'post_id','baidu_occurrences':'id'}
REPLACE_COLUMNS={'worker_state':('id','heartbeat_at'),
                 'platform_state':('platform','blocked','message','updated_at')}


def function_calls(sql,name,convert):
    pattern=re.compile(r'\b'+name+r'\s*\(',re.I)
    matches=list(pattern.finditer(sql))
    for found in reversed(matches):
        start=found.end();depth=1;quote=None;index=start
        while index<len(sql) and depth:
            char=sql[index]
            if quote:
                if char==quote:
                    if index+1<len(sql) and sql[index+1]==quote:index+=1
                    else:quote=None
            elif char in "'\"`":quote=char
            elif char=='(':depth+=1
            elif char==')':depth-=1
            index+=1
        if depth:raise ValueError('SQL 函数括号不完整')
        sql=sql[:found.start()]+convert(sql[start:index-1])+sql[index:]
    return sql


def compile_sql(sql):
    sql=sql.strip()
    # These JSON calls return scalars in SQLite, and JSON strings in MySQL.
    sql=function_calls(sql,'json_extract',lambda args:"JSON_UNQUOTE(NULLIF(JSON_EXTRACT("+args+"),CAST('null' AS JSON)))")
    sql=re.sub(r'\b(MAX|MIN)\s*\((?=[^()]*,)',lambda m:('GREATEST' if m[1].upper()=='MAX' else 'LEAST')+'(',sql,flags=re.I)
    conflict=re.search(r'\bON\s+CONFLICT\([^)]*\)\s+DO\s+UPDATE\s+SET\s+',sql,re.I)
    if conflict:
        table=re.match(r'INSERT INTO (\w+)',sql,re.I)[1]
        update=sql[conflict.end():]
        for column in re.findall(r'(?:^|,)\s*(\w+)\s*=',update):
            update=re.sub(r'(?<![\w.])'+column+r'\b(?!\s*=)',table+'.'+column,update)
        update=re.sub(r'\bexcluded\.', 'incoming.',update,flags=re.I)
        sql=sql[:conflict.start()]+' AS incoming ON DUPLICATE KEY UPDATE '+update
    ignored=re.match(r'INSERT OR IGNORE INTO (\w+)',sql,re.I)
    if ignored:
        table=ignored[1];key=PRIMARY_KEYS[table]
        sql=re.sub('INSERT OR IGNORE INTO','INSERT INTO',sql,count=1,flags=re.I)
        sql+=' ON DUPLICATE KEY UPDATE `'+key+'`='+table+'.`'+key+'`'
    replacement=re.match(r'INSERT OR REPLACE INTO (\w+)',sql,re.I)
    if replacement:
        table=replacement[1];columns=REPLACE_COLUMNS[table]
        sql=re.sub('INSERT OR REPLACE INTO','INSERT INTO',sql,count=1,flags=re.I)
        sql+=' AS incoming ON DUPLICATE KEY UPDATE '+','.join(f'`{key}`=incoming.`{key}`' for key in columns[1:])
    # Translate parameter markers only outside SQL strings/quoted identifiers.
    parts=[];quote=None;index=0
    while index<len(sql):
        char=sql[index]
        if quote:
            if char==quote:
                if index+1<len(sql) and sql[index+1]==quote:parts.extend((char,char));index+=2;continue
                quote=None
        elif char in "'\"`":quote=char
        if char=='?' and not quote:parts.append('%s')
        elif char=='%':parts.append('%%')
        else:parts.append(char)
        index+=1
    return ''.join(parts)
