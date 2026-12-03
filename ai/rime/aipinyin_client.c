// aipinyin_client: Lua module used by aipinyin.lua inside Rime.
//   reply, err = request(socket_path, line, timeout_ms)
//   ms = now_ms()   -- CLOCK_MONOTONIC, the same clock as Python's time.monotonic()
// request() sends one line to a Unix socket and reads one line back. The whole exchange (connect,
// send, receive) has a hard deadline, so a slow or missing daemon can never stall typing.
#include <errno.h>
#include <poll.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "lauxlib.h"
#include "lua.h"

static long long now_ms(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (long long)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int fail(lua_State* L, int fd, const char* why) {
  if (fd >= 0) close(fd);
  lua_pushnil(L);
  lua_pushstring(L, why);
  return 2;
}

static int l_request(lua_State* L) {
  size_t path_len, msg_len;
  const char* path = luaL_checklstring(L, 1, &path_len);
  const char* msg = luaL_checklstring(L, 2, &msg_len);
  long long deadline = now_ms() + luaL_optinteger(L, 3, 80);

  struct sockaddr_un addr = {.sun_family = AF_UNIX};
  if (path_len >= sizeof addr.sun_path) return fail(L, -1, "socket path too long");
  memcpy(addr.sun_path, path, path_len + 1);

  int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
  if (fd < 0) return fail(L, -1, "socket");
  // A Unix-socket connect either completes at once or fails (no daemon, full backlog).
  if (connect(fd, (struct sockaddr*)&addr, sizeof addr) < 0) return fail(L, fd, "connect");

  char buf[4096];
  size_t sent = 0, got = 0;
  for (;;) {
    long long left = deadline - now_ms();
    if (left <= 0) return fail(L, fd, "timeout");
    struct pollfd p = {.fd = fd, .events = sent < msg_len ? POLLOUT : POLLIN};
    int r = poll(&p, 1, (int)left);
    if (r < 0 && errno == EINTR) continue;
    if (r < 0) return fail(L, fd, "poll");
    if (r == 0) return fail(L, fd, "timeout");
    if (sent < msg_len) {
      ssize_t n = send(fd, msg + sent, msg_len - sent, MSG_NOSIGNAL);
      if (n < 0 && (errno == EAGAIN || errno == EINTR)) continue;
      if (n < 0) return fail(L, fd, "send");
      sent += (size_t)n;
      continue;
    }
    ssize_t n = recv(fd, buf + got, sizeof buf - got, 0);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) continue;
    if (n < 0) return fail(L, fd, "recv");
    if (n == 0) break;  // daemon closed the connection
    got += (size_t)n;
    char* nl = memchr(buf, '\n', got);
    if (nl) {
      got = (size_t)(nl - buf);
      break;
    }
    if (got == sizeof buf) return fail(L, fd, "reply too long");
  }
  close(fd);
  lua_pushlstring(L, buf, got);
  return 1;
}

static int l_now_ms(lua_State* L) {
  lua_pushinteger(L, now_ms());
  return 1;
}

int luaopen_aipinyin_client(lua_State* L) {
  static const luaL_Reg fns[] = {{"request", l_request}, {"now_ms", l_now_ms}, {NULL, NULL}};
  luaL_newlib(L, fns);
  return 1;
}
