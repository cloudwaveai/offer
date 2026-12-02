"""Baidu uses total page counts; older task snapshots remain readable."""


def baidu_page_count(options):
    pages=options.get('max_pages')
    if pages is None:pages=options.get('max_scrolls',0)+1
    if type(pages) is not int or not 1<=pages<=10:raise ValueError('百度采集页数必须为 1–10，包含首页')
    return pages


def collection_options(platform,options):
    values=dict(options)
    if platform!='baidu':
        values.pop('max_pages',None)
        return values
    values['max_pages']=baidu_page_count(values)
    values.setdefault('strict_entity',False)
    values.setdefault('aliases',[])
    for key in ('max_items','max_scrolls','sort','publish_time','duration','scope','content_type'):
        values.pop(key,None)
    return values
