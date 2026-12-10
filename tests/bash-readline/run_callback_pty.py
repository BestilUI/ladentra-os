import os, pty, select, subprocess, sys, time
lib = sys.argv[1]; mode = sys.argv[2]
master, slave = pty.openpty()
env = os.environ.copy(); env['LD_LIBRARY_PATH'] = lib
p = subprocess.Popen([os.path.abspath('callback_plain_test'), mode], stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
os.close(slave)
buf = b''
if mode == '0':
    time.sleep(0.2); os.write(master, b'one\n'); time.sleep(0.2); os.write(master, b'two\n')
elif mode == '2':
    time.sleep(0.5)
end = time.time() + 2
while time.time() < end and p.poll() is None:
    r,_,_ = select.select([master], [], [], 0.05)
    if r:
        try: d=os.read(master,4096)
        except OSError: break
        if not d: break
        buf += d
if p.poll() is None:
    p.kill(); p.wait(); print('HANG', buf[-300:])
else:
    print('EXIT', p.returncode, buf[-300:])
os.close(master)
