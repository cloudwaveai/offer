"""Consistent MySQL upgrade backups without credentials in process arguments."""
import os
from pathlib import Path
import shutil
import subprocess


def executable():
    found=shutil.which('mysqldump')
    if found:return found
    directory=Path(os.environ.get('ProgramFiles','C:/Program Files'))/'MySQL'
    choices=sorted(directory.glob('MySQL Server */bin/mysqldump.exe'),reverse=True)
    if choices:return str(choices[0])
    raise RuntimeError('升级前 MySQL 备份需要 mysqldump；未修改数据库')


def snapshot(config,destination):
    from .database_config import identifier
    names=[identifier(config['name']),identifier(config['media_name'])]
    args=[executable(),'--single-transaction','--routines','--triggers','--no-tablespaces',
          '--set-gtid-purged=OFF','--default-character-set=utf8mb4',
          '--host='+config['host'],'--port='+str(config['port']),'--user='+config['user'],'--databases',*names]
    env=dict(os.environ,MYSQL_PWD=config['password'])
    with Path(destination).open('xb') as stream:
        result=subprocess.run(args,env=env,stdout=stream,stderr=subprocess.PIPE,timeout=120,
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
    if result.returncode or Path(destination).stat().st_size==0:
        raise RuntimeError('MySQL 升级备份失败，已停止启动；凭据与数据库未修改')
