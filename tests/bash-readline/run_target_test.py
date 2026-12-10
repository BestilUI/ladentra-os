import os, pty, subprocess, sys
lib = sys.argv[1]
master, slave = pty.openpty()
env = os.environ.copy()
env['LD_PRELOAD'] = os.path.abspath('pselect_raise.so')
env['LD_LIBRARY_PATH'] = lib
p = subprocess.Popen([os.path.abspath('target_race')], stdin=slave, stdout=slave, stderr=slave, env=env)
os.close(slave)
try:
    p.wait(timeout=1.5)
    print('EXIT', p.returncode)
except subprocess.TimeoutExpired:
    p.kill(); p.wait(); print('HANG')
os.close(master)
