"""Translate business commands into the existing authenticated API contracts."""
from urllib.parse import quote

from .client import CLIError


def request_for(args):
    command = args.command
    request = {'method': 'GET'}
    simple = {'status': '/api/desktop/platforms', 'auth status': '/api/desktop/auth/me',
              'platforms list': '/api/desktop/platforms', 'platforms check': '/api/desktop/platforms/check',
              'media sources': '/api/desktop/media/sources', 'boss companies': '/api/company/brands'}
    if command in simple:
        request['path'] = simple[command]
        if command == 'platforms check': request['method'] = 'POST'
    elif command == 'media search':
        request.update(method='POST', path=f'/api/desktop/media/sources/{args.platform}/search', json={'keyword': args.keyword})
    elif command == 'platforms open':
        actions = {'boss-company': 'login-company', 'boss-recruit': 'login-recruit'}
        request.update(method='POST', path='/api/desktop/action/' + actions.get(args.platform, 'login-' + args.platform))
    elif command == 'media tasks list':
        request.update(path='/api/desktop/media/tasks', params=dict(platform=args.platform, page=args.page, page_size=args.page_size))
    elif command == 'media tasks create':
        if len(args.alias) > 20:
            raise CLIError('invalid_arguments', '别名最多 20 个。', 2)
        options = {name: getattr(args, name) for name in ('max_items', 'max_scrolls', 'strict_entity',
                    'sort', 'publish_time', 'duration', 'scope', 'content_type')}
        options['aliases'] = args.alias
        if args.platform=='baidu':
            if args.max_items is not None or args.max_scrolls is not None:
                raise CLIError('invalid_arguments','百度按页采集，请使用 --pages。',2)
            options={'max_pages':args.pages or 1,'strict_entity':args.strict_entity,'aliases':args.alias}
        else:
            if args.pages is not None:raise CLIError('invalid_arguments','--pages 仅用于百度。',2)
            options['max_items']=args.max_items if args.max_items is not None else 40
            options['max_scrolls']=args.max_scrolls if args.max_scrolls is not None else 2
        request.update(method='POST', path='/api/desktop/media/tasks',
                       json=dict(platform=args.platform, keyword=args.keyword, options=options))
    elif command.startswith('media tasks '):
        action = command.split()[-1]
        request['path'] = f'/api/desktop/media/tasks/{args.id}'
        if action=='results':request['path']+='/results'
        elif action != 'show': request.update(method='POST', path=request['path'] + '/' + action)
    elif command == 'media posts show':
        request['path'] = f'/api/desktop/media/posts/{args.id}'
    elif command.startswith('media related '):
        params=dict(platform='baidu')
        if args.task_id is not None: params['task_id']=args.task_id
        if args.query: params['q']=args.query
        if command.endswith('list'): params.update(page=args.page,page_size=args.page_size)
        request.update(path='/api/desktop/media/related-searches'+('/export' if command.endswith('export') else ''),params=params)
    elif command.startswith('media posts '):
        params = dict(platform=args.platform, include_duplicates=args.include_duplicates)
        for source, dest in [('task_id', 'task_id'), ('query', 'q')]:
            if getattr(args, source) is not None: params[dest] = getattr(args, source)
        if command.endswith('list'):
            params.update(page=args.page, page_size=args.page_size)
        request.update(path='/api/desktop/media/' + ('export' if command.endswith('export') else 'posts'), params=params)
    elif command == 'boss tasks list':
        params = dict(page=args.page, size=args.page_size)
        if args.mode: params['mode'] = args.mode
        if args.status: params['status'] = args.status
        request.update(path='/api/collect/tasks', params=params)
    elif command == 'boss tasks company':
        if bool(args.position) == args.detect_only:
            raise CLIError('invalid_arguments', '请选择 --detect-only 或至少一个 --position，两者不能同时使用。', 2)
        request.update(method='POST', path='/api/collect/tasks', json=dict(mode='company', brand_id=args.brand_id,
            brand_name=args.name or '', position_lv1_list=list(dict.fromkeys(args.position)), detect_only=args.detect_only))
    elif command == 'boss tasks search':
        request.update(method='POST', path='/api/collect/tasks', json=dict(mode='search', keyword=args.keyword,
            target_count=args.target_count, auto_detail=not args.no_detail, unlimited_job=not args.current_position))
    elif command == 'boss tasks cancel':
        request.update(method='POST', path=f'/api/collect/tasks/{args.id}/cancel')
    elif command.startswith('boss '):
        brand = quote(args.brand_id, safe='')
        action = command.split()[-1]
        request['path'] = f'/api/company/{brand}/' + ('job_jd' if action == 'jd' else action)
        if action == 'jobs': request['params'] = dict(position_lv1=args.position)
        if action == 'jd': request['params'] = dict(job_id=args.job_id)
    else:
        request.update(path='/api/candidates' if command == 'candidates list' else '/api/resume/persons',
                       params=dict(page=args.page, size=args.page_size))
        if args.query: request['params']['q'] = args.query
    return request
