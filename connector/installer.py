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
from .server import CONNECTOR_BUILD, CONNECTOR_ID, DATA, HOST, PORT, PROTOCOL_VERSION

LABEL = 'local.reminders-connector.service'
APP_ID = 'local.reminders-connector.app'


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


def health(target, directory, port, build, *, wait=45):
    deadline = time.monotonic() + wait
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
            if (response.status != 200 or facts.get('service') != CONNECTOR_ID
                    or facts.get('connectorBuild') != build
                    or facts.get('protocolVersion') != PROTOCOL_VERSION):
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


def bundle_build(app):
    if app.is_symlink():
        raise RuntimeError('连接器安装路径指向其他应用')
    with (app / 'Contents/Info.plist').open('rb') as handle:
        metadata = plistlib.load(handle)
    build = metadata.get('CFBundleVersion')
    if metadata.get('CFBundleIdentifier') != APP_ID or not re.fullmatch(r'[1-9][0-9]*', str(build)):
        raise RuntimeError('连接器身份或构建号无效')
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    return int(build)


def authorize_app(app, allow_prompt):
    op = 'authorize' if allow_prompt else 'status'
    if not EventKit(app).request({'op': op}).get('authorized'):
        raise RuntimeError('请允许连接器访问 Apple 提醒事项。')


def install(source, directory=DATA, discovery=DISCOVERY, *, allow_prompt=False):
    if bundle_build(source) != CONNECTOR_BUILD:
        raise RuntimeError('安装器和连接器构建号不一致')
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
        installed_build = bundle_build(app) if app.exists() or app.is_symlink() else 0
        if installed_build and installed_build >= CONNECTOR_BUILD:
            authorize_app(app, allow_prompt)
            if old.returncode == 0:
                health(target, directory, port, installed_build, wait=8)
                return app
            if installed_build > CONNECTOR_BUILD:
                raise RuntimeError(f'已安装更新的提醒事项连接器（构建号 {installed_build}），请打开该版本恢复连接。')
        authorize_app(source, allow_prompt)
        saved_runtime = [item.read_bytes() if item.is_file() else None for item in live_files]
        with tempfile.TemporaryDirectory(prefix='.connector-update-', dir=directory) as stage:
            stash = Path(stage) / 'previous.app'
            prepared = Path(stage) / 'next.app'
            subprocess.run(['/usr/bin/ditto', str(source), str(prepared)], check=True)
            if bundle_build(prepared) != CONNECTOR_BUILD:
                raise RuntimeError('准备安装的连接器构建号已变化')
            if installed_build:
                described = subprocess.run(
                    ['/usr/bin/codesign', '-d', '-r-', str(app)], capture_output=True, text=True, check=True
                )
                requirement = next((line.removeprefix('designated => ') for line in described.stdout.splitlines()
                                    if line.startswith('designated => ')), '')
                if not requirement:
                    raise RuntimeError('无法核对已安装连接器的签名身份')
                subprocess.run(['/usr/bin/codesign', '--verify', '--test-requirement', '=' + requirement,
                                str(prepared)], check=True)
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
                health(target, directory, port, CONNECTOR_BUILD)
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
    # Ensure Launch Services attributes consent to the standalone connector,
    # even when setup was launched from a client application's embedded copy.
    with tempfile.TemporaryDirectory(prefix='reminders-setup-') as temporary:
        standalone = Path(temporary) / 'Reminders Connector.app'
        subprocess.run(['/usr/bin/ditto', str(source), str(standalone)], check=True)
        app = install(standalone, allow_prompt=True)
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
