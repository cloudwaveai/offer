"""MySQL connection settings shared by desktop workers and migration tools."""
import os
import re
from pathlib import Path

from sqlalchemy.engine import URL


def identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',value):
        raise ValueError('数据库名称必须为字母开头的字母、数字或下划线，最长 64 字符')
    return value


def connection_settings(config=None):
    if config is None:
        from .state import load_settings
        config=load_settings()
    values={}
    path=Path(__file__).resolve().parents[1]/'backend'/'.env'
    if path.is_file():
        from dotenv import dotenv_values
        values.update(dotenv_values(path))
    values.update({key:value for key,value in os.environ.items() if key.startswith('DB_') or key=='MEDIA_DB_NAME'})
    saved=config.get('database',{})
    if not isinstance(saved,dict):raise ValueError('数据库配置格式无效')
    for key,value in saved.items():values[key.upper()]=value
    mode=os.environ.get('OFFER_DATABASE_MODE') or saved.get('mode','mysql')
    if mode not in ('mysql','sqlite'):raise ValueError('数据库类型无效')
    name=identifier(values.get('DB_NAME') or 'offer_desktop')
    port=int(values.get('DB_PORT') if values.get('DB_PORT') not in (None,'') else 3306)
    if not 1<=port<=65535:raise ValueError('数据库端口无效')
    return dict(mode=mode,host=values.get('DB_HOST') or '127.0.0.1',
                port=port,user=values.get('DB_USER') or 'root',
                password=values.get('DB_PASSWORD') or '',name=name,
                media_name=identifier(values.get('MEDIA_DB_NAME') or name+'_media'))


def mysql_url(config,media=False):
    return URL.create('mysql+pymysql',username=config['user'],password=config['password'],
                      host=config['host'],port=config['port'],
                      database=config['media_name'] if media else config['name'],query={'charset':'utf8mb4'})


def environment(config,root):
    selected=connection_settings(config)
    if selected['mode']=='sqlite':return {'SQLITE_PATH':str(root/'offer.sqlite3'),'OFFER_DATABASE_MODE':'sqlite'}
    return {'SQLITE_PATH':'','OFFER_DATABASE_MODE':'mysql','DB_HOST':selected['host'],
            'DB_PORT':str(selected['port']),'DB_USER':selected['user'],'DB_PASSWORD':selected['password'],
            'DB_NAME':selected['name'],'MEDIA_DB_NAME':selected['media_name']}
