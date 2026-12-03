/*
 * Drop-in replacement for the Fcitx5 cloudpinyin addon.
 * V0b: request() posts a short event-loop timer, then invokes the
 * stock Cloud Pinyin callback with a deterministic fake result.
 */
#include "cloudpinyin_api.h"
#include "fake_suggest.h"

#include <fcitx-utils/event.h>
#include <fcitx-utils/log.h>
#include <fcitx/addonfactory.h>
#include <fcitx/addonmanager.h>

#include <algorithm>
#include <cstdlib>
#include <memory>
#include <utility>
#include <vector>

namespace {
constexpr uint64_t kFakeDelayUs = 400000; // 400ms, never block the main thread
}

class CloudPinyin : public fcitx::AddonInstance {
public:
    explicit CloudPinyin(fcitx::AddonManager *manager)
        : eventLoop_(manager->eventLoop()),
          toggleKey_{fcitx::Key("Control+Alt+Shift+C")} {
        const auto *value = std::getenv("CLOUDPINYIN_FAKE");
        fakeEnabled_ = !value || std::string(value) != "0";
    }

    void request(const std::string &pinyin, CloudPinyinCallback callback) {
        if (!fakeEnabled_) {
            callback(pinyin, "");
            return;
        }
        pruneTimers();
        FCITX_INFO() << "cloudpinyin-fake v0b request pinyin=" << pinyin;
        const std::string hanzi = fakeSuggest(pinyin);
        if (!eventLoop_) {
            callback(pinyin, hanzi);
            return;
        }
        auto timer = eventLoop_->addTimeEvent(
            CLOCK_MONOTONIC, fcitx::now(CLOCK_MONOTONIC) + kFakeDelayUs, 0,
            [callback = std::move(callback), pinyin,
             hanzi](fcitx::EventSourceTime *, uint64_t) {
                callback(pinyin, hanzi);
                return false;
            });
        if (!timer) {
            callback(pinyin, "");
            return;
        }
        pending_.push_back(std::move(timer));
    }

    const fcitx::KeyList &toggleKey() const { return toggleKey_; }

    void resetError() {}

private:
    FCITX_ADDON_EXPORT_FUNCTION(CloudPinyin, request);
    FCITX_ADDON_EXPORT_FUNCTION(CloudPinyin, toggleKey);
    FCITX_ADDON_EXPORT_FUNCTION(CloudPinyin, resetError);

    void pruneTimers() {
        pending_.erase(std::remove_if(pending_.begin(), pending_.end(),
                                      [](const auto &timer) {
                                          return !timer || !timer->isEnabled();
                                      }),
                       pending_.end());
    }

    fcitx::EventLoop *eventLoop_ = nullptr;
    fcitx::KeyList toggleKey_;
    bool fakeEnabled_ = true;
    std::vector<std::unique_ptr<fcitx::EventSourceTime>> pending_;
};

class CloudPinyinFactory : public fcitx::AddonFactory {
public:
    fcitx::AddonInstance *create(fcitx::AddonManager *manager) override {
        return new CloudPinyin(manager);
    }
};

FCITX_ADDON_FACTORY_V2(cloudpinyin, CloudPinyinFactory);
