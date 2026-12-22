# Dependencies (extlibs) Guide

## Overview

External C/C++ libraries are managed through **vcpkg**. The flow:

```
app.py (declare)  →  make dep (install)  →  extlib/ (use)
```

1. Declare dependencies and versions in `app.py`
2. Run `make dep` to install them via vcpkg
3. SBT auto-links `extlib/include` and `extlib/lib` into every module build

## Declaring dependencies

### Library versions

In `app.py`:

```python
extlibs = {
    "fmt": "12.1.0",
    "openssl": "3.1.0",
    "libwebsockets": "4.5.2",
    "gtest": "1.17.0#2",       # port revision via #N
    "opengl": "",              # empty = latest from baseline
}
```

### Assigning extlibs to modules

```python
modules = {
    "io": {
        "extlibs": ['openssl'],
        "libs": ['ssl', 'crypto'],
    },
    "client": {
        "extlibs": ['libwebsockets', 'curl'],
        "linux-libs": ['websockets', 'curl'],
        "windows-libs": ['websockets_static', 'curl'],
    },
}
```

`extlibs` declares **what vcpkg installs**. `libs` declares **what to link** (`-l<name>`). These are separate because:
- vcpkg package names differ from library filenames
- Link names vary across platforms (e.g., `websockets` vs `websockets_static`)
- Some vcpkg packages install headers only (e.g., `nlohmann-json`)

### Platform-specific extlibs

```python
"base": {
    "linux-extlibs": ['libuuid'],
    "android-extlibs": ['libuuid'],
    # libuuid not needed on windows (rpcrt4 provides UUID)
},
```

### vcpkg baseline

```python
vcpkg_baseline = "3a3285c4878c7f5a957202201ba41e6fdeba8db4"
```

Pin all packages to a specific vcpkg commit. Update this to get newer port versions.

## vcpkg features

### Global features

```python
extlibs_features = {
    "imgui": ["glfw-binding", "opengl3-binding", "sdl3-binding"],
}
```

### Platform-specific features

```python
extlibs_features_linux = {
    "libusb": ["udev"],              # udev is linux-only
}
extlibs_features_windows = {
    "imgui": ["win32-binding", "dx11-binding"],
}
extlibs_features_android = {
    "imgui": ["android-binding", "opengl3-binding"],
}
extlibs_features_web = {
    "imgui": ["sdl3-binding", "opengl3-binding"],
}
```

Platform features (`extlibs_features_{platform}`) are applied on native builds only. In cross-compilation, only global `extlibs_features` are used.

### Disabling default features

Declared in `addon/vcpkg/config.py`:

```python
vcpkg_no_default_features = [
    "dbus",    # systemd default doesn't build on musl
    "libusb",  # udev default requires system headers
]
```

Applied only in cross-builds. These libs get `"default-features": false` in the vcpkg manifest.

`vcpkg_no_default_features_native` does the same for native builds, only for listed libs the build uses:

```python
vcpkg_no_default_features_native = [
    "libusb",  # the project names devices itself: no libudev link
]
```

## Skipping libraries per platform

```python
extlibs_skip = ["optional-lib"]
extlibs_skip_windows = ["libwebsockets", "libssh", "libcap"]
extlibs_skip_web = ["openssl", "libwebsockets", "curl", "libssh"]
extlibs_skip_android = ["dbus", "libcap", "libwebsockets", "curl"]
```

`extlibs_skip` applies on every platform; `extlibs_skip_<platform>` adds platform-specific skips.
Skipped libraries are excluded from the vcpkg manifest.

For Linux cross-builds, SBT detects display dependencies from module link libraries. Add
project-specific link names with `display_libs = {"custom-display-lib"}` in `app.py` so the
X11/Wayland foundation packages are installed before dependent ports are configured.

## Test, demo & bench dependencies

```python
test_extlibs = ['gtest']
test_libs = ['gtest']

demo_extlibs = ['cli11']
demo_libs = ['CLI11']

bench_extlibs = ['benchmark']
bench_libs = ['benchmark_main', 'benchmark']
```

Installed only when `test=1`, `demo=1` or `bench=1` is passed to `make dep`; `make dep bench`
sets `test=1 bench=1` and `mode=release` (unless `mode=` is given), the variant `make bench` builds.

## Installing dependencies

```bash
make dep                       # Install for current build config
make dep m=base,app            # Only deps needed by base, app
make dep test=1                # Include test deps (gtest)
make dep demo=1                # Include demo deps (cli11)
make dep test=1 demo=1         # Both
make dep bench                 # Release test + bench deps (gtest, benchmark) for make bench
make dep licenses              # Print SPDX data and write <build_path>/security/licenses.json
make dep sbom                  # Write <build_path>/security/sbom.cdx.json (CycloneDX 1.5)
make dep cve                   # Print published CVEs and write <build_path>/security/cve.json
```

