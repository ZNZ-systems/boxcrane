/* Data for dyld, which Blood cannot write: call the first where a program calls the second. */
extern int boxcrane_socketpair(int, int, int, int *), socketpair(int, int, int, int *);
__attribute__((used, section("__DATA,__interpose"))) static const void *const table[] = {boxcrane_socketpair, socketpair};
