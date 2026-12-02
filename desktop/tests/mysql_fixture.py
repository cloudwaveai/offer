"""Owned, short-lived MySQL databases; never reuse a business database."""
import uuid
import pymysql
from desktop.database_config import connection_settings


def admin(config):
    return pymysql.connect(host=config['host'],port=config['port'],user=config['user'],password=config['password'],
                           charset='utf8mb4',autocommit=True,connect_timeout=5,read_timeout=20,write_timeout=20)


def databases(test,create=True):
    config=connection_settings({})
    prefix='offer_test_'+uuid.uuid4().hex
    config.update(mode='mysql',name=prefix,media_name=prefix+'_media')
    owned=(config['name'],config['media_name'])
    def cleanup():
        from desktop.media_mysql import engine_for
        from desktop.database_config import mysql_url
        engine_for(mysql_url(config,media=True)).dispose()
        with admin(config) as db,db.cursor() as cur:
            for name in owned:
                cur.execute('DROP DATABASE IF EXISTS `'+name+'`')
                cur.execute('SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=%s',(name,))
                if cur.fetchone()[0]:raise AssertionError('测试库清理失败: '+name)
    test.addCleanup(cleanup)
    if create:
        with admin(config) as db,db.cursor() as cur:
            for name in owned:cur.execute('CREATE DATABASE `'+name+'` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin')
    return config
