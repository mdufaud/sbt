# Cross-Compilation Guide

## Supported targets

| Target | Command | Compiler | Triplet |
|--------|---------|----------|---------|
| Native x86_64 | `make` | gcc | `x64-linux` |
| Clang | `make compiler=clang` | clang | `x64-linux` |
| Musl x86_64 | `make libc=musl` | x86_64-linux-musl-gcc | `x64-linux-musl` |
| aarch64 | `make machine=aarch64` | aarch64-linux-gnu-gcc | `arm64-linux` |
| arm32 | `make machine=arm32` | arm-none-linux-gnueabihf-gcc (fallback arm-linux-gnueabihf-gcc) | `arm-linux` |
| riscv64 | `make machine=riscv64` | riscv64-linux-gnu-gcc | `riscv64-linux` |
| Windows | `make platform=windows` | x86_64-w64-mingw32-gcc | `x64-mingw-dynamic` |
| Emscripten | `make compiler=em` | emcc/em++ | `wasm32-emscripten-threads` |
| Android | `make platform=android` | NDK clang | `arm64-android` |
| Fil-C | `make compiler=filc` | clang (Fil-C fork) | `x64-linux-musl` |

### Built-in Linux machines

These are the machine names accepted by `machine=` and the built-in cross toolchains. See
[modules.md](modules.md) for using machine names as module selectors.

| `machine=` | GCC prefix | Zig target | vcpkg architecture |
|------------|------------|------------|--------------------|
| `x86_64` | `x86_64-linux-gnu-` | `x86_64-linux-musl` | `x64` |
| `x86` | `i686-linux-gnu-` | `i686-linux-musl` | `x86` |
| `i386` | `i686-linux-gnu-` | `i386-linux-musl` | `x86` |
| `arm32` | `arm-linux-gnueabihf-` | `arm-linux-musleabihf` | `arm` |
| `arm64` | `aarch64-linux-gnu-` | `aarch64-linux-musl` | `arm64` |
| `riscv64` | `riscv64-linux-gnu-` | `riscv64-linux-musl` | `riscv64` |
| `riscv32` | `riscv32-linux-gnu-` | `riscv32-linux-musl` | `riscv32` |
| `loongarch64` | `loongarch64-linux-gnu-` | `loongarch64-linux-musl` | `loongarch64` |
| `mips64el` | `mips64el-linux-gnuabi64-` | `mips64el-linux-musl` | `mips64` |
| `s390x` | `s390x-linux-gnu-` | `s390x-linux-musl` | `s390x` |
| `ppc64le` | `powerpc64le-linux-gnu-` | `powerpc64le-linux-musl` | `ppc64le` |

## When is it cross-compilation?

```python
is_cross_building() = (host_machine != build_machine)
                   or (host_libc != libc)
                   or (host_platform != build_platform)
```

- `machine=aarch64` on x86_64 → different machine
- `libc=musl` on glibc host → different libc
- `platform=windows` on linux → different platform
- `compiler=em` → forces `platform=web`
- `platform=android` → different platform

## Platform/compiler-specific module configuration

### Variant keys

The full variant-key table and merge order are in [modules.md](modules.md#platformcompiler-variant-keys).
Cross builds can use `cross-*` and `<platform>-cross-*` keys; native builds can use
`native-*` and `<platform>-native-*` keys.

### Platform-specific sources in scons.py

```python
Import('env')
builder = env.builder()

srcs = ["src/Common.cpp"]

if builder.build_platform == "android":
    srcs.append("src/Android.cpp")
elif builder.build_platform == "web":
    srcs.append("src/Web.cpp")
elif builder.build_platform == "windows":
    srcs.append("src/Windows.cpp")
else:
    srcs.append("src/Linux.cpp")

lib = env.build_lib(srcs)
Return('lib')
```

## Compiler details

### GCC (native + cross)

Prefix resolved from `architectures.py`:

| Machine | Libc | Prefix |
|---------|------|--------|
| x86_64 | gnu | *(none — native)* |
| arm64 | gnu | `aarch64-linux-gnu-` |
| arm32 | gnu | `arm-none-linux-gnueabihf-`, else `arm-linux-gnueabihf-` |
| riscv64 | gnu | `riscv64-linux-gnu-` |
| x86_64 | musl | `x86_64-linux-musl-` |
| arm64 | musl | `aarch64-linux-musl-` |

`get_gcc_prefix` picks the first installed prefix from `gnu_alts` (see `architectures.py`).
arm32 prefers ARM's `arm-none-linux-gnueabihf-` because the distro `arm-linux-gnueabihf`
package is shared-only (no `libstdc++.a`/`libatomic.a`) and so cannot build `static=1`;
ARM's toolchain ships the static archives. It falls back to `arm-linux-gnueabihf-` (dynamic
only) when arm-none is absent.

