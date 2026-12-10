#include <stdio.h>
#include <signal.h>
#include <readline/readline.h>
static int fired;
static void app_hup(int s) { (void)s; }
static void line(char *l) { printf("LINE %s\n", l ? l : "NULL"); }
static int my_getc(FILE *f) {
  if (!fired) { fired = 1; raise(SIGHUP); }
  return rl_getc(f);
}
int main(void) {
  sigset_t s, b;
  sigemptyset(&b); sigaddset(&b, SIGWINCH); sigprocmask(SIG_BLOCK, &b, NULL);
  signal(SIGHUP, app_hup);
  rl_persistent_signal_handlers = 1;
  rl_getc_function = my_getc;
  rl_callback_handler_install("> ", line);
  rl_callback_read_char();
  sigprocmask(SIG_BLOCK, NULL, &s);
  printf("HUP_BLOCKED=%d WINCH_BLOCKED=%d\n", sigismember(&s, SIGHUP), sigismember(&s, SIGWINCH));
  return 0;
}
