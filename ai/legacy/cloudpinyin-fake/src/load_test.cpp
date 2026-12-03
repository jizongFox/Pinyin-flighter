/*
 * Isolated loader for the cloudpinyin replacement.
 * Does not start a user Fcitx5 session or touch /usr/lib.
 *
 * Fcitx EventLoop::exec() is used once per process; chaining tests inside
 * that run avoids a stale timerfd after exit().
 */
#include "cloudpinyin_api.h"

#include <fcitx-utils/event.h>
#include <fcitx-utils/log.h>
#include <fcitx/addonmanager.h>

#include <cstdlib>
#include <iostream>
#include <string>
#include <utility>
#include <vector>

int main(int argc, char *argv[]) {
    if (argc < 3) {
        std::cerr << "usage: load_test <addon-conf-dir> <addon-lib-dir> "
                     "[v0a|v0b]\n";
        return 2;
    }

    const std::string confDir = argv[1];
    const std::string libDir = argv[2];
    const std::string mode = argc >= 4 ? argv[3] : "v0a";

    setenv("FCITX_ADDON_DIRS", libDir.c_str(), 1);
    setenv("SKIP_FCITX_USER_PATH", "1", 1);

    fcitx::EventLoop loop;
    fcitx::AddonManager manager(confDir);
    manager.setEventLoop(&loop);
    manager.registerDefaultLoader(nullptr);
    manager.load();

    auto *addon = manager.addon("cloudpinyin", true);
    if (!addon) {
        std::cerr << "failed to load addon cloudpinyin\n";
        return 1;
    }

    const auto &keys = addon->call<fcitx::ICloudPinyin::toggleKey>();
    if (keys.empty()) {
        std::cerr << "toggleKey() returned an empty list\n";
        return 1;
    }
    addon->call<fcitx::ICloudPinyin::resetError>();

    bool timedOut = false;
    auto timeout = loop.addTimeEvent(
        CLOCK_MONOTONIC, fcitx::now(CLOCK_MONOTONIC) + 3000000, 0,
        [&](fcitx::EventSourceTime *source, uint64_t) {
            timedOut = true;
            loop.exit();
            source->setEnabled(false);
            return true;
        });
    timeout->setOneShot();

    if (mode == "v0a") {
        bool called = false;
        std::string hanzi;
        addon->call<fcitx::ICloudPinyin::request>(
            "nihao", [&](const std::string &, const std::string &value) {
                called = true;
                hanzi = value;
                loop.exit();
            });
        loop.exec();
        if (timedOut || !called) {
            std::cerr << "v0a request() did not invoke the callback\n";
            return 1;
        }
        std::cout << "v0a ok: loaded cloudpinyin, callback ran, toggleKey "
                     "size="
                  << keys.size() << " hanzi=[" << hanzi << "]\n";
        return 0;
    }

    if (mode == "v0b") {
        std::vector<std::pair<std::string, std::string>> results;
        auto onDone = [&](const std::string &pinyinResult,
                          const std::string &hanzi) {
            results.emplace_back(pinyinResult, hanzi);
            if (results.size() >= 3) {
                loop.exit();
            }
        };
        addon->call<fcitx::ICloudPinyin::request>("nihao", onDone);
        addon->call<fcitx::ICloudPinyin::request>("xyz", onDone);
        addon->call<fcitx::ICloudPinyin::request>("wojintian", onDone);
        if (!results.empty()) {
            std::cerr << "v0b request() completed synchronously\n";
            return 1;
        }
        loop.exec();
        if (timedOut) {
            std::cerr << "v0b timed out, got " << results.size()
                      << " callbacks\n";
            return 1;
        }
        bool sawNihao = false;
        bool sawEmpty = false;
        bool sawToday = false;
        for (const auto &[pinyin, hanzi] : results) {
            if (pinyin == "nihao" && hanzi == "你好") {
                sawNihao = true;
            } else if (pinyin == "xyz" && hanzi.empty()) {
                sawEmpty = true;
            } else if (pinyin == "wojintian" && hanzi == "我今天") {
                sawToday = true;
            }
        }
        if (!sawNihao || !sawEmpty || !sawToday) {
            std::cerr << "v0b missing expected results, count=" << results.size()
                      << "\n";
            return 1;
        }
        std::cout << "v0b ok: async fake suggestion, empty failure, overlapping "
                     "callbacks="
                  << results.size() << "\n";
        return 0;
    }

    std::cerr << "unknown mode: " << mode << "\n";
    return 2;
}
