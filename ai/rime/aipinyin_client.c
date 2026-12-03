// aipinyin_client: Lua module used by aipinyin.lua inside Rime.
//   reply, err = request(socket_path, line, timeout_ms)
//   ok, err = notify(socket_path, line, timeout_ms)
//   ms = now_ms()   -- CLOCK_MONOTONIC, the same clock as Python's time.monotonic()
// request() sends one line to a Unix socket and reads one line back; notify() only sends. The
// whole exchange has a hard deadline, so a slow or missing daemon can never stall typing.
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

// Connects and sends msg before the deadline. Returns the socket, or -1 with *why set.
static int connect_and_send(const char* path, size_t path_len, const char* msg, size_t msg_len,
                            long long deadline, const char** why) {
  struct sockaddr_un addr = {.sun_family = AF_UNIX};
  if (path_len >= sizeof addr.sun_path) {
    *why = "socket path too long";
    return -1;
  }
  memcpy(addr.sun_path, path, path_len + 1);
  int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
  if (fd < 0) {
    *why = "socket";
    return -1;
  }
  // A Unix-socket connect either completes at once or fails (no daemon, full backlog).
  if (connect(fd, (struct sockaddr*)&addr, sizeof addr) < 0) {
    *why = "connect";
    close(fd);
    return -1;
  }
  size_t sent = 0;
  while (sent < msg_len) {
    long long left = deadline - now_ms();
    struct pollfd p = {.fd = fd, .events = POLLOUT};
    int r = left > 0 ? poll(&p, 1, (int)left) : 0;
    if (r < 0 && errno == EINTR) continue;
    if (r <= 0) {
      *why = r == 0 ? "timeout" : "poll";
      close(fd);
      return -1;
    }
    ssize_t n = send(fd, msg + sent, msg_len - sent, MSG_NOSIGNAL);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) continue;
    if (n < 0) {
      *why = "send";
      close(fd);
      return -1;
    }
    sent += (size_t)n;
  }
  return fd;
}

static int l_notify(lua_State* L) {
  size_t path_len, msg_len;
  const char* path = luaL_checklstring(L, 1, &path_len);
  const char* msg = luaL_checklstring(L, 2, &msg_len);
  long long deadline = now_ms() + luaL_optinteger(L, 3, 20);
  const char* why = NULL;
  int fd = connect_and_send(path, path_len, msg, msg_len, deadline, &why);
  if (fd < 0) return fail(L, -1, why);
  close(fd);
  lua_pushboolean(L, 1);
  return 1;
}

static int l_request(lua_State* L) {
  size_t path_len, msg_len;
  const char* path = luaL_checklstring(L, 1, &path_len);
  const char* msg = luaL_checklstring(L, 2, &msg_len);
  long long deadline = now_ms() + luaL_optinteger(L, 3, 80);
  const char* why = NULL;
  int fd = connect_and_send(path, path_len, msg, msg_len, deadline, &why);
  if (fd < 0) return fail(L, -1, why);

  char buf[4096];
  size_t got = 0;
  for (;;) {
    long long left = deadline - now_ms();
    if (left <= 0) return fail(L, fd, "timeout");
    struct pollfd p = {.fd = fd, .events = POLLIN};
    int r = poll(&p, 1, (int)left);
    if (r < 0 && errno == EINTR) continue;
    if (r < 0) return fail(L, fd, "poll");
    if (r == 0) return fail(L, fd, "timeout");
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
  static const luaL_Reg fns[] = {
      {"request", l_request}, {"notify", l_notify}, {"now_ms", l_now_ms}, {NULL, NULL}};
  luaL_newlib(L, fns);
  return 1;
}
