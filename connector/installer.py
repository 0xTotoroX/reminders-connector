"""[INPUT] Explicit setup request, signed connector app and the current GUI login domain.
[OUTPUT] Rollback-capable installation, private runtime discovery and optional folder consent.
[POS] Invoked by the setup window; neither host owns the background process.
[PROTOCOL] Keep connector/AGENTS.md in sync.
"""
import argparse
import fcntl
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import sys
import tempfile
import time

from .backend import ConnectorError, DISCOVERY, EventKit, Hierarchy, write_private
from .server import CONNECTOR_BUILD, CONNECTOR_ID, DATA, HOST, PORT

LABEL = 'local.reminders-connector.service'


def launch(*arguments, check=True):
    return subprocess.run(['/bin/launchctl', *arguments], capture_output=True, text=True, check=check, timeout=20)


def wait_for_exit(target):
    deadline = time.monotonic() + 10
    while launch('print', target, check=False).returncode == 0:
        if time.monotonic() >= deadline:
            raise RuntimeError('提醒事项服务尚未退出')
        time.sleep(0.1)


def free_port():
    with socket.socket() as sock:
        try:
            sock.bind((HOST, PORT))
        except OSError:
            sock.bind((HOST, 0))
        return sock.getsockname()[1]


def settings(app, directory, port):
    engine = app / 'Contents/Resources/engine'
    return {
        'Label': LABEL, 'WorkingDirectory': str(engine),
        'ProgramArguments': [str(engine / 'runtime/bin/python3'), '-E', '-s', '-B', '-m',
                             'connector.server', '--app', str(app), '--data', str(directory), '--port', str(port)],
        'RunAtLoad': True, 'KeepAlive': True, 'ProcessType': 'Standard',
        'StandardErrorPath': str(directory / 'connector.err.log'),
    }


def health(target, directory, port):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        state = launch('print', target, check=False)
        pid = re.search(r'^\s*pid = (\d+)\s*$', state.stdout, re.M)
        connection = HTTPConnection(HOST, port, timeout=8)
        try:
            runtime = json.loads((directory / 'runtime.json').read_bytes())
            if not pid or int(pid[1]) != runtime.get('pid') or port != runtime.get('port'):
                time.sleep(0.1)
                continue
            connection.request('GET', '/api/health')
            response = connection.getresponse()
            facts = json.load(response)
            if response.status != 200 or facts.get('service') != CONNECTOR_ID or facts.get('connectorBuild') != CONNECTOR_BUILD:
                raise ValueError('连接器版本未就绪')
            if not facts.get('remindersAuthorized'):
                raise PermissionError('服务未获得提醒事项权限')
            connection.request('POST', '/api/reminders/sync', body='{"op":"calendars"}',
                               headers={'Authorization': 'Bearer ' + runtime['token'], 'Content-Type': 'application/json'})
            response = connection.getresponse()
            if response.status == 200 and isinstance(json.load(response).get('calendars'), list):
                return
        except (OSError, KeyError, ValueError):
            pass
        finally:
            connection.close()
        time.sleep(0.25)
    raise RuntimeError('连接器启动后未能确认 Apple 提醒事项的读取权限')


def install(source, directory=DATA, discovery=DISCOVERY):
    if not EventKit(source).request({'op': 'status'}).get('authorized'):
        raise RuntimeError('安装前需允许访问提醒事项')
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    discovery.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    definition = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
    domain = f'gui/{os.getuid()}'
    target = f'{domain}/{LABEL}'
    app = directory / 'Reminders Connector.app'
    live_files = [directory / 'connection.json', directory / 'runtime.json']
    with (discovery.parent / '.hub-install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = definition.read_bytes() if definition.exists() else None
        old = launch('print', target, check=False)
        if old.returncode == 0 and (not prior or f'path = {definition}' not in old.stdout):
            raise RuntimeError('当前已有从其他位置安装的提醒事项服务')
        if prior:
            arguments = plistlib.loads(prior)
            if (arguments.get('Label') != LABEL or 'connector.server' not in arguments.get('ProgramArguments', [])):
                raise RuntimeError('同名登录服务属于另一个程序')
            arguments = arguments['ProgramArguments']
            port = int(arguments[arguments.index('--port') + 1])
        else:
            port = free_port()
        legacy = Path.home() / '.local/share/0xTotoro/runtime.json'
        if discovery.is_symlink() and discovery.resolve() not in {live_files[0].resolve(), legacy.resolve()}:
            raise RuntimeError('连接发现记录已指向另一个服务')
        if discovery.exists() and not discovery.is_symlink():
            raise RuntimeError('连接发现记录需要人工核对')
        saved_runtime = [item.read_bytes() if item.is_file() else None for item in live_files]
        with tempfile.TemporaryDirectory(prefix='.connector-update-', dir=directory) as stage:
            stash = Path(stage) / 'previous.app'
            prepared = Path(stage) / 'next.app'
            subprocess.run(['/usr/bin/ditto', str(source), str(prepared)], check=True)
            subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(prepared)], check=True)
            stopped = promoted = wrote_definition = started = False
            try:
                if old.returncode == 0:
                    launch('bootout', target)
                    stopped = True
                    wait_for_exit(target)
                if app.is_symlink():
                    raise RuntimeError('连接器安装路径指向其他应用')
                if app.exists():
                    app.rename(stash)
                prepared.rename(app)
                promoted = True
                write_private(definition, plistlib.dumps(settings(app, directory, port)))
                wrote_definition = True
                launch('bootstrap', domain, str(definition))
                started = True
                health(target, directory, port)
                link = Path(stage) / 'discovery'
                link.symlink_to(live_files[0])
                link.replace(discovery)
            except Exception:
                if started:
                    launch('bootout', target)
                    wait_for_exit(target)
                if promoted:
                    app.rename(prepared)
                if stash.exists():
                    stash.rename(app)
                if wrote_definition:
                    if prior is None:
                        definition.unlink(missing_ok=True)
                    else:
                        write_private(definition, prior)
                    for item, data in zip(live_files, saved_runtime):
                        if data is None:
                            item.unlink(missing_ok=True)
                        else:
                            write_private(item, data)
                if stopped:
                    launch('bootstrap', domain, str(definition))
                raise
    return app


def configure(source):
    # Launch Services attributes Reminders access differently inside Volair.
    # Request it from the standalone application identity used by the service.
    with tempfile.TemporaryDirectory(prefix='volair-reminders-setup-') as temporary:
        standalone = Path(temporary) / 'Reminders Connector.app'
        subprocess.run(['/usr/bin/ditto', str(source), str(standalone)], check=True)
        subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(standalone)], check=True)
        if not EventKit(standalone).request({'op': 'authorize'}).get('authorized'):
            raise RuntimeError('请允许连接器访问 Apple 提醒事项。')
        app = install(standalone)
    hierarchy = app / 'Contents/Resources/engine/connector/hierarchy/apple_reminders_edit.py'
    try:
        return Hierarchy(hierarchy).call('authorize-section-folder', timeout=130).get('authorized') is True
    except ConnectorError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--configure-sections', action='store_true')
    args = parser.parse_args()
    try:
        if args.configure_sections:
            print(json.dumps({'sectionsAuthorized': configure(args.source)}))
        else:
            install(args.source)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
