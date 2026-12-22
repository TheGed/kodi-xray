/* xray-engine on Android: starts CPython with the files beside it.
 *
 * Android lets an app's child process run a program only through the system's own linker
 * (/system/bin/linker64 <this file>), so this is a plain position-independent program. Built
 * without the NDK, like infra/android-capture: the few libc functions it needs are declared here. */
typedef __SIZE_TYPE__ size_t;
extern void __libc_init(void*, void (*)(void), int (*)(int, char**, char**), void const*) __attribute__((noreturn));
extern int Py_BytesMain(int, char**);
extern int setenv(const char*, const char*, int);
extern size_t strlen(const char*);
extern void* memcpy(void*, const void*, size_t);

#define PATH 1024
#define ARGS 64

static int run(int argc, char** argv, char** envp) {
  static char home[PATH + 16], script[PATH + 32];
  static char* args[ARGS + 2];
  size_t n;
  (void)envp;
  if (argc < 1 || argc > ARGS) return 2;
  n = strlen(argv[0]);
  if (n >= PATH) return 2;
  while (n && argv[0][n - 1] != '/') n--;
  memcpy(home, argv[0], n);
  memcpy(home + n, "_internal", 10);
  memcpy(script, home, n + 9);
  memcpy(script + n + 9, "/main.pyc", 10);
  if (setenv("PYTHONHOME", home, 1)) return 2;
  args[0] = argv[0];
  args[1] = script;
  for (int i = 1; i < argc; i++) args[i + 1] = argv[i];
  return Py_BytesMain(argc + 1, args);
}

static void (*const none[])(void) = {0};
struct arrays { void (*const *preinit)(void); void (*const *init)(void); void (*const *fini)(void); void* pad[3]; };
static const struct arrays start_arrays = {none, none, none, {0, 0, 0}};

__attribute__((noreturn, used)) void begin(void* sp) { __libc_init(sp, 0, run, &start_arrays); }

__attribute__((naked, noreturn, used)) void _start(void) {
#if defined(__arm__)
  __asm__("mov r0, sp\n bic r1, sp, #7\n mov sp, r1\n b begin\n");
#else
  __asm__("mov x0, sp\n b begin\n");
#endif
}
