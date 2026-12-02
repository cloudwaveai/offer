"""Shared, parameter-free recognition predicate for trusted repository ID expressions."""


def recognition_clause(state,identifier):
    if state not in ('all','recognized','unrecognized'):raise ValueError('识别状态无效')
    if state=='all':return ''
    exists="EXISTS (SELECT 1 FROM opinion_jobs recognized_job WHERE recognized_job.post_id="+identifier+" AND recognized_job.status='done')"
    return exists if state=='recognized' else 'NOT '+exists
