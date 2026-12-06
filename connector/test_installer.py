"""[INPUT] An isolated install directory, fake signatures and a simulated login service.
[OUTPUT] Version policy and rollback assertions without starting an installed service.
[POS] Installer regression tests. See connector/AGENTS.md.
"""
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from . import installer


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(installer.Path, 'home', return_value=self.root))
        self.directory = self.root / 'service'
        self.discovery = self.root / 'runtime.json'
        self.definition = self.root / 'Library/LaunchAgents' / (installer.LABEL + '.plist')
        self.app = self.directory / 'Reminders Connector.app'
        self.source = self.root / 'source.app'
        self.write_app(self.source, installer.CONNECTOR_BUILD)
        self.signature = self.enterContext(patch.object(installer.subprocess, 'run'))
        self.signature.return_value.stderr = 'designated => identifier "fixture"'
        self.consent = self.enterContext(patch.object(installer, 'authorize_app'))
        self.health = self.enterContext(patch.object(installer, 'health'))
        self.launch = self.enterContext(patch.object(installer, 'launch'))
        self.wait = self.enterContext(patch.object(installer, 'wait_for_exit'))

    def write_app(self, app, build):
        contents = app / 'Contents'
        contents.mkdir(parents=True)
        (contents / 'Info.plist').write_bytes(plistlib.dumps({
            'CFBundleIdentifier': installer.APP_ID,
            'CFBundleVersion': str(build),
        }))

    def installed(self, build):
        self.write_app(self.app, build)
        self.definition.parent.mkdir(parents=True)
        self.definition.write_bytes(plistlib.dumps(installer.settings(self.app, self.directory, 41937)))
        self.launch.return_value = subprocess.CompletedProcess(
            [], 0, stdout=f'path = {self.definition}', stderr='')

    def test_older_installer_reuses_newer_healthy_service(self):
        build = installer.CONNECTOR_BUILD + 1
        self.installed(build)
        original = self.definition.read_bytes()
        self.assertEqual(installer.install(self.source, self.directory, self.discovery), self.app)
        self.consent.assert_called_once_with(self.app, False)
        self.assertEqual(self.health.call_args.args[-1], build)
        self.assertEqual([call.args[0] for call in self.launch.call_args_list], ['print'])
        self.assertEqual(self.definition.read_bytes(), original)

    def test_newer_stopped_app_is_never_replaced_by_old_installer(self):
        build = installer.CONNECTOR_BUILD + 1
        self.installed(build)
        self.launch.return_value = subprocess.CompletedProcess([], 1, stdout='', stderr='')
        with self.assertRaisesRegex(RuntimeError, str(build)):
            installer.install(self.source, self.directory, self.discovery)
        self.health.assert_not_called()
        self.assertEqual(installer.bundle_build(self.app), build)

    def test_install_stops_before_replacement_when_signature_is_different(self):
        self.installed(installer.CONNECTOR_BUILD - 1)
        def sign(*args, **kwargs):
            command = args[0]
            if command[0].endswith('/ditto'):
                self.write_app(Path(command[-1]), installer.CONNECTOR_BUILD)
            if '--test-requirement' in command:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0, stderr='designated => identifier "fixture"')
        self.signature.side_effect = sign
        with self.assertRaises(subprocess.CalledProcessError):
            installer.install(self.source, self.directory, self.discovery)
        self.assertEqual([call.args[0] for call in self.launch.call_args_list], ['print'])
        self.assertEqual(installer.bundle_build(self.app), installer.CONNECTOR_BUILD - 1)
