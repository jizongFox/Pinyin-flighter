// Headless librime driver for key-by-key tests (e.g. 联想: what each key does while predictions show).
// usage: rime_keys <user_dir> <schema_id> < script.txt
// Each line is "context \t keys"; the context goes into the "aipinyin_context" property. Keys are
// separated by spaces: {space} {Return} {Escape} {BackSpace} {comma} {period} {Shift_L} are single
// keys; {Click1}...{Click9} select on the current page through librime's frontend API.
// {Session1} and {Session2} switch between two independent Rime sessions for this line.
// Anything else is typed character by character. After each group it prints
//   group \t handled=<1/0 per key: 0 = Rime let it through to the application> \t commit=<text>
//   \t cands=<first 6, '|'-separated> \t ms=<time for the group, including fetching the candidates>
// and an empty line after each script line. RIME_KEYS_COMMENTS: each candidate followed by its comment.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "rime_api.h"

#define RELEASE_MASK (1 << 30)  // kReleaseMask in librime's key_table.h

static int keycode(const char* name) {
  static const struct { const char* name; int code; } keys[] = {
      {"space", 0x20},       {"Return", 0xff0d}, {"Escape", 0xff1b},  {"BackSpace", 0xff08},
      {"comma", 0x2c},       {"period", 0x2e},   {"Shift_L", 0xffe1}, {"Tab", 0xff09},
  };
  for (size_t i = 0; i < sizeof keys / sizeof keys[0]; ++i)
    if (!strcmp(name, keys[i].name)) return keys[i].code;
  return -1;
}

int main(int argc, char** argv) {
  if (argc < 3) {
    fprintf(stderr, "usage: %s <user_dir> <schema_id>\n", argv[0]);
    return 2;
  }
  RimeApi* api = rime_get_api();
  RIME_STRUCT(RimeTraits, traits);
  traits.shared_data_dir = "/usr/share/rime-data";
  traits.user_data_dir = argv[1];
  traits.distribution_name = "rime_keys";
  traits.distribution_code_name = "rime_keys";
  traits.distribution_version = "0";
  traits.app_name = "rime.rime_keys";
  traits.min_log_level = 2;
  api->setup(&traits);
  api->initialize(&traits);
  if (api->start_maintenance(True)) api->join_maintenance_thread();
  RimeSessionId sessions[2] = {api->create_session(), 0};
  if (!api->select_schema(sessions[0], argv[2])) {
    fprintf(stderr, "select_schema failed\n");
    return 1;
  }
  int comments = getenv("RIME_KEYS_COMMENTS") != NULL;
  const char* delay = getenv("RIME_KEYS_GROUP_DELAY_MS");
  long delay_ms = delay ? strtol(delay, NULL, 10) : 0;
  char line[4096];
  while (fgets(line, sizeof line, stdin)) {
    line[strcspn(line, "\r\n")] = 0;
    char* keys = strchr(line, '\t');
    if (!keys) continue;
    *keys++ = 0;
    RimeSessionId s = sessions[0];
    for (int i = 0; i < 2; ++i) {
      if (sessions[i]) {
        api->clear_composition(sessions[i]);
        api->set_property(sessions[i], "aipinyin_context", line);
      }
    }
    for (char* group = strtok(keys, " "); group; group = strtok(NULL, " ")) {
      if (group != keys && delay_ms > 0 && delay_ms <= 1000) {
        struct timespec pause = {delay_ms / 1000, delay_ms % 1000 * 1000000};
        nanosleep(&pause, NULL);
      }
      char handled[256] = "";
      size_t n = strlen(group);
      struct timespec t0, t1;
      clock_gettime(CLOCK_MONOTONIC, &t0);
      if (!strcmp(group, "{Session1}") || !strcmp(group, "{Session2}")) {
        int i = group[8] - '1';
        if (!sessions[i]) {
          sessions[i] = api->create_session();
          if (!api->select_schema(sessions[i], argv[2])) {
            fprintf(stderr, "select_schema failed for session %d\n", i + 1);
            return 1;
          }
          api->set_property(sessions[i], "aipinyin_context", line);
        }
        s = sessions[i];
      } else if (n == 8 && !strncmp(group, "{Click", 6) && group[6] >= '1' && group[6] <= '9' && group[7] == '}') {
        strcat(handled, api->select_candidate_on_current_page(s, group[6] - '1') ? "1" : "0");
      } else if (group[0] == '{' && group[n - 1] == '}') {
        group[n - 1] = 0;
        int code = keycode(group + 1);
        group[n - 1] = '}';
        if (code < 0) {
          fprintf(stderr, "unknown key %s\n", group);
          return 1;
        }
        strcat(handled, api->process_key(s, code, 0) ? "1" : "0");
        api->process_key(s, code, RELEASE_MASK);
      } else {
        for (const char* c = group; *c && strlen(handled) < sizeof handled - 1; ++c) {
          strcat(handled, api->process_key(s, (unsigned char)*c, 0) ? "1" : "0");
          api->process_key(s, (unsigned char)*c, RELEASE_MASK);
        }
      }
      RIME_STRUCT(RimeCommit, commit);
      const char* committed = "";
      if (api->get_commit(s, &commit)) committed = commit.text;
      printf("%s\thandled=%s\tcommit=%s\tcands=", group, handled, committed);
      if (commit.text) api->free_commit(&commit);
      RIME_STRUCT(RimeContext, ctx);
      if (api->get_context(s, &ctx)) {
        for (int i = 0; i < ctx.menu.num_candidates && i < 6; ++i) {
          printf("%s%s", i ? "|" : "", ctx.menu.candidates[i].text);
          const char* comment = ctx.menu.candidates[i].comment;
          if (comments && comment && *comment) printf(" %s", comment);
        }
        api->free_context(&ctx);
      }
      clock_gettime(CLOCK_MONOTONIC, &t1);
      printf("\tms=%.1f\n", (t1.tv_sec - t0.tv_sec) * 1e3 + (t1.tv_nsec - t0.tv_nsec) / 1e6);
      fflush(stdout);
    }
    putchar('\n');
  }
  for (int i = 0; i < 2; ++i)
    if (sessions[i]) api->destroy_session(sessions[i]);
  api->finalize();
  return 0;
}
