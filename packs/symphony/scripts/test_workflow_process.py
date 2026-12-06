# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Actual process death and deadlines, without an agent or external service."""
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from workflow_process import GuardedProcess, stop_group


class ProcessTests(unittest.TestCase):
    def test_denied_liveness_probe_still_requires_forced_cleanup(self):
        process = Mock(pid=12345)
        forced = []
        def signal_group(pid, number):
            if number == 0:
                raise PermissionError('liveness probe denied')
            if number == signal.SIGKILL:
                forced.append(pid)
        with patch('workflow_process.os.killpg', side_effect=signal_group):
            stop_group(process)
        self.assertEqual(forced, [process.pid])

    def test_denied_terminating_signal_is_never_accepted_as_cleanup(self):
        process = Mock(pid=12345)
        def signal_group(pid, number):
            if number == 0 or number == signal.SIGKILL:
                raise PermissionError('signal denied')
        with patch('workflow_process.os.killpg', side_effect=signal_group):
            with self.assertRaises(PermissionError):
                stop_group(process)

    def test_transient_probe_denial_waits_for_confirmed_group_exit(self):
        process = Mock(pid=12345)
        probes = []
        def signal_group(pid, number):
            if number == signal.SIGKILL:
                self.fail('forced termination ran before observing the exiting group disappear')
            if number == 0:
                probes.append(number)
                if len(probes) == 1:
                    raise PermissionError('group is temporarily unobservable')
                raise ProcessLookupError('group exited')
        with patch('workflow_process.os.killpg', side_effect=signal_group):
            stop_group(process)
        self.assertEqual(len(probes), 2)

    def test_background_child_stops_even_after_its_command_leader_exits(self):
        with tempfile.TemporaryDirectory() as folder:
            heartbeat = Path(folder) / 'heartbeat'
            child = 'from pathlib import Path;import sys,time\np=Path(sys.argv[1])\nwhile True:\n p.write_text(str(time.time()));time.sleep(.02)'
            leader = ('from pathlib import Path;import subprocess,sys,time;'
                      'child=subprocess.Popen([sys.executable,"-B","-c",sys.argv[2],sys.argv[1]],'
                      'stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL);'
                      '\nwhile not Path(sys.argv[1]).exists():\n'
                      ' if child.poll() is not None: raise SystemExit(child.returncode)\n'
                      ' time.sleep(.01)')
            process = GuardedProcess([sys.executable, '-B', '-c', leader, str(heartbeat), child], deadline=time.time()+10,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            _, diagnostic = process.communicate(timeout=8)
            self.assertEqual(process.returncode, 0, diagnostic.decode(errors='replace'))
            previous = heartbeat.read_text(); time.sleep(.15)
            self.assertEqual(heartbeat.read_text(), previous, 'background child outlived its exited leader')

    def test_deadline_stops_the_owned_child_group(self):
        process = GuardedProcess([sys.executable, '-B', '-c', 'import time;time.sleep(20)'],
                                 deadline=time.time() + 0.2, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process.communicate(timeout=5)
        self.assertEqual(process.returncode, 124)

    def test_controller_exit_stops_its_child(self):
        with tempfile.TemporaryDirectory() as folder:
            heartbeat = Path(folder) / 'heartbeat'
            child = ('from pathlib import Path;import sys,time; p=Path(sys.argv[1]);'
                     '\nwhile True:\n p.write_text(str(time.time()));time.sleep(.02)')
            parent = ('from workflow_process import GuardedProcess;from pathlib import Path;import os,sys,time;'
                      'p=GuardedProcess([sys.executable,"-B","-c",sys.argv[2],sys.argv[1]],deadline=time.time()+20);'
                      '\nwhile not Path(sys.argv[1]).exists(): time.sleep(.01)\nos._exit(23)')
            process = subprocess.run([sys.executable, '-B', '-c', parent, str(heartbeat), child],
                cwd=Path(__file__).parent, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            self.assertEqual(process.returncode, 23, process.stderr)
            time.sleep(0.2)
            previous = heartbeat.read_text()
            time.sleep(0.1)
            self.assertEqual(heartbeat.read_text(), previous, 'orphaned child kept running after its controller exited')


if __name__ == '__main__':
    unittest.main()
