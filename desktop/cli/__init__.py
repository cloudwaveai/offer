"""Command-line entry for the desktop application."""
import json
from pathlib import Path
import subprocess
import sys

from .client import CLIError, LocalClient
from .commands import request_for
from .parser import build_parser, capabilities


def main(argv=None, *, client_factory=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    pretty = False
    code = 0
    try:
        parser, leaves = build_parser()
        args = parser.parse_args(argv)
        pretty = args.pretty
        if args.command == 'capabilities':
            data = capabilities(leaves)
        else:
            request = request_for(args)
            if args.dry_run:
                data = {**request, 'dry_run': True}
                if args.command in ('media posts export','media related export'): data['output'] = args.output
            elif client_factory is None:
                # The public entry uses the bundled native helper. Only the
                # application-owned executor receives an internal OA client.
                process = subprocess.run(['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive',
                    '-ExecutionPolicy', 'Bypass', '-File', str(Path(__file__).with_name('offer-cli.ps1')), *argv],
                    capture_output=True, encoding='utf-8', timeout=90,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                result = json.loads(process.stdout)
                print(json.dumps(result, ensure_ascii=False, indent=2 if pretty else None))
                return process.returncode
            else:
                with client_factory() as client:
                    if args.command in ('media posts export','media related export'):
                        data = client.export(request['path'], request['params'], args.output)
                    else:
                        data = client.request(**request)
        result = {'ok': True, 'data': data}
    except CLIError as error:
        code = error.exit_code
        result = {'ok': False, 'error': {'code': error.code, 'message': str(error)}}
    except KeyboardInterrupt:
        code = 130
        result = {'ok': False, 'error': {'code': 'interrupted', 'message': 'CLI 已中断；已提交的任务不会自动取消，请查询任务状态。'}}
    except Exception:
        code = 6
        result = {'ok': False, 'error': {'code': 'internal_error', 'message': 'CLI 执行失败，请检查本地应用日志。'}}
    print(json.dumps(result, ensure_ascii=False, indent=2 if pretty else None))
    return code
