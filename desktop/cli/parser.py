"""Discoverable, bounded CLI arguments. No arbitrary HTTP/eval commands."""
import argparse
import re

from .client import CLIError

MEDIA = ('weibo', 'douyin', 'toutiao', 'baidu')


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CLIError('invalid_arguments', message, 2)


def bounded(low, high):
    def number(value):
        try:
            result = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError('必须是整数') from None
        if not low <= result <= high:
            raise argparse.ArgumentTypeError(f'范围必须为 {low}–{high}')
        return result
    return number


def text(value):
    result = value.strip()
    if not result or len(result) > 100:
        raise argparse.ArgumentTypeError('须为 1–100 字符的非空文字')
    return result


def identifier(value):
    if not re.fullmatch(r'[A-Za-z0-9_+=~-]{1,256}', value):
        raise argparse.ArgumentTypeError('ID 仅支持字母、数字、下划线、加号、等号、波浪线和连字符')
    return value


def build_parser():
    root = Parser(prog='offer-cli', description='控制已启动的本地采集工作台；默认输出 JSON。')
    root.add_argument('--pretty', action='store_true', help='缩进 JSON')
    root.add_argument('--dry-run', action='store_true', help='只输出请求契约，不读取会话或发起请求')
    root.add_argument('--apply', action='store_true', help='明确执行操作；须在软件中允许本机 AI 操作')
    groups = {}
    leaves = []

    def command(path, description):
        parts = path.split()
        parent = root
        for index, part in enumerate(parts):
            prefix = tuple(parts[:index])
            if prefix not in groups:
                groups[prefix] = parent.add_subparsers(required=True)
            existing = groups[prefix].choices.get(part)
            parent = existing or groups[prefix].add_parser(part, help=description if index == len(parts)-1 else None)
        parent.description = description
        parent.set_defaults(command=path)
        leaves.append(parent)
        return parent

    def page(parser, size=100):
        parser.add_argument('--page', type=bounded(1, 1000000), default=1)
        parser.add_argument('--page-size', type=bounded(1, size), default=20)

    def filters(parser):
        parser.add_argument('platform', choices=MEDIA)
        parser.add_argument('--task-id', type=bounded(1, 2147483647))
        parser.add_argument('--query', type=text)
        parser.add_argument('--include-duplicates', action='store_true')

    command('capabilities', '列出命令、参数与退出码，无需启动软件')
    command('status', '读取本机五个平台的登录记录与保护状态')
    command('auth status', '校验当前 OA 成员权限，不执行登录')
    command('platforms list', '读取本机平台记录，不访问网站')
    command('platforms check', '只读检查已有页面和本地会话，不自动开页')
    p = command('platforms open', '显式打开软件内平台页面，由用户自行登录')
    p.add_argument('platform', choices=('boss-company', 'boss-recruit', *MEDIA))
    command('media sources', '查询媒体来源、保护状态和任务信息')
    p = command('media search', '在平台页面搜索关键词，不采集')
    p.add_argument('platform', choices=('douyin','toutiao'))
    p.add_argument('keyword', type=text)
    p = command('media tasks list', '分页查询媒体任务')
    p.add_argument('platform', choices=MEDIA); page(p)
    for action, description in [('show', '查询完整任务'), ('pause', '暂停媒体任务并保留结果'),
                                ('rerun', '按历史参数重新排队，仍受采集保护约束'),
                                ('results','读取百度任务原始结果快照、关联词及本地结果包状态和路径')]:
        p = command('media tasks ' + action, description)
        p.add_argument('id', type=bounded(1, 2147483647))
    p = command('media tasks create', '提交关键词采集任务，复用软件内置采集')
    p.add_argument('platform', choices=MEDIA)
    p.add_argument('keyword', type=text)
    p.add_argument('--max-items', type=bounded(1, 200), help='其他平台的最多条数，默认 40')
    p.add_argument('--max-scrolls', type=bounded(0, 9), help='其他平台的滚动/翻页次数，默认 2')
    p.add_argument('--pages', type=bounded(1, 10), help='百度采集总页数，包含首页，默认 1')
    p.add_argument('--strict-entity', action='store_true')
    p.add_argument('--alias', action='append', type=text, default=[])
    p.add_argument('--sort', type=int, choices=(0, 1, 2), default=0)
    p.add_argument('--publish-time', type=int, choices=(0, 1, 7, 180), default=0)
    p.add_argument('--duration', choices=('0-1', '1-5', '5-10000'), default='')
    p.add_argument('--scope', choices=('follow', 'watched', 'unwatched'), default='')
    p.add_argument('--content-type', choices=('video', 'note'), default='')
    p = command('media posts list', '分页查询本地内容摘要'); filters(p); page(p)
    p = command('media posts show', '查询本地完整内容')
    p.add_argument('id', type=bounded(1, 2147483647))
    p = command('media posts export', '导出本地 CSV，拒绝覆盖文件'); filters(p)
    p.add_argument('--output', required=True, help='目标 CSV 文件；父目录须已存在')
    for action,description in [('list','查询百度相关搜索，不计入原结果数量'),('export','导出百度相关搜索独立 CSV')]:
        p=command('media related '+action,description)
        p.add_argument('platform',choices=('baidu',))
        p.add_argument('--task-id',type=bounded(1,2147483647))
        p.add_argument('--query',type=text)
        if action=='list': page(p)
        else: p.add_argument('--output',required=True)
    p = command('boss tasks list', '分页查询 BOSS 任务'); page(p, 200)
    p.add_argument('--mode', choices=('search', 'company', 'ocr'))
    p.add_argument('--status', choices=('pending', 'running', 'done', 'failed'))
    p = command('boss tasks company', '探测企业分类或按明确分类采集完整岗位 JD')
    p.add_argument('brand_id', type=identifier)
    p.add_argument('--name', type=text)
    p.add_argument('--detect-only', action='store_true')
    p.add_argument('--position', action='append', type=identifier, default=[], help='分类 code，可重复；无细分分类用 __ALL__')
    p = command('boss tasks search', '招聘端候选人搜索；不是求职端岗位搜索')
    p.add_argument('keyword', type=text)
    p.add_argument('--target-count', type=bounded(1, 100), default=20)
    p.add_argument('--no-detail', action='store_true')
    p.add_argument('--current-position', action='store_true')
    p = command('boss tasks cancel', '强制终止 running 任务并标记失败，不是可恢复暂停')
    p.add_argument('id', type=bounded(1, 2147483647))
    command('boss companies', '查询已关注企业及监控分类')
    p = command('boss positions', '查询已保存的企业分类，不访问网站')
    p.add_argument('brand_id', type=identifier)
    p = command('boss jobs', '查询指定分类最新和失效岗位；须逐分类查询')
    p.add_argument('brand_id', type=identifier)
    p.add_argument('--position', required=True, type=identifier)
    p = command('boss jd', '查询已保存的完整岗位 JD；空正文代表未保存')
    p.add_argument('brand_id', type=identifier)
    p.add_argument('job_id', type=identifier)
    for path, description in [('candidates list', '分页查询候选人，沿用接口脱敏'),
                              ('people list', '分页查询人员，沿用接口脱敏')]:
        p = command(path, description); page(p, 200)
        p.add_argument('--query', type=text)
    return root, leaves


def capabilities(leaves):
    commands = []
    for parser in leaves:
        args = []
        for action in parser._actions:
            if isinstance(action, argparse._HelpAction):
                continue
            item = {'name': action.option_strings or [action.dest], 'required': action.required,
                    'repeatable': isinstance(action, argparse._AppendAction)}
            if action.choices is not None:
                item['choices'] = list(action.choices)
            if action.default is not argparse.SUPPRESS:
                item['default'] = action.default
            args.append(item)
        commands.append({'command': parser.get_default('command'), 'description': parser.description, 'arguments': args})
    return {'version': 1, 'commands': commands, 'global_options': ['--pretty', '--dry-run', '--apply'],
            'exit_codes': {'0': 'success', '2': 'invalid_arguments', '3': 'connection_or_runtime',
                           '4': 'authentication_or_permission', '5': 'rejected_operation_or_file', '6': 'service_or_response'}}
