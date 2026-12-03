# Fake Cloud Pinyin (Fcitx5 V0)

Drop-in replacement for the stock Fcitx5 addon named `cloudpinyin`.
It keeps local Pinyin fully functional and never blocks typing. V0
V0b returns a deterministic fake suggestion after a short event-loop delay.
It does not call the network, Doubao, or any real cloud provider.

## Why replace `cloudpinyin`?

Stock Pinyin already owns composition, LibIME decoding, candidate UI,
selection, learning, and sensitive-input checks. It talks to the addon
named `cloudpinyin` through a public ABI. That addon has no public
provider-registration API, and Pinyin has no public API for an external
addon to insert an independent candidate.

A new input method would duplicate Fcitx behavior. V0 therefore replaces
only the `cloudpinyin` module and leaves Pinyin and LibIME unchanged.
This is a reversible prototype strategy, not the permanent architecture.

## Architecture

```text
Fcitx5
  -> stock Pinyin
       -> LibIME local candidates (unchanged, offline)
       -> CloudPinyinCandidateWord placeholder / refresh / select
            -> this addon, unique name `cloudpinyin`
                 -> EventLoop timer (~400ms, no sleep)
                 -> fakeSuggest(pinyin) -> hanzi or empty
                 -> stock CloudPinyinCallback(pinyin, hanzi)
```

Public contract implemented here:

```cpp
void request(const std::string &pinyin, CloudPinyinCallback callback);
const fcitx::KeyList &toggleKey() const;
void resetError();
```

## V0a and V0b

**V0a** is the no-op stage. With `CLOUDPINYIN_FAKE=0`, the addon loads as
`cloudpinyin` and `request()` invokes the callback with an empty result.
Isolated `load_test v0a` asserts both callback delivery and an empty result.
Local Pinyin does not depend on this addon for candidate generation.

**V0b**: `request()` returns immediately, posts a 400ms Fcitx event-loop
timer, then invokes the callback. Known Pinyin strings get a hard-coded fake
phrase; anything else, including `failtest`, returns empty. No HTTP.

| input | fake cloud |
| --- | --- |
| `nihao` | 你好 |
| `wojintian` | 我今天 |
| `wojintianxiangquchihuoguo` | 我今天想去吃火锅 |
| `zhegefanganbukexing` | 这个方案不可行 |
| anything else | (empty) |

Spaces and case are ignored (`wo jintian` == `wojintian`).

## Dependencies

Observed on this machine:

* Ubuntu 26.04.1 LTS
* Fcitx5 `5.1.19`
* `fcitx5-chinese-addons` / `fcitx5-pinyin` / `fcitx5-module-cloudpinyin` `5.1.12`
* LibIME `1.1.14`
* ABI: `libFcitx5Core.so.7`, addon factory `fcitx_addon_factory_instance_cloudpinyin`
* Public header (when the -dev package is present):
  `fcitx-module/cloudpinyin/cloudpinyin_public.h`

Build packages:

```text
build-essential cmake pkg-config
fcitx5-modules-dev fcitx5-module-cloudpinyin-dev
libfcitx5core-dev libfcitx5config-dev libfcitx5utils-dev
```

If those -dev packages are not installed, unpack them to a prefix and
pass `-DFCITX5_DEV_PREFIX=/path/to/usr`. This repository does not vendor
headers.

## Build

```bash
cmake -B build -S .
cmake --build build -j
ctest --test-dir build --output-on-failure
```

Without system -dev packages:

```bash
# example: dpkg-deb -x libfcitx5core-dev_*.deb /tmp/fcitx-dev
cmake -B build -S . -DFCITX5_DEV_PREFIX=/tmp/fcitx-dev/usr
cmake --build build -j
```

Isolated ABI checks (no Fcitx session, no `/usr` writes):

```bash
./build/fake_suggest_test
CLOUDPINYIN_FAKE=0 ./build/load_test "$(pwd)/build/addon" "$(pwd)/build" v0a
CLOUDPINYIN_FAKE=1 ./build/load_test "$(pwd)/build/addon" "$(pwd)/build" v0b
```

## Install (user-local, reversible)

Do not copy over `/usr/lib` or `/usr/share`. Distro checksums on this
machine before/after a staged install were unchanged:

```text
/usr/lib/x86_64-linux-gnu/fcitx5/libcloudpinyin.so
/usr/share/fcitx5/addon/cloudpinyin.conf
```

```bash
cmake --install build --prefix "$HOME/.local"
```

This writes:

```text
~/.local/lib/fcitx5/libcloudpinyin-fake.so
~/.local/share/fcitx5/addon/cloudpinyin.conf
```

`CMAKE_INSTALL_LIBDIR` is `lib` under `$HOME/.local` (not the Debian
multiarch `lib/x86_64-linux-gnu`).

## Selecting the replacement

Same-name files under `~/.local` do **not** automatically override the
distro addon library. Fcitx 5.1.19 behavior:

1. Addon **metadata** (`cloudpinyin.conf`) is loaded from PkgData.
   User `~/.local/share/fcitx5/addon/cloudpinyin.conf` wins over
   `/usr/share/fcitx5/addon/cloudpinyin.conf` because `AddonManager`
   keeps the first unique name.
2. Addon **libraries** are loaded from `FCITX_ADDON_DIRS`, falling back
   to the compile-time addondir (`/usr/lib/x86_64-linux-gnu/fcitx5`).
   There is no default user library directory.

This replacement therefore uses an explicit library name
`libcloudpinyin-fake` plus `FCITX_ADDON_DIRS`. Put the user dir first,
and keep the system dir so other addons still load:

