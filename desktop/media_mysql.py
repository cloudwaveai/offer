"""Pooled MySQL persistence with bounded transactions and cross-worker writes."""
from contextlib import contextmanager
from functools import lru_cache
import hashlib

from sqlalchemy import create_engine
import pymysql
from .database_config import mysql_url
from .media_mysql_sql import compile_sql


class Row(dict):
    def __getitem__(self,key):
        return tuple(self.values())[key] if isinstance(key,int) else super().__getitem__(key)


class Result:
    def __init__(self,cursor):
        self.rowcount=cursor.rowcount;self.lastrowid=cursor.lastrowid
        columns=[column[0] for column in cursor.description] if cursor.description else []
        self.rows=[Row(zip(columns,row)) for row in cursor.fetchall()] if columns else []
        self.index=0

    def fetchone(self):
        if self.index>=len(self.rows):return None
        row=self.rows[self.index];self.index+=1;return row

    def fetchall(self):
        rows=self.rows[self.index:];self.index=len(self.rows);return rows

    def __iter__(self):return iter(self.fetchall())


@lru_cache(maxsize=8)
def engine_for(url):
    # SQLAlchemy's default MySQL handshake enables FOUND_ROWS, which would count
    # an ignored duplicate as an inserted hit. Keep native affected-row semantics.
    def creator():
        return pymysql.connect(host=url.host,port=url.port or 3306,user=url.username,password=url.password,
                               database=url.database,charset='utf8mb4',autocommit=True,
                               client_flag=0,connect_timeout=5,read_timeout=20,write_timeout=20)
    return create_engine(url,pool_pre_ping=True,pool_size=5,max_overflow=5,pool_timeout=15,
                         isolation_level='AUTOCOMMIT',creator=creator)


class Connection:
    dialect='mysql'

    def __init__(self,raw,name):
        self.raw=raw;self.name=name;self.in_transaction=False;self.locked=False
        self.lock_name='offer-media-write:'+hashlib.sha256(name.encode()).hexdigest()[:40]

    def begin(self,write=False):
        if self.in_transaction:
            if write and not self.locked:raise RuntimeError('不能把只读事务升级为写入事务')
            return
        if write:
            with self.raw.cursor() as cur:
                cur.execute('SELECT GET_LOCK(%s,15)',(self.lock_name,))
                if cur.fetchone()[0]!=1:raise TimeoutError('舆情数据库写入繁忙，未执行操作')
            self.locked=True
        self.raw.begin();self.in_transaction=True

    def execute(self,sql,args=()):
        action=sql.strip().upper()
        if action in ('BEGIN','BEGIN IMMEDIATE'):
            self.begin(action.endswith('IMMEDIATE'));return ResultEmpty()
        if action.startswith(('INSERT ','UPDATE ','DELETE ')):self.begin(write=True)
        with self.raw.cursor() as cur:
            cur.execute(compile_sql(sql),tuple(args))
            return Result(cur)

    def executemany(self,sql,rows):
        self.begin(write=True)
        with self.raw.cursor() as cur:
            cur.executemany(compile_sql(sql),list(rows));return Result(cur)

    def stream(self,sql,args=()):
        with self.raw.cursor(pymysql.cursors.SSCursor) as cur:
            cur.execute(compile_sql(sql),tuple(args))
            columns=[column[0] for column in cur.description]
            for values in cur:yield Row(zip(columns,values))

    def identity_key(self,key):return hashlib.sha256(key.encode()).hexdigest()


class ResultEmpty:
    rowcount=0
    lastrowid=None


@contextmanager
def connect(config):
    raw=engine_for(mysql_url(config,media=True)).raw_connection()
    db=Connection(raw,config['media_name'])
    try:
        yield db
        if db.in_transaction:raw.commit()
    except BaseException:
        raw.rollback();raise
    finally:
        try:
            if db.locked:
                with raw.cursor() as cur:cur.execute('SELECT RELEASE_LOCK(%s)',(db.lock_name,))
        finally:raw.close()