Install cross-compilers:
```bash
# Debian/Ubuntu
sudo apt install gcc-aarch64-linux-gnu g++-aarch64-linux-gnu
sudo apt install gcc-arm-linux-gnueabihf g++-arm-linux-gnueabihf
sudo apt install gcc-riscv64-linux-gnu g++-riscv64-linux-gnu
# Musl
sudo apt install musl-tools  # x86_64 only

# arm32 static needs ARM's toolchain (ships static libstdc++/libatomic):
#   Arch (AUR):    arm-none-linux-gnueabihf-toolchain-bin
#   others:        https://developer.arm.com/downloads/-/arm-gnu-toolchain-downloads
#                  (aarch64/x86_64 host -> arm-none-linux-gnueabihf), add its bin/ to PATH
```

### Clang

Uses `--target=<gnu-triplet>` instead of a prefix:

```bash
clang --target=aarch64-linux-gnu -c main.cpp
```

Same cross-compilation sysroot as GCC (needs the cross-gcc packages installed for headers/libs).

### MinGW (Linux → Windows)

Fixed prefix: `x86_64-w64-mingw32-`. Defaults to **dynamic** (myapp `.dll` + import libs); `static=1` for a fully static build. Tested via wine.

```bash
sudo apt install mingw-w64
```

Gotchas:
- Library names differ: `zlib` instead of `z`; static build wants `websockets_static`, dynamic build `websockets` (split via `windows-static-libs` / `windows-shared-libs`)
- Link order matters more (all transitive deps must be explicit; defining `.a` after the referencing one — ssl/crypto last)
- Static-only vcpkg port owning a process-global → bundle into the DLL with `build_lib(srcs, static_libs=[...])` (PE has no symbol interposition)
- After build, PE imports are followed recursively (`objdump -p`) to copy transitive DLLs + the mingw runtime (`libstdc++-6`/`libgcc`/`libwinpthread`) to `bin/`; the test runner adds their dirs to `WINEPATH`

### Emscripten (WebAssembly)

Compilers: `emcc` / `em++`. Config read from `~/.emscripten`.

```bash
# Install emsdk
git clone https://github.com/emscripten-core/emsdk.git
cd emsdk && ./emsdk install latest && ./emsdk activate latest
source emsdk_env.sh
```

Constraints:
- Always static linking
- Pthreads: `-pthread` at compile, `-sUSE_PTHREADS=1` at link
- Limited module support (no networking/system libs)
- Binary output is `.html` + `.js` + `.wasm` (+ `.worker.js` with threads)

### NDK (Android)

Compiler: NDK clang with versioned target triplet (e.g., `aarch64-linux-android24-clang++`).

```bash
# Set NDK path
export ANDROID_NDK_PATH=/opt/android-sdk/ndk/28.0.13004108
```

| `machine=` | ABI | NDK prefix |
|------------|-----|------------|
| arm64 | arm64-v8a | `aarch64-linux-android24-` |
| arm32 | armeabi-v7a | `armv7a-linux-androideabi24-` |
| x86_64 | x86_64 | `x86_64-linux-android24-` |

