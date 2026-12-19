"""Local model servers never outlive Leswi (found 2026-10-31: four llama-server processes left from earlier sessions,
one holding the graphics card). A child bound to Leswi's job ends when Leswi's process ends, however it ends."""
import os
import pathlib
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import local_model

PARENT = r'''
import subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from memorynet import local_model
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
print(child.pid, local_model._bind_to_us(child), flush=True)
time.sleep(60)
'''


@unittest.skipUnless(os.name == 'nt', 'Windows job objects')
class CleanupTests(unittest.TestCase):
    def test_a_bound_child_dies_when_its_parent_is_killed(self):
        parent = subprocess.Popen([sys.executable, '-c', PARENT, str(pathlib.Path(__file__).resolve().parents[1])],
                                  stdout=subprocess.PIPE, text=True)
        try:
            pid, bound = parent.stdout.readline().split()
            self.assertEqual(bound, 'True')
            parent.kill()  # not a clean close: killed outright
            parent.wait(10)
            for _ in range(100):
                listed = subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/NH'], capture_output=True).stdout or b''
                gone = str(pid).encode() not in listed
                if gone:
                    break
                time.sleep(0.1)
            self.assertTrue(gone, 'the child outlived its parent')
        finally:
            if parent.poll() is None:
                parent.kill()


if __name__ == '__main__':
    unittest.main()
