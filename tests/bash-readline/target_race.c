#include <stdio.h>
#include <signal.h>
#include <readline/readline.h>
static void h(int s) { (void)s; rl_pending_input = EOF; }
int main(void) {
  signal(SIGHUP, h);
  rl_catch_signals = 0;
  char *line = readline("> ");
  return line ? 0 : 0;
}