Constraints:
- Always static linking (`.so` only for final APK)
- No RPATH (Android doesn't use it)
- No SONAME versioning
- Uses `-static-libstdc++`

### Zig

SBT uses Zig's single `zig cc`/`zig c++` driver for native or cross builds. It forces
`libc=musl`; `machine=` selects the target from the built-in architecture table above.
The vcpkg triplet chains a shared Zig toolchain and uses wrapper scripts so CMake and
Meson/autotools ports receive the same target and position-independent-code flags. Zig
must be available on `PATH`.

```bash
make compiler=zig                         # host machine, musl
make compiler=zig machine=aarch64
make compiler=zig machine=riscv64 static=1
```

### Fil-C

[Fil-C](https://fil-c.org/) is a clang fork that makes C/C++ memory-safe at runtime: every
out-of-bounds access or use-after-free aborts with a `filc panic` pointing at the exact
file:line:column — a correctness lens that composes with neither ASan nor Valgrind but catches
what they miss. Forces musl libc, like Zig. Linux/x86_64 only.

```bash
mkdir -p ~/apt/filc && cd ~/apt/filc
curl -fLO https://github.com/pizlonator/fil-c/releases/download/v0.681/filc-0.681-linux-x86_64.tar.xz
tar xf filc-0.681-linux-x86_64.tar.xz
cd filc-0.681-linux-x86_64 && ./setup.sh   # needs patchelf

export FILC_PATH=~/apt/filc/filc-0.681-linux-x86_64
make m=base test=1 compiler=filc
make itest m=base compiler=filc
```

Newer releases: [github.com/pizlonator/fil-c/releases](https://github.com/pizlonator/fil-c/releases).

Toolchain facts:
- Binaries are `build/bin/clang{,++}` — plain clang fork. Sysroot (the "pizfix": musl libc,
  libc++, `libpizlo.so` GC runtime) is found by walking `build/bin/../../pizfix/`, so no
  `--sysroot`/`--target` flag is wanted.
- No `llvm-ar`/`llvm-ranlib` shipped — host binutils `ar`/`ranlib`/`ld` handle its ELF objects.
  Static `.a` and shared `.so` linking both verified.
- Version detection: `clang --version` contains `Fil-C <ver>`; `-dumpversion` gives the underlying
  clang version, not the Fil-C one.
- vcpkg builds deps with it fine via a chainload toolchain — no port patches needed. SIMD
  intrinsics and runtime dispatch (e.g. simdjson's AVX-512 kernel) work.
- Resolves `libc=musl` internally via `architectures.MUSL_ONLY_COMPILERS`, so artifacts land under
  `build/x86_64-linux-musl/filc-<ver>/...`; an explicit `libc=gnu` is overridden (`verify_args`
  warns).
- Sanitizers are rejected — Fil-C's runtime owns the heap and stack layout, so nothing can
  instrument underneath it.

Portability trap: **`pthread_t` is a pointer** (`__pthread *`) under Fil-C, an integer on
glibc/musl/mingw. Any code doing arithmetic or integer casts on it breaks; memcpy into a
`uint64_t` is the portable fix.

## Musl libc

```bash
make libc=musl                    # x86_64
make libc=musl machine=aarch64    # aarch64
```

Gotchas:
- Shared builds link `libstdc++.so.6` and `libgcc_s.so.1` dynamically: a static copy in each `.so` aborts on exceptions that cross them. Development builds find the toolchain's copies through RPATH (the host ones are glibc-linked)
- Packages embed neither: the target installs them (Alpine: `apk add libstdc++`), from a gcc at least as recent as the toolchain's
- Several libs are excluded from linking (built into musl): `pthread`, `m`, `dl`, `rt`, `crypt`, `util`, `xnet`, `resolv`
- vcpkg `dbus` default features disabled (systemd doesn't build on musl)
- Triplets generated dynamically from `architectures.py` — no static `.cmake` needed

## Host header protection

### The problem

In cross-compilation, host tools like `pkg-config` return host paths (`-I/usr/include`). If added to the cross-compiler command, host headers (x86_64 glibc) get included by the cross compiler (aarch64), causing type conflicts and compilation failures.

### Solution 1: parse-configs disabled in cross

`pkg-configs` and `parse-configs` are **silently skipped** when `builder.is_cross_building()` returns `True`. vcpkg provides all headers/libs in `extlib/` instead.

### Solution 2: cmake cross toolchain for vcpkg

The overlay triplet generates a cmake toolchain that isolates the cross-compiler:

```cmake
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
```

This prevents cmake (building vcpkg ports) from finding host headers.

## vcpkg in cross-compilation

### Per-port cmake options

Per-port CMake options use base, platform, and cross-platform keys. The full configuration
example and merge rules are in [addon.md](addon.md#vcpkgconfigpy).

### Cross-linux 2-phase install (X11/Wayland)

**Problem**: Ports like `glfw3`/`sdl3` use cmake's `FindX11`/`FindWayland` which search the sysroot — not vcpkg deps. In cross-linux, no X11/Wayland in the sysroot.

**Solution**: Two-phase vcpkg install:

1. **Phase 1**: Install only X11/Wayland foundation packages (`vcpkg_cross_linux_extlibs`)
2. **Phase 2**: Install full manifest — `FindX11` now finds headers from phase 1

Phase 1 runs only for a Linux cross-build whose module link libraries indicate a display
dependency. Add project-specific library names through `display_libs` in `app.py`; see
[dependencies.md](dependencies.md#skipping-libraries-per-platform).

### Overlay triplet

Generated in `build/<path>/vcpkg/overlay-triplets/`. It wraps the original triplet and adds:
- Extra compiler flags (`vcpkg_cflags`, `vcpkg_cxxflags`)
- Cross cmake toolchain
- Cross meson file (for ports using meson, e.g., dbus)
- The emscripten version (`emcc --version`, web only): vcpkg identifies the compiler by the clang emcc bundles, whose version can stay the same across emscripten releases that change libc++, so a stale cached package would be linked otherwise
- Per-port cmake options

vcpkg hashes the triplet and toolchain text into its binary-cache key, so the generated files must not
contain the checkout or build path: otherwise every git worktree rebuilds all cross dependencies. Paths
are written as `${CMAKE_CURRENT_LIST_DIR}` and the sbt/addon toolchains are copied to
`overlay-triplets/toolchains/`; sbt/addon base triplets are pasted into the overlay instead of included.

### Gotcha: VCPKG_CXX_FLAGS vs VCPKG_CMAKE_CONFIGURE_OPTIONS

`VCPKG_CXX_FLAGS` is injected by vcpkg's own toolchains (`scripts/toolchains/linux.cmake`). But:
- **No emscripten toolchain exists** in vcpkg → `VCPKG_CXX_FLAGS` is ignored
- Emscripten triplets must use `VCPKG_CMAKE_CONFIGURE_OPTIONS` instead

SBT's custom emscripten triplet handles this.

## Transitive static linking

In cross-compilation, vcpkg libs are often static (`.a`). When linking a shared library (`.so`) against a `.a`, **all transitive deps must be explicit**. See the canonical [libzip example in dependencies.md](dependencies.md#the-transitive-dependency-problem).

```python
"client": {
    "extlibs": ['libwebsockets', 'curl', 'zlib', 'libuv'],
    # Linux: all transitive deps for static linking
    "linux-libs": ["websockets", "curl", "z", "uv", "cap", "ssl", "crypto"],
},
```

**Tip**: Use `readelf -d lib.so | grep NEEDED` to check what a shared lib actually needs. Use `nm --undefined-only lib.a` to find missing symbols.

## Adding support for a new architecture

### gcc-based

1. Add entry to `site_scons/sbt/core/architectures.py`:

```python
architectures = {
    "myarch": {
        "gcc": {"gnu": "myarch-linux-gnu-", "musl": "myarch-linux-musl-"},
        "vcpkg": "myarch",
        "meson": {"cpu_family": "myarch", "cpu": "myarch", "endian": "little"},
    },
}
```

2. If vcpkg doesn't have a built-in triplet, create one in `sbt/vcpkg/triplets/myarch-linux-dynamic.cmake` or `addon/vcpkg/triplets/`.

3. Musl and Zig triplets are generated automatically from `architectures.py`.

### Machine aliases

```python
machine_aliases = {
    "aarch64": "arm64",
    "amd64": "x86_64",
    "armv7l": "arm32",
}
```

These allow `make machine=aarch64` to resolve to the `arm64` architecture entry.

## Running tests on cross targets

`make itest` / `make test` run the unit tests of cross-built binaries through an emulator,
selected automatically — no new flag. Every successful build also generates
`build/last/runner.sh` (+ sibling `runner.env`), which runs **any** built binary — bin, demo or
test — under that same emulator ([builder.py:generate_runner()](../core/builder.py)):

```bash
build/last/runner.sh build/last/bin/toto.exe   # windows build -> wine
cd build/last && ./runner.sh bin/toto.exe      # the binary path is exec'd as passed
build/last/runner.sh "$PWD/build/last/test/bin/myapp_base"  # what execute_tests.sh runs on cross
```

The runner is computed in [builder.py:get_test_runner()](../core/builder.py) and threaded through
`sbt.mk` into the generated `build/.../test/execute_tests.sh`.

| Target | Runner | Notes |
|--------|--------|-------|
| native / same-ISA narrower (x86 on x86_64, arm32 on arm64) | *(none)* | runs directly |
| `platform=windows` | `wine` | binaries have the `.exe` suffix |
| foreign-arch linux (`machine=arm64/riscv64/...`) | `qemu-<arch>` | `qemu-aarch64`, `qemu-riscv64`, ... |
| `compiler=em` | `node` (tests only) | `.js` tests; `.html` entries open in a browser (`make serve_bin`) |

```bash
# qemu-user — static-musl is the simplest cross config (self-contained, no sysroot)
make dep  m=base machine=arm64 libc=musl static=1
make itest m=base machine=arm64 libc=musl static=1     # runs under qemu-aarch64
make itest base ls machine=arm64 libc=musl static=1    # list tests (also via runner)

# wine
make dep  m=base platform=windows
make itest m=base platform=windows                     # runs under wine
```

Rules when a runner is active:
- **`DEBUGGER` (gdb/valgrind/strace) and all sanitizers (asan/ubsan/tsan/...) are forced off**
  with a warning — none work under qemu-user/wine.
- **`perftest` records no CPU profile** (`perf` would profile the emulator itself): it warns and
  keeps only the per-test timings.
- **wine** always gets `WINEPREFIX=build/.../.wine` so the wine filesystem lives in the build
  tree and dies with `make clean` instead of polluting `~/.wine`.
- **static** builds need no lib-search env. **dynamic** builds inject lib search paths: wine →
  `WINEPATH=build/lib;extlib/lib;extlib/bin`; qemu-glibc → `QEMU_LD_PREFIX=/usr/<gnu-triplet>` +
  `QEMU_SET_ENV=LD_LIBRARY_PATH=...`. Runner env is written as `export` lines into
  `<build>/runner.env` (sourced by `runner.sh`, not splatted) so `;`/spaces are safe.

Host-compat is keyed on a native-runnable target set (`builder.host_can_run`), NOT on
`is_cross_building()` — a same-ISA musl-on-glibc build is "cross" but still runs natively.
AUTO selects only the *runner*; it never forces libc or link mode.

Install emulators: `make dep` advertises them
([architectures.py:runner_packages](../core/architectures.py)) — `qemu-user-static` (qemu) and
`wine`. Android/emscripten have no runner path (out of scope).

### qemu-user: binfmt_misc required for tests that spawn child processes

`qemu-<arch> ./test_bin` runs a foreign ELF directly — no setup. But a test that **spawns a
child process** (`posix_spawn` → the child `execve`s another guest ELF, e.g. a process test's
`myapp_base_test_helper` helper binary) needs `binfmt_misc` registered for that arch. Otherwise the host kernel can't
launch a guest-arch child from inside the qemu process and the `execve` returns
`errno 8 (ENOEXEC)`; the spawn child exits 127 and the test fails. This is an **environment**
requirement, not a code issue — the test binary itself runs fine.

Debian's `qemu-user-static` registers binfmt on install. **Arch's does not** — you register it
once, persistently, via `systemd-binfmt` (`/etc/binfmt.d/`):

```bash
# /etc/binfmt.d/qemu-aarch64.conf  (one line; magic/mask are \x-escaped ASCII — do NOT write raw
# bytes, the kernel truncates at the first NUL and the entry then matches every ELF -> ELOOP)
sudo tee /etc/binfmt.d/qemu-aarch64.conf >/dev/null <<'EOF'
:qemu-aarch64:M::\x7f\x45\x4c\x46\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00:\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/usr/bin/qemu-aarch64-static:F
EOF
sudo systemctl restart systemd-binfmt.service
cat /proc/sys/fs/binfmt_misc/qemu-aarch64        # -> "enabled", "flags: F"
```

The `F` (fix-binary) flag is **mandatory** here: it opens the interpreter at registration and
keeps the fd, so the child `execve`d inside the qemu process still resolves it. For arm32 swap the
interpreter to `qemu-arm-static`, class byte `\x02\x01` → `\x01\x01`, and e_machine `\x02\x00\xb7`
→ `\x02\x00\x28`. The AUR `qemu-user-static-binfmt` package drops these confs for all arches.

To verify without touching the host (no root, ephemeral), register inside a user+mount namespace:
`unshare -r -m`, mount `binfmt_misc`, write the same line to `/proc/sys/fs/binfmt_misc/register`,
then run the test — the registration dies with the namespace.

### Adapting tests for cross targets

Tests can use two compile-time guard mechanisms: `#if !defined(__MYAPP_WINDOWS__)` (POSIX-only symbols) and
`#if !defined(MYAPP_STATIC)` (dynamic-loading-only tests — `MYAPP_STATIC` is defined on any
`static=1` build, making `DynLib`/`PluginLoader` no-ops; they work on the default dynamic mingw
build). Tests must run and pass under the cross runner, not skip on it.

## Quick reference

```bash
# Get dependencies for cross target
make dep machine=aarch64
make dep libc=musl
make dep platform=windows

# Build
make machine=aarch64
make libc=musl
make platform=windows
make compiler=em m=base,app
make platform=android m=gui static=1 demo=1

# Test — native runs directly, cross targets run under wine/qemu automatically
make itest m=base                                      # native
make itest m=base machine=arm64 libc=musl static=1     # qemu-aarch64
make itest m=base platform=windows                     # wine

# Serve WASM demo
make serve_demo
```
