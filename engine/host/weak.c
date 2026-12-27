/* Data for the linker, which Blood cannot write: libboxcrane.dylib may be missing. */
extern int boxcrane_socketpair(int, int, int, int *) __attribute__((weak_import));
__attribute__((used)) static const void *const weak = boxcrane_socketpair;
