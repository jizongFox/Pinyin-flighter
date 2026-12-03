// Headless librime driver for evaluation.
// usage: rime_topk <user_dir> <schema_id> <k> < inputs.txt
// Each input line is "pinyin" or "context \t pinyin". The context is handed to the session as the
// "aipinyin_context" property (what the aipinyin filter would otherwise collect from commits).
// Prints: pinyin \t cand1 \t cand2 ... (up to k, across pages).
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "rime_api.h"

int main(int argc, char** argv) {
  if (argc < 4) {
    fprintf(stderr, "usage: %s <user_dir> <schema_id> <k>\n", argv[0]);
    return 2;
  }
  int k = atoi(argv[3]);
  // RIME_TOPK_TIMING: append "\t@<ms>" per line (whole input, or with RIME_TOPK_PERKEY the slowest
  // single key, fetching the first candidate page after each key as a front-end does).
  int timing = getenv("RIME_TOPK_TIMING") != NULL;
  int perkey = getenv("RIME_TOPK_PERKEY") != NULL;
  RimeApi* api = rime_get_api();
  RIME_STRUCT(RimeTraits, traits);
  traits.shared_data_dir = "/usr/share/rime-data";
  traits.user_data_dir = argv[1];
  traits.distribution_name = "rime_topk";
  traits.distribution_code_name = "rime_topk";
  traits.distribution_version = "0";
  traits.app_name = "rime.rime_topk";
  traits.min_log_level = 2;
  api->setup(&traits);
  api->initialize(&traits);
  if (api->start_maintenance(True)) api->join_maintenance_thread();

  RimeSessionId s = api->create_session();
  if (!api->select_schema(s, argv[2])) {
    fprintf(stderr, "select_schema failed\n");
    return 1;
  }
  char line[2048];
  while (fgets(line, sizeof line, stdin)) {
    line[strcspn(line, "\r\n")] = 0;
    if (!line[0]) continue;
    char* py = line;
    char* tab = strchr(line, '\t');
    if (tab) {
      *tab = 0;
      py = tab + 1;
    }
    api->set_property(s, "aipinyin_context", tab ? line : "");
    api->clear_composition(s);
    struct timespec t0, t1;
    double worst_key = 0;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    if (perkey) {
      // Like a front-end: after every key, fetch the first page of candidates.
      for (const char* c = py; *c; ++c) {
        struct timespec k0, k1;
        clock_gettime(CLOCK_MONOTONIC, &k0);
        api->process_key(s, (unsigned char)*c, 0);
        RIME_STRUCT(RimeContext, ctx);
        if (api->get_context(s, &ctx)) api->free_context(&ctx);
        clock_gettime(CLOCK_MONOTONIC, &k1);
        double ms = (k1.tv_sec - k0.tv_sec) * 1e3 + (k1.tv_nsec - k0.tv_nsec) / 1e6;
        if (ms > worst_key) worst_key = ms;
      }
    } else {
      api->simulate_key_sequence(s, py);
    }
    fputs(py, stdout);
    RimeCandidateListIterator it = {0};
    if (api->candidate_list_begin(s, &it)) {
      for (int i = 0; i < k && api->candidate_list_next(&it); ++i)
        printf("\t%s", it.candidate.text);
      api->candidate_list_end(&it);
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);
    if (timing)
      printf("\t@%.2f", perkey ? worst_key : (t1.tv_sec - t0.tv_sec) * 1e3 + (t1.tv_nsec - t0.tv_nsec) / 1e6);
    putchar('\n');
    fflush(stdout);
  }
  api->clear_composition(s);
  // RIME_TOPK_NO_DESTROY: finalize with the session still alive (as a front-end may on exit).
  if (!getenv("RIME_TOPK_NO_DESTROY")) api->destroy_session(s);
  api->finalize();
  return 0;
}