```bash
SYSTEM_ADDON_DIR=/usr/lib/x86_64-linux-gnu/fcitx5
USER_ADDON_DIR="$HOME/.local/lib/fcitx5"
mkdir -p "$HOME/.config/environment.d"
printf 'FCITX_ADDON_DIRS=%s:%s\n' "$USER_ADDON_DIR" "$SYSTEM_ADDON_DIR" \
    > "$HOME/.config/environment.d/fcitx5-cloudpinyin-fake.conf"
```

Then restart Fcitx5 from a new login session (environment.d is not
picked up by `fcitx5 -r` in an already-started user session):

```bash
fcitx5 -rd
```

For a one-shot isolated restart without environment.d:

```bash
FCITX_ADDON_DIRS="$HOME/.local/lib/fcitx5:/usr/lib/x86_64-linux-gnu/fcitx5" \
    fcitx5 -rd
```

If `FCITX_ADDON_DIRS` is unset after the user conf is installed, Fcitx
logs `Could not locate library libcloudpinyin-fake.so for addon
cloudpinyin` and stock Pinyin continues without cloud suggestions.

## Reload, inspect, restore

```bash
# restart
fcitx5 -rd

# diagnose / errors
fcitx5-diagnose | less
journalctl --user -u fcitx5 -b --no-pager | tail -n 100

# replacement is loaded when the log contains:
#   Loaded addon cloudpinyin
#   cloudpinyin-fake v0b request pinyin=...
```

Restore the distro addon (does not touch `/usr`):

```bash
rm -f "$HOME/.local/share/fcitx5/addon/cloudpinyin.conf"
rm -f "$HOME/.local/lib/fcitx5/libcloudpinyin-fake.so"
rm -f "$HOME/.config/environment.d/fcitx5-cloudpinyin-fake.conf"
fcitx5 -rd
```

Verify distro files still match the package:

```bash
dpkg -V fcitx5-module-cloudpinyin
```

## Manual tests

Enable Cloud Pinyin in Pinyin config (`CloudPinyinEnabled=True`). The
installed default is `False`. Stock Pinyin may also prompt on first use.
Toggle is `Control+Alt+Shift+C`.

### V0a (already validated in isolation)

1. Build and load the replacement as `cloudpinyin` (`load_test v0a`).
2. Enable stock Fcitx5 Pinyin.
3. Type `nihao`; local 你好 must appear without waiting.
4. Type `wojintianxiangquchihuoguo`; local 我今天想去吃火锅 can be
   selected when the installed model offers it.
5. The no-op cloud callback must return empty and must not block typing.
6. Restore the distro addon; `dpkg -V` must stay clean.

### V0b

For each of:

```text
nihao
wo jintian
wo jintian xiang qu chi huo Guo
zhe ge fang an bu ke xing
wojintian
wojintianxiangquchihuoguo
zhegefanganbukexing
```

confirm:

* local candidates appear without waiting for the 400ms delay
* the fake result appears asynchronously when Cloud Pinyin is enabled
  and the input maps in the table above
* typing and backspacing stay responsive
* local selection still works
* fake-cloud selection works when stock Cloud Pinyin exposes it
* unmapped / failing input (`failtest`) does not affect local Pinyin

Lifetime: start a fake request, type more, backspace, or cancel before
400ms, let the old timer fire. Expect no crash and no mutation of the
newer candidate list. Stock `CloudPinyinCandidateWord` is a
`TrackableObject`; a callback for a destroyed candidate is a no-op.

Password / sensitive fields: stock Pinyin skips creating the cloud
candidate when `CapabilityFlag::PasswordOrSensitive` is set. This addon
does not add its own check.

## Stock lifetime handling and API limits

V0 does **not** add a provider-global generation counter. That would
serialize unrelated InputContexts, and the public callback does not
identify an InputContext.

Relied-on stock behavior:

* the cloud candidate is a tracked object
* its callback checks `ref.get()` before `fill()`
* a callback for a destroyed candidate does not dereference it
* stock code owns placeholder, refresh, duplicate removal, and UI

Limitation: the public `request(pinyin, callback)` API has no per-context
cancellation or request identity. Overlapping timers all invoke their
callbacks. Isolated `load_test v0b` fired three overlapping callbacks
without a crash. If a future live test shows a reproducible mutation of
the newer list, the fix should be the narrowest ownership patch, not a
global generation counter.

## Size and current limitations

Approximate implementation size:

* core: `addon.cpp` + `fake_suggest.cpp` + headers ≈ 160 LOC
* tests + CMake ≈ 260 LOC
* hard ceiling 500 LOC; do not add directories such as `core/`,
  `services/`, `managers/`, `engine/`, or `factories/`

Current limitations:

* fake table only; no HTTP
* timers are kept until the next `request()` prunes disabled ones, or
  until the addon unloads
* no GUI, settings, cache, or provider interface
* live session selection needs `FCITX_ADDON_DIRS` (documented above)
* this session validated V0a/V0b through isolated `load_test`, not by
  driving the user's running Wayland Fcitx5 instance

## Future roadmap (not V0)

```text
V1  Generic HTTP provider; introduce an interface only if a second
    provider justifies it
V2  Doubao/LLM provider
V3  Context-aware suggestions after stock integration exposes context
V4  Voice provider / Doubao streaming ASR
```

Smallest next step toward a real HTTP provider: keep this `request()`
ABI, replace `fakeSuggest()` with one non-blocking HTTP GET whose
response is posted back on the Fcitx event loop (same callback path).
Do not add a provider interface until a second backend exists.
