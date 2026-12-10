== target check-to-pselect window
EXIT 0
== callback mask restoration
> after install state=80002 caught=0
my_getc enter fired=0 state=8000a caught=0
after raise caught=1 state=8000a
app_hup 1
my_getc after r=-1 hup_blocked=0 caught=0 state=8000a
LINE NULL
> FINAL_HUP_BLOCKED=0
== callback pre-blocked signal preservation
> LINE NULL
> HUP_BLOCKED=0 WINCH_BLOCKED=1
== callback normal input
EXIT 0 b'\x1b[?2004h> one\r\n\x1b[?2004l\rLINE:one\r\n\x1b[?2004h> two\r\n\x1b[?2004l\rLINE:two\r\n\x1b[?2004h> \x1b[?2004l\rDONE nlines=2\r\n'
== callback timeout
EXIT 0 b''
== callback EOF
> LINE:NULL
> EOF_RETURN nlines=1
== SIGINT trap
SIG INT ok 10 bad 0
== Bash behavior
ctrl-d exit: PASS
ignoreeof: PASS b'\x1b[?2004l\r\r\nUse "exit" to leave the shell.\r\n\x1b[?2004hbash-5.3$ '
ctrl-c foreground: PASS b'sleep 5\r\n\x1b[?2004l\r^C\r\n\x1b[?2004hbash-5.3$ '
job control: PASS
noninteractive: PASS
ctrl-c prompt: PASS b'^C\x1b[?2004l\r\x1b[?2004h\x1b[?2004l\r\r\n\x1b[?2004hbash-5.3$ '
