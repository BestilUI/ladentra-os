#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <readline/readline.h>
static int nlines;
static void line(char *l) {
  printf("LINE:%s\n", l ? l : "NULL");
  nlines++;
}
int main(int argc, char **argv) {
  int mode = argc > 1 ? atoi(argv[1]) : 0;
  if (mode == 2) rl_set_timeout(0, 100000);
  rl_callback_handler_install("> ", line);
  if (mode == 2) {
    rl_callback_read_char();
    printf("TIMEOUT_RETURN nlines=%d\n", nlines);
    rl_callback_handler_remove();
    return 0;
  }
  if (mode == 3) {
    rl_callback_read_char();
    printf("EOF_RETURN nlines=%d\n", nlines);
    rl_callback_handler_remove();
    return 0;
  }
  while (nlines < 2) rl_callback_read_char();
  rl_callback_handler_remove();
  printf("DONE nlines=%d\n", nlines);
  return 0;
}
