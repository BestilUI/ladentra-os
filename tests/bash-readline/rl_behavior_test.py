#!/usr/bin/env python3
import os, pty, select, signal, time, fcntl, termios, struct, sys, subprocess

BASH = sys.argv[1]
LIB = sys.argv[2]
ENV = os.environ.copy(); ENV['LD_LIBRARY_PATH'] = LIB


def spawn():
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
    pid = os.fork()
    if pid == 0:
        os.close(master); os.setsid(); fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
        os.dup2(slave, 0); os.dup2(slave, 1); os.dup2(slave, 2)
        if slave > 2: os.close(slave)
        os.execve(BASH, ['bash', '--noprofile', '--norc', '-i'], ENV)
        os._exit(127)
    os.close(slave)
    return pid, master


def read_until(master, pat, timeout=3):
    buf = b''; end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([master], [], [], 0.02)
        if r:
            try: d = os.read(master, 4096)
            except OSError: break
            if not d: break
            buf += d
            if pat in buf: return buf
    return buf


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except ChildProcessError:
        return False


def reaped(pid):
    try:
        return os.waitpid(pid, os.WNOHANG)[0] != 0
    except ChildProcessError:
        return True


def wait_reaped(pid, timeout=2):
    end = time.time() + timeout
    while time.time() < end:
        if reaped(pid): return True
        time.sleep(0.005)
    return False


def cleanup(pid, master):
    try:
        if alive(pid):
            os.kill(pid, signal.SIGKILL)
        try: os.waitpid(pid, 0)
        except ChildProcessError: pass
    finally:
        os.close(master)


def case_eof():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b'\x04')
    ok = wait_reaped(pid, 2)
    print('ctrl-d exit:', 'PASS' if ok else 'FAIL')
    cleanup(pid, m)


def case_ignoreeof():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b'set -o ignoreeof\n'); read_until(m, b'$ ')
    os.write(m, b'\x04'); time.sleep(0.3)
    out = read_until(m, b'$ ', 0.5)
    alive1 = alive(pid)
    os.write(m, b'\x04'); time.sleep(0.3)
    os.write(m, b'\x04'); time.sleep(0.3)
    os.write(m, b'exit\n'); ok = wait_reaped(pid, 2)
    print('ignoreeof:', 'PASS' if (alive1 and ok) else 'FAIL', repr(out[-80:]))
    cleanup(pid, m)


def case_trap_hup():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b"trap 'echo GOT_HUP' HUP; echo READY_HUP\n"); read_until(m, b'READY_HUP', 2)
    os.kill(pid, signal.SIGHUP); time.sleep(0.4)
    out = read_until(m, b'$ ', 1)
    alive1 = alive(pid)
    os.write(m, b'exit\n'); ok = wait_reaped(pid, 2)
    print('trap HUP:', 'PASS' if (alive1 and b'GOT_HUP' in out and ok) else 'FAIL', repr(out[-120:]))
    cleanup(pid, m)


def case_trap_int():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b"trap 'echo GOT_INT' INT; echo READY_INT\n"); read_until(m, b'READY_INT', 2)
    os.kill(pid, signal.SIGINT); time.sleep(0.4)
    out = read_until(m, b'$ ', 1)
    alive1 = alive(pid)
    os.write(m, b'exit\n'); ok = wait_reaped(pid, 2)
    print('trap INT:', 'PASS' if (alive1 and b'GOT_INT' in out and ok) else 'FAIL', repr(out[-120:]))
    cleanup(pid, m)


def case_ctrl_c_foreground():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b'sleep 5\n'); time.sleep(0.2)
    os.write(m, b'\x03'); time.sleep(0.4)
    out = read_until(m, b'$ ', 2)
    alive1 = alive(pid)
    os.write(m, b'echo AFTER_CTRL_C\n')
    out2 = read_until(m, b'AFTER_CTRL_C', 2)
    os.write(m, b'exit\n'); ok = wait_reaped(pid, 2)
    print('ctrl-c foreground:', 'PASS' if (alive1 and b'AFTER_CTRL_C' in out2 and ok) else 'FAIL', repr(out[-80:]))
    cleanup(pid, m)


def case_job_control():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b'sleep 30 &\n'); time.sleep(0.3)
    os.write(m, b'jobs\n'); out = read_until(m, b'$ ', 1)
    os.write(m, b'kill %1; wait %1; echo JOB_DONE\n'); out2 = read_until(m, b'JOB_DONE', 3)
    os.write(m, b'exit\n'); ok = wait_reaped(pid, 2)
    print('job control:', 'PASS' if (b'sleep 30' in out and b'JOB_DONE' in out2 and ok) else 'FAIL')
    cleanup(pid, m)


def case_noninteractive():
    p = subprocess.run([BASH, '--noprofile', '--norc', '-c', 'echo NONINT_OK'],
                       env=ENV, capture_output=True, text=True, timeout=5)
    print('noninteractive:', 'PASS' if p.returncode == 0 and 'NONINT_OK' in p.stdout else 'FAIL')

case_eof(); case_ignoreeof()
case_ctrl_c_foreground(); case_job_control(); case_noninteractive()

def case_ctrl_c_prompt():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b'\x03'); time.sleep(0.3)
    out = read_until(m, b'$ ', 1)
    alive1 = alive(pid)
    os.write(m, b'echo AFTER_IDLE_INT\n'); out2 = read_until(m, b'AFTER_IDLE_INT', 2)
    os.write(m, b'exit\n'); ok = wait_reaped(pid, 2)
    print('ctrl-c prompt:', 'PASS' if (alive1 and b'AFTER_IDLE_INT' in out2 and ok) else 'FAIL', repr(out[-80:]))
    cleanup(pid, m)

def case_ctrl_z():
    pid, m = spawn(); read_until(m, b'$ ')
    os.write(m, b'sleep 5\n'); time.sleep(0.2)
    os.write(m, b'\x1a'); time.sleep(0.3)
    out = read_until(m, b'Stopped', 1)
    os.write(m, b'jobs\n'); out2 = read_until(m, b'Stopped', 1)
    os.write(m, b'kill %1; wait %1 2>/dev/null; echo Z_DONE\n'); out3 = read_until(m, b'Z_DONE', 3)
    os.write(m, b'exit\n'); ok = wait_reaped(pid, 2)
    print('ctrl-z job control:', 'PASS' if (b'Stopped' in out2 and b'Z_DONE' in out3 and ok) else 'FAIL', repr(out2[-100:]))
    cleanup(pid, m)

case_ctrl_c_prompt()