`make dep licenses` reports licenses for installed vcpkg ports and warns about copyleft
licenses. The JSON report contains both port-to-license and license-to-ports mappings.

Path change: the report moved from `<build_path>/vcpkg/licenses.json` to
`<build_path>/security/licenses.json`. Consumers reading the old path must update it.

`security/` lives inside the build variant, next to `coverage/` and `dist/`, e.g.
`build/x86_64-linux-gnu/gcc-16/fast/shared/security/`. `licenses.json`,
`sbom.cdx.json` and `cve.json` are written there.

`make dep sbom` writes a CycloneDX 1.5 SBOM with one component per installed vcpkg port
(name and version from `vcpkg_installed/vcpkg/status` for the build triplet, SPDX license from the
port's `vcpkg.json`, `pkg:generic` purl). Ports without a license in vcpkg are reported `unknown`.
It has no hashes and no CPE, so CVE matchers relying on CPE will miss ports. Dependencies
outside vcpkg (system packages, pkg-configs, hand-listed `.a` in cross builds) are not listed.
`make dist tar` and `make dist apt` embed it when present.

### CVE report

`make dep cve` looks up every installed vcpkg port of the build triplet in the
[OSV](https://osv.dev) database. It needs `git`, `curl` and network access, and sends only port
names, versions, upstream commits and CVE ids.

| `source` | Meaning |
|----------|---------|
| `exact` | The portfile uses `vcpkg_from_github` or `vcpkg_from_gitlab` and the version has an upstream tag: OSV was asked about that commit. |
| `debian` | No such commit: the entries come from the Debian 14 security tracker, compared by version number. Their ids start with `DEBIAN-`. |
| `exact+debian` | The commit was looked up, and Debian lists CVEs that OSV cannot match to a commit of that repository. |
| `none` | Neither source knows the port. |

The `cve` column is `?` (`null` in `cve.json`), never `0`, when no source knows the port or when a
request failed. The command exits non-zero only when a request failed, never because CVEs were
found; the failed component has an `error` field in `cve.json`.

`severity` is the worst published rating among the ids. Records rated only with CVSS 4.0, or not
rated, count as `unknown` and never raise it.

**Limit:** the report repeats what is published. It does not prove that a component is safe: a
count of `0` means that no database links a CVE to that version. For example, no database flags
libwebsockets 4.5.2 for CVE-2026-19773, although its source has the flaw. In the other direction,
a `patches` entry that backports a fix does not remove the CVE from the report.

### Cross-compilation

```bash
make dep machine=aarch64              # aarch64 linux
make dep libc=musl                    # musl libc
make dep platform=windows             # windows via mingw
make dep compiler=em m=base,app       # emscripten
make dep platform=android m=gui       # android NDK
```

Each target has its own vcpkg triplet and installed packages in a separate build directory.

### Useful vcpkg commands

```bash
make dep list                  # List installed packages
make dep tree                  # Dependency tree
make dep search <name>         # Search for a package
make dep update                # Update vcpkg itself
make dep install <name>        # Install a package manually
make dep licenses              # Write an SPDX license report
make dep sbom                  # Write a CycloneDX SBOM
make dep cve                   # Report published CVEs of installed ports
```

## How it works internally

### Manifest generation

`make dep` generates a `vcpkg.json` dynamically based on selected modules:

```json
{
  "builtin-baseline": "3a3285c4878c7f5a957202201ba41e6fdeba8db4",
  "dependencies": [
    "fmt",
    {"name": "imgui", "features": ["glfw-binding", "opengl3-binding"]},
    {"name": "dbus", "default-features": false}
  ],
  "overrides": [
    {"name": "fmt", "version": "12.1.0"}
  ]
}
```

Only dependencies for the selected modules are included. The manifest changes based on platform, modules, and features.

### Triplet resolution

vcpkg triplet format: `<machine>-<platform>[-suffix][-linkage]`

| Build config | Triplet |
|-------------|---------|
| Native x86_64 linux | `x64-linux` |
| Cross aarch64 linux | `arm64-linux` |
| Cross arm32 linux | `arm-linux` |
| Cross riscv64 linux | `riscv64-linux` |
| Musl x86_64 | `x64-linux-musl` |
| Windows (mingw) | `x64-mingw-dynamic` |
| Emscripten | `wasm32-emscripten-threads` |
| Android arm64 | `arm64-android` |

Triplets are discovered automatically — from vcpkg built-in, SBT custom (`sbt/vcpkg/triplets/`), addon custom (`addon/vcpkg/triplets/`), or generated dynamically (musl, zig).

### Installed location

```
build/<path>/
├── vcpkg/
│   ├── vcpkg.json                    # Generated manifest
│   ├── overlay-triplets/             # Generated triplet wrappers
│   ├── buildtrees/<port>/            # Build logs; a failed port keeps its full build dir
│   ├── packages/                     # Per-port staging before install
│   └── vcpkg_installed/<triplet>/
│       ├── include/                  # Headers
│       └── lib/                      # Libraries
└── extlib/  → vcpkg_installed/<triplet>/   # Symlink
```

SCons adds `extlib/include` to `CPPPATH` and `extlib/lib` to `LIBPATH` for every module automatically.

### Binary cache

vcpkg caches compiled packages in `.vcpkg/archives/`. After the first `make dep`, subsequent calls restore from cache (~1 second).

The cache is shared by every build variant and every project using the same `VCPKG_ROOT`: it is what avoids rebuilds. `build/<path>/vcpkg/buildtrees/` and `packages/` are never reused to skip a build and can be deleted any time.

## Linking: native vs cross

### Native builds

On native linux, two mechanisms complement vcpkg:

1. **pkg-config** — `"pkg-configs": ["lua-5.3"]` runs `pkg-config --cflags --libs`
2. **parse-configs** — `"parse-configs": ["pcap-config --cflags --libs"]` runs the command

These auto-resolve include paths, lib paths, and transitive deps.

### Cross builds

Both mechanisms are **disabled** in cross-compilation (they return host paths = wrong). Instead:

- vcpkg provides all headers/libs in `extlib/`
- Transitive deps must be listed explicitly in the module config

### The transitive dependency problem

vcpkg often produces **static archives** (`.a`) for cross targets. When linking against `.a`, all transitive deps must be explicit.

Example: `libzip.a` depends on `libz.a`, `libbz2.a`, etc.
- **Native**: `pkg-config --libs libzip` resolves transitive deps automatically
- **Cross**: must list them manually

```python
"archive": {
    "extlibs": ['libzip'],
    "libs": ['zip'],
    # Native: pkg-config resolves these automatically, but needed because libzip.a is static
    "linux-native-libs": ['z', 'bz2', 'lzma', 'ssl', 'crypto'],
    # Cross: different set because vcpkg may provide dynamic libs
    "linux-cross-libs": ['z', 'bz2', 'ssl', 'crypto'],
},
```

### variant keys for link differences

```python
"device": {
    "extlibs": ['libusb'],
    # native: udev is a system dep, parse-configs gives us libusb flags
    "native-libs": ['udev'],
    "parse-configs": ["pkg-config libusb-1.0 --cflags --libs"],
    # cross: vcpkg libusb built without udev, parse-configs skipped
    "cross-libs": ['usb-1.0'],
},
```

## Package manager integration

For native distribution without vcpkg, map extlib names to system packages:

```python
# addon/distribution.py
apt_packages = {
    "fmt": "libfmt-dev",
    "openssl": "libssl-dev",
    "curl": "libcurl4-openssl-dev",
}

pacman_packages = {
    "fmt": "fmt",
    "openssl": "openssl",
    "curl": "curl",
}

yum_packages = {
    "fmt": "fmt-devel",
    "openssl": "openssl-devel",
    "curl": "libcurl-devel",
}
```

List system package deps:

```bash
make pkgdep apt               # Debian/Ubuntu packages
make pkgdep pacman             # Arch packages
make pkgdep yum                # RHEL/Fedora packages
```

`make dep with-system-packages=apt` skips extlibs listed in `app.apt_packages` while
installing vcpkg dependencies. Supported values are `apt`, `pacman`, `apk`, and `yum`;
define the corresponding `<manager>_packages` mapping in `app.py`.

## Quick reference

| Task | Command / Config |
|------|-----------------|
| Add an extlib | `extlibs["mylib"] = "1.0.0"` in `app.py` |
| Assign to module | `"extlibs": ['mylib']` in module config |
| Link the lib | `"libs": ['mylib']` in module config |
| Platform-specific lib | `"linux-libs": ['mylib']` |
| Add feature | `extlibs_features["mylib"] = ["feature1"]` |
| Skip globally or per platform | `extlibs_skip = ["mylib"]` / `extlibs_skip_windows = ["mylib"]` |
| Install | `make dep` |
| Install for cross | `make dep machine=aarch64` |
