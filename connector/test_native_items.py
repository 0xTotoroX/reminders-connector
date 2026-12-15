"""Compile synthetic ReminderKit projections, independent of live TCC and personal reminders."""
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == 'darwin', 'Apple Objective-C runtime required')
class NativeItemsTests(unittest.TestCase):
    def test_each_missing_private_method_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / 'check'
            source = Path(__file__).parent / 'native' / 'ReminderItemsTests.m'
            subprocess.run(['xcrun', 'clang', '-fobjc-arc', '-fblocks', str(source), '-framework', 'Foundation',
                            '-framework', 'EventKit', '-framework', 'ImageIO', '-framework', 'CoreGraphics', '-o', str(program)], check=True)
            subprocess.run([program], check=True)
