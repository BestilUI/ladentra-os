#define _GNU_SOURCE
#include <dlfcn.h>
#include <signal.h>
#include <sys/select.h>
#include <time.h>
static int once;
int pselect(int nfds, fd_set *r, fd_set *w, fd_set *e,
            const struct timespec *t, const sigset_t *m) {
  static int (*real)(int, fd_set *, fd_set *, fd_set *, const struct timespec *, const sigset_t *);
  if (!real) real = dlsym(RTLD_NEXT, "pselect");
  if (!once) { once = 1; raise(SIGHUP); }
  return real(nfds, r, w, e, t, m);
}
