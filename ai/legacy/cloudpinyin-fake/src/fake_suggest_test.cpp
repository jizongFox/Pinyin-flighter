#include "fake_suggest.h"

#include <cstdlib>
#include <iostream>
#include <string>

static int failures = 0;

static void expectEq(const char *name, const std::string &got,
                     const std::string &want) {
    if (got != want) {
        std::cerr << "FAIL " << name << ": got [" << got << "] want [" << want
                  << "]\n";
        ++failures;
    }
}

int main() {
    expectEq("nihao", fakeSuggest("nihao"), "你好");
    expectEq("ni hao spaces", fakeSuggest("ni hao"), "你好");
    expectEq("wojintian", fakeSuggest("wojintian"), "我今天");
    expectEq("wo jintian", fakeSuggest("wo jintian"), "我今天");
    expectEq("long phrase", fakeSuggest("wojintianxiangquchihuoguo"),
             "我今天想去吃火锅");
    expectEq("spaced long", fakeSuggest("wo jintian xiang qu chi huo Guo"),
             "我今天想去吃火锅");
    expectEq("zhegefanganbukexing", fakeSuggest("zhegefanganbukexing"),
             "这个方案不可行");
    expectEq("unknown", fakeSuggest("xyz"), "");
    expectEq("empty", fakeSuggest(""), "");
    expectEq("simulated failure", fakeSuggest("failtest"), "");

    if (failures) {
        std::cerr << failures << " failure(s)\n";
        return 1;
    }
    std::cout << "fake_suggest ok\n";
    return 0;
}
