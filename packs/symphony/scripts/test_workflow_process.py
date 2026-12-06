# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Actual process death and deadlines, without an agent or external service."""
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import os
import time
import unittest
from unittest.mock import Mock, patch

from workflow_process import GuardedProcess, stop_group


class ProcessTests(unittest.TestCase):
    def test_parent_death_at_watcher_start_and_signal_during_deadline_cleanup(self):
        child = ('from pathlib import Path;import os,signal,sys,time;'
                 'signal.signal(signal.SIGTERM,signal.SIG_IGN);'
                 'Path(sys.argv[2]).write_text(str(os.getpid()));p=Path(sys.argv[1]);'
                 '\nwhile True:\n p.write_text(str(time.time()));time.sleep(.02)')
        probe = '''import os,signal,sys,time
from pathlib import Path
from unittest.mock import patch
import workflow_process as workflow
folder=Path(sys.argv[1]);phase=sys.argv[2]
reader,writer=os.pipe()
if phase=='startup': os.close(writer)
original_start=workflow.threading.Thread.start
original_stop=workflow.stop_group
original_launch=workflow.subprocess.Popen
def launch(*args,**kwargs):
    process=original_launch(*args,**kwargs)
    if phase=='spawn':
        until=time.monotonic()+3
        while not (folder/'child.pid').exists() and time.monotonic()<until: time.sleep(.01)
        os.kill(os.getpid(),signal.SIGTERM)
    return process
def start(thread):
    until=time.monotonic()+3
    while not (folder/'child.pid').exists() and time.monotonic()<until: time.sleep(.01)
    original_start(thread)
    if phase=='startup': thread.join();time.sleep(.05)
def stop(process):
    record=folder/'cleanups'
    record.write_text(record.read_text()+'1' if record.exists() else '1')
    if phase=='cleanup': os.kill(os.getpid(),signal.SIGINT)
    original_stop(process)
with patch.object(workflow.threading.Thread,'start',start),patch.object(workflow,'stop_group',stop),patch.object(workflow.subprocess,'Popen',launch):
    raise SystemExit(workflow.guard(reader,time.time()+(.3 if phase=='cleanup' else 10),
        [sys.executable,'-B','-c',sys.argv[3],str(folder/'heartbeat'),str(folder/'child.pid')]))
'''
        for phase, expected in [('startup', 143), ('cleanup', 124), ('spawn', 143)]:
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                process = subprocess.Popen([sys.executable, '-B', '-c', probe, folder, phase, child],
                    cwd=Path(__file__).parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    self.assertEqual(process.wait(timeout=5), expected)
                    self.assertTrue((root/'cleanups').exists(), 'guardian exited without cleanup')
                    self.assertEqual((root/'cleanups').read_text(), '1', 'cleanup ran more than once')
                    previous = (root/'heartbeat').read_text(); time.sleep(.15)
                    self.assertEqual((root/'heartbeat').read_text(), previous, 'owned child survived cleanup')
                finally:
                    if (root/'child.pid').exists():
                        try:
                            os.kill(int((root/'child.pid').read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=3)

    def test_cancellation_cleans_slow_leader_and_term_resistant_child_before_caller_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            heartbeat = Path(folder) / 'heartbeat'
            child_pid = Path(folder) / 'child.pid'
            child = ('from pathlib import Path;import os,signal,sys,time;'
                     'signal.signal(signal.SIGTERM,signal.SIG_IGN);'
                     'Path(sys.argv[2]).write_text(str(os.getpid()));p=Path(sys.argv[1]);'
                     '\nwhile True:\n p.write_text(str(time.time()));time.sleep(.02)')
            leader = ('from pathlib import Path;import signal,subprocess,sys,time;'
                      'signal.signal(signal.SIGTERM,lambda *_:(time.sleep(1.5),sys.exit(0)));'
                      'subprocess.Popen([sys.executable,"-B","-c",sys.argv[3],sys.argv[1],sys.argv[2]],'
                      'stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);'
                      '\nwhile True: time.sleep(.02)')
            process = GuardedProcess([sys.executable, '-B', '-c', leader, str(heartbeat), str(child_pid), child],
                                     deadline=time.time()+15, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                until = time.monotonic()+5
                while not heartbeat.exists() and time.monotonic()<until:
                    time.sleep(.01)
                self.assertTrue(heartbeat.exists(), 'child never became ready')
                started = time.monotonic()
                process.terminate()
                _, diagnostic = process.communicate(timeout=2)
                self.assertLess(time.monotonic()-started, 2, diagnostic.decode(errors='replace'))
                previous = heartbeat.read_text(); time.sleep(.15)
                self.assertEqual(heartbeat.read_text(), previous, 'child survived guardian cancellation')
            finally:
                if child_pid.exists():
                    try:
                        os.kill(int(child_pid.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=3)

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
