"""Baidu metadata query and CSV; original post export remains unchanged."""
import csv
from datetime import datetime,timezone
import io

from fastapi import APIRouter,Depends,Query
from fastapi.responses import StreamingResponse
from typing import Literal


def create_router(current_user,store):
    router=APIRouter(prefix='/related-searches',dependencies=[Depends(current_user)])

    @router.get('')
    def related(platform:Literal['baidu']='baidu',task_id:int|None=Query(None,ge=1),q:str=Query('',max_length=100),
                page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),deduplicate:bool=True,keyword:str=Query('',max_length=100),db=Depends(store)):
        return db.related.list(task_id,q,page,page_size,deduplicate,keyword)

    @router.get('/occurrences')
    def occurrences(keyword:str=Query(min_length=1,max_length=100),term:str=Query(min_length=1,max_length=200),
                    task_id:int|None=Query(None,ge=1),page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),db=Depends(store)):
        return db.related.occurrences(keyword,term,task_id,page,page_size)

    @router.get('/export')
    def export(platform:Literal['baidu']='baidu',task_id:int|None=Query(None,ge=1),q:str=Query('',max_length=100),deduplicate:bool=True,keyword:str=Query('',max_length=100),db=Depends(store)):
        def generate():
            yield '\ufeff'
            buffer=io.StringIO();writer=csv.writer(buffer)
            writer.writerow(['搜索词','相关搜索','搜索链接','出现次数','涉及任务数','首次出现','最近出现','模块','位置'] if deduplicate else
                ['任务编号','搜索词','页码偏移','位置','顺序','相关搜索','搜索链接','结果页链接','采集时间','模块'])
            yield buffer.getvalue();buffer.seek(0);buffer.truncate(0)
            with db.connect() as connection:
                connection.execute('BEGIN')
                read=db.related.summary_rows if deduplicate else db.related.rows
                for row in read(connection,task_id,q,keyword=keyword):
                    sections={'related_search':'相关搜索','people_also_search':'大家还在搜'}
                    regions={'right':'右侧','bottom':'底部','inline':'结果区'}
                    values=[row['keyword'],row['term'],row['url'],row['seen_count'],row['task_count'],
                        datetime.fromtimestamp(row['first_seen'],timezone.utc).isoformat(),datetime.fromtimestamp(row['last_seen'],timezone.utc).isoformat(),
                        '、'.join(sections[name] for name in row['sections']),'、'.join(regions[name] for name in row['regions'])] if deduplicate else [row['task_id'],row['keyword'],row['page_offset'],regions[row['region']],
                        row['position'],row['term'],row['url'],row['page_url'],datetime.fromtimestamp(row['captured_at'],timezone.utc).isoformat(),
                        {'related_search':'相关搜索','people_also_search':'大家还在搜'}[row['section']]]
                    writer.writerow(["'"+str(value) if str(value).lstrip().startswith(('=','+','-','@')) else value for value in values])
                    if buffer.tell()>=65536:
                        yield buffer.getvalue();buffer.seek(0);buffer.truncate(0)
                if buffer.tell(): yield buffer.getvalue()
        return StreamingResponse(generate(),media_type='text/csv; charset=utf-8',
                                 headers={'Content-Disposition':'attachment; filename="baidu-related-searches.csv"'})

    return router
