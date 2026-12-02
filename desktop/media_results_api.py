"""Authenticated task-owned result readback and local archive downloads."""
from fastapi import APIRouter,Depends,HTTPException,Path as PathParam
from fastapi.responses import FileResponse


def create_router(current_user,store):
    router=APIRouter(prefix='/tasks',dependencies=[Depends(current_user)])

    def call(method,task_id):
        try:return method(task_id)
        except KeyError:raise HTTPException(404,'任务不存在') from None
        except ValueError as error:raise HTTPException(409,str(error)) from None

    @router.get('/{task_id}/results')
    def results(task_id:int=PathParam(ge=1),db=Depends(store)):
        data=call(db.baidu_results.read,task_id)
        return {**data,'archive':db.baidu_results.info(task_id)}

    @router.get('/{task_id}/results/export')
    def export(task_id:int=PathParam(ge=1),db=Depends(store)):
        try:path=call(db.baidu_results.archive,task_id)
        except HTTPException:raise
        except Exception:raise HTTPException(503,'结果包保存失败，采集数据仍在本地，请稍后重新保存') from None
        return FileResponse(path,media_type='application/zip',filename=f'baidu-task-{task_id}.zip',
                            headers={'Cache-Control':'no-store'})

    return router
