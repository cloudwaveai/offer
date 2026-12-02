"""Atomic task result packages. These functions never access websites."""
import csv
from datetime import datetime,timedelta,timezone
import io
import json
import os
from pathlib import Path
import tempfile
from zipfile import ZipFile,ZIP_DEFLATED


def display_time(value):
    return datetime.fromtimestamp(value,timezone(timedelta(hours=8))).isoformat() if value is not None else ''


def csv_text(headers,rows):
    output=io.StringIO();writer=csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["'"+str(value) if str(value).lstrip().startswith(('=','+','-','@')) else value for value in row])
    return '\ufeff'+output.getvalue()


def write_archive(destination,payload):
    destination=Path(destination)
    destination.parent.mkdir(parents=True,exist_ok=True)
    descriptor,name=tempfile.mkstemp(prefix='.task-results-',suffix='.tmp',dir=destination.parent)
    temporary=Path(name)
    try:
        results=csv_text(['标题','内容','来源','原始链接','页码偏移','采集时间'],(
            [row.get('title',''),row.get('content',''),row.get('author',''),row.get('source_url',''),
             row.get('page_offset',row.get('data',{}).get('search_offset','')),display_time(row.get('crawled_at'))]
            for row in payload['results']))
        related=csv_text(['搜索词','模块','位置','顺序','相关词','搜索链接','页码偏移','结果页链接','采集时间'],(
            [row['keyword'],{'related_search':'相关搜索','people_also_search':'大家还在搜'}[row['section']],
             {'right':'右侧','bottom':'底部','inline':'结果区'}[row['region']],row['position'],row['term'],row['url'],
             row['page_offset'],row['page_url'],display_time(row['captured_at'])] for row in payload['related_searches']))
        manifest={key:value for key,value in payload.items() if key not in ('results','related_searches')}
        manifest['result_count']=len(payload['results'])
        manifest['related_count']=len(payload['related_searches'])
        with os.fdopen(descriptor,'w+b') as stream:
            descriptor=None
            with ZipFile(stream,'w',ZIP_DEFLATED) as archive:
                archive.writestr('任务信息.json',json.dumps(manifest,ensure_ascii=False,indent=2))
                archive.writestr('结果.json',json.dumps(payload,ensure_ascii=False,indent=2))
                archive.writestr('搜索结果.csv',results.encode('utf-8'))
                archive.writestr('相关搜索.csv',related.encode('utf-8'))
            stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,destination)
        return destination
    finally:
        # fdopen owns descriptor once called. Close it if preparing CSV failed.
        if descriptor is not None:os.close(descriptor)
        temporary.unlink(missing_ok=True)
