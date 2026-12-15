"""[INPUT] Pinned Python archive or audited local runtimes and an optional signed hierarchy helper.
[OUTPUT] Signed macOS Reminders Connector ZIP, with optional dual-architecture runtime.
[POS] Builds the independent service that Palboo and Volair can carry in its application bundle.
[PROTOCOL] Keep connector/AGENTS.md in sync.
"""
import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile


from .server import CONNECTOR_BUILD, CONNECTOR_VERSION

ROOT = Path(__file__).resolve().parent


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def copy_runtime(source, destination, licenses):
    if not (source / 'bin/python3').is_file():
        raise ValueError('Python 运行时缺少解释器')
    shutil.copytree(source, destination, symlinks=True,
                    ignore=shutil.ignore_patterns('venv', '__pycache__', '*.pyc'))
    python = destination / 'bin/python3'
    if python.is_symlink():
        # Keep embedded interpreters as ordinary sealed files on both hosts.
        target = python.resolve(strict=True)
        if not target.is_relative_to(destination.resolve()):
            raise ValueError('Python 运行时解释器必须位于包内')
        python.unlink()
        shutil.copy2(target, python)
    source_licenses = source.parent / 'licenses'
    architecture_licenses = source_licenses / destination.name.removeprefix('runtime-')
    if architecture_licenses.is_dir():
        source_licenses = architecture_licenses
    if source_licenses.is_dir():
        shutil.copytree(source_licenses, licenses)


def assets(engine, args):
    destination = engine / 'runtime'
    if args.intel_runtime:
        for architecture, source in (('arm64', args.runtime), ('x86_64', args.intel_runtime)):
            run('/usr/bin/lipo', '-verify_arch', architecture, source / 'bin/python3')
            copy_runtime(source, engine / f'runtime-{architecture}', engine / 'licenses' / architecture)
        launcher = destination / 'bin/python3'
        launcher.parent.mkdir(parents=True)
        launcher.write_text(
            '#!/bin/sh\n'
            'set -eu\n'
            'architecture="$(/usr/bin/uname -m)"\n'
            'exec "${0%/*}/../../runtime-$architecture/bin/python3" "$@"\n'
        )
        launcher.chmod(0o755)
        return
    if args.runtime:
        copy_runtime(args.runtime, destination, engine / 'licenses')
    else:
        data = args.python_archive
        if not args.sha256 or hashlib.sha256(data.read_bytes()).hexdigest() != args.sha256.lower():
            raise ValueError('Python 归档校验值不匹配')
        with tempfile.TemporaryDirectory() as scratch:
            run('/usr/bin/tar', '-xf', data, '-C', scratch, 'python/licenses',
                'python/install/bin/python3.12', 'python/install/lib/libpython3.12.dylib',
                'python/install/lib/python3.12')
            extracted = Path(scratch) / 'python'
            shutil.copytree(extracted / 'licenses', engine / 'licenses/python')
            (destination / 'bin').mkdir(parents=True)
            shutil.copy2(extracted / 'install/bin/python3.12', destination / 'bin/python3.12')
            (destination / 'bin/python3').symlink_to('python3.12')
            shutil.copytree(extracted / 'install/lib', destination / 'lib', ignore=shutil.ignore_patterns(
                '__pycache__', '*.pyc', 'test', 'tests', 'site-packages', 'ensurepip', 'idlelib',
                'tkinter', '_tkinter*', 'config-3.12-darwin'))


def build_section_reader(hierarchy, sign):
    app = hierarchy / 'Reminders Section Reader.app'
    contents = app / 'Contents'
    macos = contents / 'MacOS'
    macos.mkdir(parents=True)
    name = 'RemindersSectionReader'
    source = ROOT / 'hierarchy'
    profile = {
        'CFBundleIdentifier': 'app.volair.reminders-section-reader',
        'CFBundleName': 'Reminders Section Reader', 'CFBundleDisplayName': '提醒事项分区读取助手',
        'CFBundleExecutable': name, 'CFBundlePackageType': 'APPL',
        'CFBundleVersion': str(CONNECTOR_BUILD), 'CFBundleShortVersionString': CONNECTOR_VERSION,
        'LSMinimumSystemVersion': '14.0', 'LSUIElement': True,
    }
    (contents / 'Info.plist').write_bytes(plistlib.dumps(profile))
    run('/usr/bin/xcrun', 'clang', '-arch', 'arm64', '-arch', 'x86_64',
        '-mmacosx-version-min=14.0', '-fobjc-arc', '-O2', '-framework', 'AppKit',
        '-lsqlite3', source / (name + '.m'), '-o', macos / name)
    run('/usr/bin/codesign', '--sign', sign, '--entitlements',
        source / 'reminders-section-reader.entitlements', app)


