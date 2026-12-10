#include <stdio.h>
#include <signal.h>
#include <readline/readline.h>
extern int volatile _rl_caught_signal;
static int fired;
static void app_hup(int s) { fprintf(stderr,"app_hup %d\n",s); }
static void line(char *l) { printf("LINE %s\n", l ? l : "NULL"); }
static int my_getc(FILE *f) {
  int r; sigset_t m;
  fprintf(stderr, "my_getc enter fired=%d state=%lx caught=%d\n", fired, rl_readline_state, _rl_caught_signal);
  if (!fired) { fired = 1; raise(SIGHUP); }
  fprintf(stderr, "after raise caught=%d state=%lx\n", _rl_caught_signal, rl_readline_state);
  r = rl_getc(f);
  sigprocmask(SIG_BLOCK, NULL, &m);
  fprintf(stderr, "my_getc after r=%d hup_blocked=%d caught=%d state=%lx\n", r, sigismember(&m, SIGHUP), _rl_caught_signal, rl_readline_state);
  return r;
}
int main(void) {
  sigset_t s;
  signal(SIGHUP, app_hup);
  rl_persistent_signal_handlers = 1;
  rl_getc_function = my_getc;
  rl_callback_handler_install("> ", line);
  fprintf(stderr,"after install state=%lx caught=%d\n",rl_readline_state,_rl_caught_signal);
  rl_callback_read_char();
  sigprocmask(SIG_BLOCK, NULL, &s);
  printf("FINAL_HUP_BLOCKED=%d\n", sigismember(&s, SIGHUP));
  return 0;
}
