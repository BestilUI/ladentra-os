import os,pty,select,signal,time,fcntl,termios,struct,sys
BASH=sys.argv[1]; LIB=sys.argv[2]; SIG=getattr(signal,'SIG'+sys.argv[3]); N=int(sys.argv[4]) if len(sys.argv)>4 else 10
env=os.environ.copy(); env['LD_LIBRARY_PATH']=LIB
def spawn():
    m,s=pty.openpty(); fcntl.ioctl(s,termios.TIOCSWINSZ,struct.pack('HHHH',24,80,0,0))
    pid=os.fork()
    if pid==0:
        os.close(m); os.setsid(); fcntl.ioctl(s,termios.TIOCSCTTY,0); os.dup2(s,0); os.dup2(s,1); os.dup2(s,2)
        if s>2: os.close(s)
        os.execve(BASH,['bash','--noprofile','--norc','-i'],env); os._exit(127)
    os.close(s); return pid,m
def rd(m,t=0.5):
    b=b''; end=time.time()+t
    while time.time()<end:
        r,_,_=select.select([m],[],[],0.02)
        if r:
            try:d=os.read(m,4096)
            except OSError:break
            if not d:break
            b+=d
    return b
def alive(pid):
    try: os.kill(pid,0); return True
    except ProcessLookupError: return False
ok=0; bad=0
for i in range(N):
    pid,m=spawn(); rd(m,0.5)
    name=sys.argv[3]
    os.write(m, f"trap 'echo GOT_{name}' {name}; echo READY_{name}\n".encode()); rd(m,0.7)
    os.kill(pid,SIG); time.sleep(0.4)
    out=rd(m,0.5)
    got=(f'GOT_{name}'.encode() in out)
    live=alive(pid)
    if got:
        ok+=1
    else:
        bad+=1; print('BAD',i,'got',got,'alive',live,'out',repr(out[-150:]))
    if live:
        os.write(m,b'exit\n'); time.sleep(0.1)
    try: os.kill(pid,signal.SIGKILL)
    except: pass
    try: os.waitpid(pid,0)
    except: pass
    os.close(m)
print('SIG',sys.argv[3],'ok',ok,'bad',bad)
