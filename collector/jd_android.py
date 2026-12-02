"""仅控制本任务新建的雷电实例；沿用 luyin 的实例身份校验与显式 ADB 路由。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(os.environ['LOCALAPPDATA']) / 'OfferJd/android'
PACKAGE = 'com.hpbr.bosszhipin'


def run(argv, timeout=15, binary=False):
    result = subprocess.run(argv, capture_output=True, timeout=timeout,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if binary:
        if result.returncode: raise RuntimeError('Binary ADB command failed')
        return result.stdout
    try: output = result.stdout.decode('utf-8')
    except UnicodeDecodeError: output = result.stdout.decode('gb18030', errors='replace')
    if result.returncode: raise RuntimeError(output.strip() or 'Command failed')
    return output.strip()


def owned():
    state = json.loads((ROOT / 'instance.json').read_text(encoding='utf-8'))
    if state['index'] != 2 or state['title'] != 'Offer-JD-Research': raise RuntimeError('Unexpected instance identity')
    installation = Path(state['installation'])
    rows = run([str(installation/'ldconsole.exe'), 'list2']).splitlines()
    row = next((line.split(',') for line in rows if line.startswith('2,')), None)
    if not row or row[1] != state['title'] or int(row[-6]) != 1:
        raise RuntimeError('Dedicated instance is unavailable')
    if [int(row[-5]), int(row[-4])] != [state['player_pid'], state['vm_pid']]:
        raise RuntimeError('Instance process identity changed; refusing to take over')
    script = ('Get-Process -Id ' + str(state['player_pid']) + ',' + str(state['vm_pid']) +
              ' | ForEach-Object { @{id=$_.Id;started=$_.StartTime.ToUniversalTime().Ticks.ToString()} } | ConvertTo-Json -Compress')
    identity = json.loads(run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script]))
    if sorted(identity, key=lambda x: x['id']) != sorted(state['process_identity'], key=lambda x: x['id']):
        raise RuntimeError('Instance process was restarted; refusing stale control')
    serial = run([str(installation/'ldconsole.exe'), 'adb', '--index', '2', '--command', 'get-serialno'])
    if serial != state['serial']: raise RuntimeError('ADB routing changed')
    baseline = json.loads((ROOT/'existing-instances-before.json').read_text(encoding='utf-8'))
    for original in baseline['instances']:
        file = installation/'vms/config'/f"leidian{original['index']}.config"
        if hashlib.sha256(file.read_bytes()).hexdigest() != original['config_sha256']:
            raise RuntimeError('Original instance configuration changed; inspect before continuing')
    return state, [str(installation/'adb.exe'), '-P', '5037', '-s', serial]


def read_ui(adb):
    run(adb + ['shell', 'uiautomator', 'dump', '/sdcard/offer-jd-ui.xml'], timeout=25)
    text = run(adb + ['shell', 'cat', '/sdcard/offer-jd-ui.xml'])
    root = ET.fromstring(text[text.index('<?xml'):])
    (ROOT/'current-ui.xml').write_text(text, encoding='utf-8')
    return root


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['status', 'ui', 'screenshot', 'tap', 'swipe', 'back', 'start-boss', 'install'])
    parser.add_argument('--x', type=int); parser.add_argument('--y', type=int)
    parser.add_argument('--x2', type=int); parser.add_argument('--y2', type=int)
    parser.add_argument('--file', default='current.png')
    args = parser.parse_args()
    state, adb = owned()
    if args.command == 'status':
        print(json.dumps({'index': 2, 'serial': state['serial'],
            'boot': run(adb+['shell','getprop','sys.boot_completed']),
            'display': run(adb+['shell','wm','size']),
            'foreground': run(adb+['shell','dumpsys','activity','activities'])[-3000:]}, ensure_ascii=False))
    elif args.command == 'screenshot':
        data = run(adb+['exec-out','screencap','-p'], binary=True)
        if not data.startswith(b'\x89PNG\r\n\x1a\n'): raise RuntimeError('Invalid screenshot')
        file = ROOT / Path(args.file).name; file.write_bytes(data); print(file)
    elif args.command == 'ui':
        root = read_ui(adb)
        print(json.dumps([{key: node.get(key) for key in ['text','content-desc','resource-id','class','package','bounds','clickable']}
            for node in root.iter('node') if node.get('text') or node.get('content-desc') or node.get('clickable')=='true'], ensure_ascii=False))
    elif args.command in ('tap', 'swipe'):
        root = read_ui(adb)
        text = ' '.join(node.get('text','') for node in root.iter('node'))
        if any(word in text for word in ['安全验证','访问异常','操作过于频繁','账号存在异常']):
            raise RuntimeError('Verification/risk notice detected; input stopped')
        points = [(args.x,args.y)] + ([(args.x2,args.y2)] if args.command=='swipe' else [])
        if any(x is None or y is None or not (0<=x<720 and 0<=y<1280) for x,y in points):
            raise ValueError('Coordinates outside dedicated 720x1280 display')
        if args.command == 'tap':
            for node in root.iter('node'):
                bounds = list(map(int,re.findall(r'\d+',node.get('bounds',''))))
                if len(bounds)==4 and bounds[0]<=args.x<=bounds[2] and bounds[1]<=args.y<=bounds[3]:
                    if any(word in node.get('text','') for word in ['立即沟通','打招呼','投递简历','收藏职位']):
                        raise RuntimeError('Account interaction outside research scope')
            print(run(adb+['shell','input','tap',str(args.x),str(args.y)]))
        else: print(run(adb+['shell','input','swipe',*[str(v) for pair in points for v in pair],'500']))
    elif args.command == 'back': print(run(adb+['shell','input','keyevent','4']))
    elif args.command == 'start-boss':
        component = run(adb+['shell','cmd','package','resolve-activity','--brief','-a',
                            'android.intent.action.MAIN','-c','android.intent.category.LAUNCHER',PACKAGE]).splitlines()[-1]
        if not component.startswith(PACKAGE+'/'): raise RuntimeError('BOSS launcher is unavailable')
        print(run(adb+['shell','am','start','-a','android.intent.action.MAIN','-c','android.intent.category.LAUNCHER','-n',component]))
    elif args.command == 'install':
        file = (ROOT / args.file).resolve()
        if not file.is_relative_to(ROOT.resolve()) or file.suffix!='.apk': raise ValueError('Unexpected APK path')
        badging = run([str(Path(state['installation'])/'aapt.exe'),'dump','badging',str(file)])
        package_line = badging.splitlines()[0]
        if "name='"+PACKAGE+"'" not in package_line: raise RuntimeError('APK is not BOSS Zhipin')
        print(package_line)
        print(run(adb+['install',str(file)],timeout=120))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    try: main()
    except Exception as error: print(str(error)); raise SystemExit(1)
