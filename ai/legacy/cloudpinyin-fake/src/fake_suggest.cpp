#include "fake_suggest.h"

#include <cctype>
#include <string>
#include <string_view>
#include <unordered_map>

namespace {

std::string normalize(std::string_view pinyin) {
    std::string out;
    out.reserve(pinyin.size());
    for (unsigned char c : pinyin) {
        if (c == ' ' || c == '\'') {
            continue;
        }
        out.push_back(static_cast<char>(std::tolower(c)));
    }
    return out;
}

} // namespace

std::string fakeSuggest(std::string_view pinyin) {
    static const std::unordered_map<std::string, std::string> kTable = {
        {"nihao", "你好"},
        {"wojintian", "我今天"},
        {"wojintianxiangquchihuoguo", "我今天想去吃火锅"},
        {"zhegefanganbukexing", "这个方案不可行"},
    };
    const auto it = kTable.find(normalize(pinyin));
    if (it == kTable.end()) {
        return {};
    }
    return it->second;
}