def assemble(args, app):
    contents = app / 'Contents'
    engine = contents / 'Resources/engine'
    package = engine / 'connector'
    hierarchy = package / 'hierarchy'
    hierarchy.mkdir(parents=True)
    license_path = engine / 'RemindersConnector-LICENSE.txt'
    shutil.copy2(ROOT.parent / 'LICENSE', license_path)
    for name in ('__init__', 'backend', 'hierarchy_edits', 'server', 'installer', 'cli', 'client'):
        shutil.copy2(ROOT / (name + '.py'), package)
    for name in ('apple_reminders_edit.py', 'apple_reminders_tree.py', 'RemCTL-LICENSE.txt'):
        shutil.copy2(ROOT / 'hierarchy' / name, hierarchy)
    if args.hierarchy_app:
        run('/usr/bin/codesign', '--verify', '--deep', '--strict', args.hierarchy_app)
        run('/usr/bin/ditto', args.hierarchy_app, hierarchy / 'Reminders Editor.app')
        build_section_reader(hierarchy, args.sign)
    assets(engine, args)
    run(engine / 'runtime/bin/python3', '-E', '-s', '-B', '-c',
        'import ssl, sqlite3; from connector import installer, cli', cwd=engine)
    (engine / 'connector-build.json').write_text(json.dumps({'build': CONNECTOR_BUILD}) + '\n')
    profile = {
        'CFBundleIdentifier': 'local.reminders-connector.app',
        'CFBundleName': 'Reminders Connector', 'CFBundleDisplayName': '提醒事项连接器',
        'CFBundleExecutable': 'RemindersConnector', 'CFBundlePackageType': 'APPL',
        'CFBundleVersion': str(CONNECTOR_BUILD), 'CFBundleShortVersionString': CONNECTOR_VERSION,
        'LSMinimumSystemVersion': '14.0', 'LSUIElement': True,
        'NSRemindersFullAccessUsageDescription': '允许连接器在这台 Mac 上读取和编辑你的 Apple 提醒事项。',
    }
    (contents / 'Info.plist').write_bytes(plistlib.dumps(profile))
    macos = contents / 'MacOS'
    macos.mkdir()
    with tempfile.TemporaryDirectory() as scratch:
        slices = []
        sdk = subprocess.check_output(['/usr/bin/xcrun', '--show-sdk-path'], text=True).strip()
        native = ROOT / 'native'
        for arch in ('arm64', 'x86_64'):
            path = Path(scratch) / arch
            target = f'{arch}-apple-macos14.0'
            layout = path.with_suffix('.o')
            run('/usr/bin/xcrun', 'clang', '-fobjc-arc', '-O2', '-isysroot', sdk, '-target', target,
                '-c', native / 'ReminderLayout.m', '-o', layout)
            run('/usr/bin/xcrun', 'swiftc', '-parse-as-library', '-O', '-target',
                target, '-import-objc-header', native / 'ReminderLayout.h',
                native / 'Setup.swift', native / 'Store.swift', layout, '-framework', 'ImageIO', '-o', path)
            slices.append(path)
        run('/usr/bin/lipo', '-create', *slices, '-output', macos / 'RemindersConnector')
    run('/usr/bin/codesign', '--force', '--sign', args.sign, app)
    run('/usr/bin/codesign', '--verify', '--deep', '--strict', app)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    runtimes = parser.add_mutually_exclusive_group(required=True)
    runtimes.add_argument('--python-archive', type=Path)
    runtimes.add_argument('--runtime', type=Path, help='已审核本机 Python 运行时目录，用于开发验收')
    parser.add_argument('--intel-runtime', type=Path,
                        help='与 Apple 芯片的 --runtime 配合，生成共享双架构连接器')
    parser.add_argument('--sha256')
    parser.add_argument('--hierarchy-app', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--sign', required=True)
    args = parser.parse_args()
    if args.intel_runtime and not args.runtime:
        parser.error('--intel-runtime requires an Apple silicon --runtime')
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        app = Path(scratch) / 'Reminders Connector.app'
        assemble(args, app)
        archive = Path(scratch) / 'connector.zip'
        run('/usr/bin/ditto', '-c', '-k', '--keepParent', '--norsrc', app, archive)
        archive.replace(output)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix('.json').write_text(
        json.dumps({'version': CONNECTOR_VERSION, 'build': CONNECTOR_BUILD, 'sha256': digest}, indent=2) + '\n'
    )
    print(output)


if __name__ == '__main__':
    main()
