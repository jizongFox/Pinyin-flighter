# Task: Minimal Fcitx5 Pinyin Cloud-Suggestion Prototype

## Goal

Build the smallest V0 prototype for adding deterministic fake cloud
suggestions to stock Fcitx5 Pinyin.

The long-term project may add real cloud providers and voice input. Do not
implement those features now. V0 must keep local Pinyin fully functional
offline and must never block typing.

## Evaluated Integration Point

Stock Fcitx5 Pinyin already owns:

* composition and LibIME decoding;
* local candidate generation;
* candidate UI, selection, and commit behavior;
* learning and sensitive-input checks;
* input-method protocol integration.

It calls the addon named `cloudpinyin` through a public API. The installed
Cloud Pinyin addon has no public provider-registration API. Its existing
Google, Google CN, and Baidu backends are private. Stock Pinyin also exposes
no public API for an external addon to read composition state or insert an
independent candidate.

Therefore, a new input-method addon or separately named provider would be
larger and would duplicate Fcitx behavior. For V0, build a **drop-in
replacement** for `cloudpinyin` and leave stock Pinyin and LibIME unchanged:

```text
Fcitx5
  -> stock Pinyin
       -> LibIME local candidates
       -> existing Cloud Pinyin candidate path
            -> replacement cloudpinyin addon
                 -> fake suggestion
```

This replacement is a prototype integration strategy, not a commitment to the
permanent architecture. Keep installation reversible and do not design the
future architecture in V0.

## Required Simplifications

1. Do not introduce `SuggestionProvider` or `SuggestionRequest` in V0.
2. Do not introduce a provider registry, factory, manager, service, daemon,
   database, cache, GUI, or framework abstraction.
3. If a local function boundary helps keep the code clear, use only something
   equivalent to:

   ```cpp
   using Callback = std::function<void(std::string)>;
   void suggest(std::string_view pinyin, Callback callback);
   ```

4. Introduce a provider interface only when a second real provider exists.
5. Do not add a context field. The current stock Cloud Pinyin API provides only
   the Pinyin string and callback.
6. Prefer deleting code over adding architecture.
7. Reuse stock Fcitx behavior for candidate lifetime, refresh, selection,
   sensitive contexts, and protocol handling.

## Compatibility Boundary

The replacement must implement the public Cloud Pinyin contract expected by
stock Pinyin:

```cpp
using CloudPinyinCallback =
    std::function<void(const std::string &pinyin,
                       const std::string &hanzi)>;

void request(const std::string &pinyin, CloudPinyinCallback callback);
const fcitx::KeyList &toggleKey() const;
void resetError();
```

The implementation must match the installed Fcitx5 Chinese Addons ABI. Do not
include private Pinyin headers or copy the stock Pinyin implementation.

## V0a: Loadable No-Op

Implement and validate the smallest replacement first:

* it compiles as an Fcitx5 addon;
* Fcitx5 discovers and loads it as `cloudpinyin`;
* `request()` invokes the callback with an empty result;
* `toggleKey()` and `resetError()` satisfy the public contract;
* stock local Pinyin remains usable without network access;
* no custom candidate UI or input-method code is added.

Do not add timers, fake suggestions, generation counters, or network code until
V0a works.

## V0b: Async Fake Suggestion

After V0a works, add one deterministic fake result:

* use an Fcitx event-loop timer for a short artificial delay;
* never sleep or perform blocking work on the Fcitx main thread;
* invoke the existing Cloud Pinyin callback when the result is ready;
* let stock Cloud Pinyin provide the placeholder, candidate refresh, selection,
  and UI behavior;
* return an empty result for unsupported input or simulated failure;
* make no HTTP request.

Example:

```text
input:       nihao
local:       你好
fake cloud:  你好呀
```

The fake result may be hard-coded or deterministic and does not need to be
linguistically correct.

## Stale Callbacks

Do not add a provider-global generation counter by default. It would serialize
requests across unrelated InputContexts, while the current public callback
does not identify an InputContext.

First rely on stock Cloud Pinyin's existing candidate lifetime guard:

* the candidate is a tracked object;
* its callback checks whether the candidate is still alive;
* a callback for a destroyed candidate does not dereference it;
* stock code owns candidate refresh and UI updates.

V0b must verify this behavior:

1. Start a fake request.
2. Type more characters, backspace, or cancel the composition before its timer
   fires.
3. Let the old timer callback run.
4. Confirm there is no crash and no mutation of the newer candidate list.

Only add more stale-response logic if this test exposes a reproducible bug.
If it does, identify the exact ownership/lifetime problem and add the narrowest
fix. Do not add a global generation counter as a generic solution.

Document that the public API has no perfect per-InputContext cancellation or
request identity if that limitation affects the result.

## Scope Exclusions

Do not implement:

