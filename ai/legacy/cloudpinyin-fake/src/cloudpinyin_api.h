/*
 * Stock Cloud Pinyin ABI expected by fcitx5-pinyin.
 * This is the public contract, not a new provider interface.
 */
#ifndef CLOUDPINYIN_API_H_
#define CLOUDPINYIN_API_H_

#include <fcitx-utils/key.h>
#include <fcitx/addoninstance.h>
#include <functional>
#include <string>

using CloudPinyinCallback =
    std::function<void(const std::string &pinyin, const std::string &hanzi)>;

FCITX_ADDON_DECLARE_FUNCTION(CloudPinyin, request,
                             void(const std::string &pinyin,
                                  CloudPinyinCallback));
FCITX_ADDON_DECLARE_FUNCTION(CloudPinyin, toggleKey, const fcitx::KeyList &());
FCITX_ADDON_DECLARE_FUNCTION(CloudPinyin, resetError, void());

#endif