* voice input, microphone capture, PipeWire, or Doubao ASR;
* real Doubao calls, HTTP, LLM prompting, accounts, sync, or telemetry;
* a database, sophisticated cache, or candidate reranking model;
* custom GUI, candidate window, settings application, or protocol handling;
* neural Pinyin decoding or a custom Pinyin dictionary;
* a Python daemon or HTTP service process;
* a separate input-method addon;
* stock Pinyin/LibIME modifications;
* a provider interface or registry.

## Repository Shape

Keep the repository small:

```text
doubao/
├── CMakeLists.txt
├── src/
│   ├── addon.cpp
│   └── fake_suggest.cpp  # only if genuinely useful
└── README.md
```

Do not create architecture directories such as `core`, `services`,
`managers`, `engine`, `network`, `utils`, `common`, `interfaces`, or
`factories`.

## Environment

The target machine currently has:

* Ubuntu 26.04.1 LTS;
* Fcitx5 `5.1.19`;
* `fcitx5-chinese-addons` `5.1.12`;
* LibIME `1.1.14`;
* `fcitx5-module-cloudpinyin` `5.1.12`;
* `fcitx5-pinyin` `5.1.12`.

Verify actual headers, CMake files, addon search paths, and ABI versions before
building. Likely development packages are:

```text
build-essential
cmake
pkg-config
fcitx5-modules-dev
fcitx5-module-cloudpinyin-dev
libfcitx5core-dev
libfcitx5config-dev
libfcitx5utils-dev
```

## Workflow

1. Inspect the installed development packages and Cloud Pinyin public headers.
2. Build and test V0a as a no-op replacement.
3. Add the timer-backed fake suggestion for V0b.
4. Test local responsiveness and stock candidate lifetime handling.
5. Test empty/failing fake results and restore the distro addon.

## Installation

Replacing the distro `cloudpinyin` addon is only a prototype technique:

* never overwrite distro-owned files during normal development;
* prefer a user-local or isolated install prefix;
* verify whether user-local same-name addon selection works on this Fcitx5;
* make addon selection explicit;
* provide exact restore instructions;
* if user-local selection is unreliable, use a clearly isolated test procedure
  and document the limitation rather than modifying `/usr/lib` silently.

Do not assume that installing a same-name library in `~/.local` overrides the
distro addon. Verify discovery and selection.

## Build and Reload

Prefer this workflow:

```bash
cmake -B build -S .
cmake --build build -j
cmake --install build --prefix "$HOME/.local"
```

The README must document the actual working commands for:

* dependency installation;
* build and install;
* selecting the replacement;
* reloading/restarting Fcitx5;
* inspecting addon loading and errors;
* restoring the distro Cloud Pinyin addon.

Do not add Docker, Python virtual environments, Conan, vcpkg, or another build
system.

## Manual Tests

### V0a

1. Build and load the replacement as `cloudpinyin`.
2. Enable stock Fcitx5 Pinyin.
3. Type `nihao`; confirm local Pinyin remains usable.
4. Type `wojintianxiangquchihuoguo`; confirm the local result
   `我今天想去吃火锅` can be selected when offered by the installed model.
5. Confirm the cloud callback returns empty and local typing still works.
6. Restore the distro addon and confirm package files were not damaged.

### V0b

Test:

```text
nihao
wo jintian
wo jintian xiang qu chi huo guo
zhe ge fang an bu ke xing
wojintian
wojintianxiangquchihuoguo
zhegefanganbukexing
```

Confirm for each relevant input:

* local candidates appear without waiting for the fake delay;
* the fake result appears asynchronously;
* typing and backspacing remain responsive;
* local selection still works;
* fake-cloud selection works when exposed by stock Cloud Pinyin;
* empty/failing fake results do not affect local Pinyin.

For lifetime handling, start a fake request, change or cancel the composition,
let the old callback run, and confirm no crash or mutation of the newer list.
If available, test a password or sensitive field and confirm stock suppression
remains in effect.

## README and Deliverables

The README must explain:

* what the prototype does;
* why it replaces `cloudpinyin` instead of adding an input method;
* the architecture in roughly ten lines;
* V0a and V0b behavior;
* dependencies and exact build/install/reload/restore/test commands;
* stock lifetime handling and its limitations;
* approximate LOC and current limitations;
* the future roadmap.

Deliver:

1. Reversible drop-in `cloudpinyin` source code.
2. Minimal CMake files.
3. README and exact manual procedures.
4. Separate V0a and V0b validation results.
5. Approximate implementation LOC and dependencies.
6. Observed Fcitx5/Cloud Pinyin ABI, lifetime, and installation limitations.
7. The smallest next step toward a real HTTP provider.

The future roadmap is not part of V0:

```text
V1  Generic HTTP provider; introduce an interface only if a second provider
    justifies it
V2  Doubao/LLM provider
V3  Context-aware suggestions after stock integration exposes context
V4  Voice provider / Doubao streaming ASR
```

Target 100–300 LOC for core code and approximately 500 LOC as a hard ceiling.
If the implementation grows beyond that, remove architecture before adding
features.
