# Modules Guide

## What is a module?

A module is a self-contained build unit (library, binary, tests, demos) with this layout:

```
mymodule/
├── scons.py                    # Build script (required)
├── include/project/mymodule/   # Public headers
├── src/                        # Source files
├── test/                       # Unit tests
│   └── main.cpp
└── demo/                       # Demo programs (optional)
    └── etc/                    # Demo resources (optional)
```

## Minimal scons.py

```python
Import('env')

lib = env.build_lib(Glob('src/*.cpp'))
test = env.build_test(Glob('test/*.cpp'), libs=[env.module_format_name()])

Return('lib')
```

`Return('lib')` is required — it returns the library node to the build system.

## Declaring a module

Modules are declared in `app.py`. A minimal module with no dependencies:

```python
modules = {
    "mymodule": {},
}
```

A module depending on others:

```python
modules = {
    "mymodule": {
        "depends": ['base', 'io'],
        "libs": ['pthread'],
    },
}
```

SBT auto-fills missing keys (`depends`, `libs`, `link`, `flags`) as empty lists.

## Module configuration keys

### Core keys

| Key | Type | Description |
|-----|------|-------------|
| `depends` | `list[str]` | Internal module dependencies (built before this module) |
| `libs` | `list[str]` | System/external libraries to link (`-l<name>`) |
| `flags` | `list[str]` | Compiler flags, C and C++ (`CPPFLAGS`) |
| `c-flags` | `list[str]` | C-only compiler flags (`CFLAGS`) |
| `cxx-flags` | `list[str]` | C++-only compiler flags (`CXXFLAGS`) |
| `defines` | `list[str]` | Preprocessor defines (`-D<name>`) |
| `link` | `list[str]` | Linker flags (`LINKFLAGS`) |
| `bin-link` | `list[str]` | Linker flags for binaries/tests/demos only (`BIN_LINKFLAGS`) |
| `extlibs` | `list[str]` | External library names (vcpkg), see [dependencies.md](dependencies.md) |
| `pch` | `bool` | `False` skips the precompiled header of a header module listed in `depends`; selector forms (`android-pch`) override it, last match wins. See [pch.md](pch.md) |
| `test-depends` | `list[str]` | Modules linked into this module's tests only, see [Program-only depends](#program-only-depends) |
| `demo-depends` | `list[str]` | Same, for demos |
| `bench-depends` | `list[str]` | Same, for benches |
| `fuzz-depends` | `list[str]` | Same, for fuzzers |

### Program-only depends

`<kind>-depends` links modules into the `build_test` / `build_demo` / `build_bench` /
`build_fuzz` programs of a module, never into its library. A program-only depend may itself
depend on the module (cycle), e.g. testing `base` through a higher-level module:

```python
modules = {
    "base": {"test-depends": ["io"], "demo-depends": ["io"]},
    "io": {"depends": ["base"]},
}
```

They count only for the modules whose programs are built (the `m=`/`fmod=` modules, every module
without `m=`) and only with the matching flag (`test=1`, `demo=1`, `bench=1`, `fuzz=1`): `make m=base`
does not build `io`. `make dep` needs the same flag to install their extlibs.

**Demos ship** (`make install`, `make dist`): `demo-depends` modules join the build like `depends`,
with `demo=1` only.

**Tests, benches and fuzzers never ship**: a `test-depends` / `bench-depends` / `fuzz-depends` module
outside the build is a **dev module**. `make m=base test=1` builds `io` as a dev module:

- its lib, bins and `etc/include/share` resources go to `<build>/dev/`, never to `<build>/lib`,
  `bin`, `include`: the build tree stays installable and distributable as is;
- the build does not see it: `env.modules_to_build()` and `conditional-depends` of build modules
  skip it, so an adaptive module generates the same code with or without `test=1` (add it with
  `fmod=io` to bind it for real);
- its own tests and demos are not built;
- when a later build builds it for real, everything it left in `<build>/dev/` (libs, bins, resources, tracked in `<build>/dev/modules.json`) is removed.

Programs linking a dev module search `<build>/dev/lib` first (link and rpath; WINEPATH and qemu
`LD_LIBRARY_PATH` under a runner), then the usual dirs. They get the headers, exported
defines/flags/link and libs of their program-only depends, `io` before `base` (static order), added
once every module's `scons.py` ran; `project:module` entries work as in `depends`. Exported test
headers (`env.export_test`) of a program-only depend reach the tests only when that depend is built
first, never in a cycle. A dev module's `scons.py` writing to `builder.build_path` by hand is not
redirected.

### Discovery keys

| Key | Type | Description |
|-----|------|-------------|
| `pkg-configs` | `list[str]` | pkg-config packages to query (native builds only) |
| `parse-configs` | `list[str]` | Shell commands for config tools (native builds only) |

Both are **skipped in cross-compilation** to avoid host header pollution. In cross builds, headers/libs come from vcpkg's `extlib/` directory instead.

```python
"device": {
    "parse-configs": ["pkg-config libusb-1.0 --cflags --libs"],
    # ^ only runs on native builds
    "cross-libs": ['usb-1.0'],
    # ^ used when cross-compiling (vcpkg provides the lib)
},
```

### Platform restriction

| Key | Type | Description |
|-----|------|-------------|
| `allow-platforms` | `list[str]` | Whitelist of platforms (`linux`, `windows`, `web`, `android`). Omit = all platforms. |
| `exclude-platforms` | `list[str]` | Drop the module when any build selector matches (for example `web`, `static`, `mode-release`, `gcc`, or `arm64`). |

```python
"bluetooth": {
    "allow-platforms": ["linux"],  # bluetooth only on linux
},
```

### Link mode restriction

| Key | Type | Description |
|-----|------|-------------|
| `allow-link-shared` | `bool` | Module dropped from static builds (`static=1`). |
| `allow-link-static` | `bool` | Module dropped from dynamic builds. |
| `<platform>-allow-link-shared` | `bool` | Platform-specific override of `allow-link-shared`. |
| `<platform>-allow-link-static` | `bool` | Platform-specific override of `allow-link-static`. |

```python
"gui": {
    # GUI pulls system-only dynamic libs (libGL/libGLEW) with no static
    # archive + dlopen GL loader: cannot link fully static
    "allow-link-shared": True,
},
```

### Module-level env defaults

| Key | Type | Description |
|-----|------|-------------|
| `env` | `dict[str, any]` | Default values for CLI/env variables |

```python
"ui": {
    "env": {
        "x11": 0,      # default off, enable with x11=1
        "wayland": 0,   # default off, enable with wayland=1
    },
},
```

These values are set in `os.environ` at load time. The module's `scons.py` reads them with `env.is_opt("x11")`.

### Inheritance keys

| Key | Type | Description |
|-----|------|-------------|
| `export-libs` | `list[str]` | Export module libraries to dependent modules |
| `export-defines` | `list[str]` | Export preprocessor defines to dependent modules |
| `export-flags` | `list[str]` | Export compiler flags to dependent modules |
| `export-all-libs` | `bool` | Export all active direct `libs` and variant `*-libs` of the module |
| `export-all-defines` | `bool` | Export all active direct `defines` and variant `*-defines` of the module |
| `export-all-flags` | `bool` | Export all active direct `flags` and variant `*-flags` of the module |
| `export-all-link` | `bool` | Export all active direct `link` and variant `*-link` of the module |
| `export-<variant>-libs` | `list[str]` | Export variant-specific libraries such as `export-windows-libs` |
| `export-<variant>-defines` | `list[str]` | Export variant-specific defines |
| `export-<variant>-flags` | `list[str]` | Export variant-specific compiler flags such as `export-web-flags` |
| `inherit-depends-defines` | `bool` | Inherit CPPDEFINES from dependencies |
| `inherit-depends-links` | `bool` | Inherit LINKFLAGS from dependencies |
| `inherit-depends-libs` | `bool` | Inherit system libraries from dependencies |
| `inherit-depends-flags` | `bool` | Inherit CPPFLAGS from dependencies |
| `inherit-depends-generated-libs` | `bool` | Inherit generated library names from dependencies (default: `True`) |

## Project build configuration

`modules_path` selects the project-relative directory containing module sources; it defaults to the project root. The loader checks that the configured directory exists.

`architectures` (or `extra_machines`) can add machine entries to the built-in architecture table. The same entries can be registered by calling `architectures.register_machines({...})` from project configuration.

```python
modules_path = "src"

architectures = {
    "custom64": {
        "gcc": {"gnu": "custom64-linux-gnu-"},
        "vcpkg": "custom64",
        "meson": {"cpu_family": "custom64", "cpu": "custom64", "endian": "little"},
    },
}
```

`pch_strict` (default `True`) makes a module whose compile flags diverge from its precompiled header fail configure. `False` builds that module without the header and warns instead. See [pch.md](pch.md).

After a non-dry build, SBT calls optional `on_build_success(build_modules, builder)` or `on_build_fail(build_modules, builder)` hooks from `app.py`.

### Android keys

| Key | Type | Description |
|-----|------|-------------|
| `android-permissions` | `list[str]` | Android manifest permissions |
| `android-java-dirs` | `list[str]` | Module-relative Java source roots copied into `app/src/main/java` of every APK linking the module (local modules only) |

## Platform/compiler variant keys

Any core key can be prefixed with a variant selector:

```
{variant}-{key}
```

Where `{variant}` is one or a combination of:

| Variant | Values | Example |
|---------|--------|---------|
| Platform | `linux`, `windows`, `web`, `android` | `linux-libs` |
| Compiler | `gcc`, `clang`, `mingw`, `em`, `ndk`, `zig` | `em-flags` |
| Lib type | `static`, `shared` | `static-defines` |
| Mode | `mode-debug`, `mode-fast`, `mode-size`, `mode-release` | `mode-debug-flags` |
| Libc | `gnu`, `musl` | `musl-flags` |
| Cross | `native`, `cross` | `native-libs`, `cross-libs` |

**Combinations** — two variants can be combined:

```python
"linux-static-libs": ['z'],          # linux + static
"linux-native-libs": ['udev'],       # linux + native build
"linux-cross-libs": ['usb-1.0'],     # linux + cross build
"mode-debug-flags": ['-Og'],         # debug mode (bare "debug-flags" WARNS)
"mode-fast-static-flags": ['-O2'],   # fast mode + static
```

Modes are project-defined (`app.modes`) and always `mode-` prefixed. SBT generates each base selector plus its `{selector}-{libtype}` pairing and the `{platform}-cross`/`{platform}-native` pairs; it iterates over all of them at build time.

### Example: full module

```python
"client": {
    "depends": ['io'],
    "extlibs": ['libwebsockets', 'curl', 'zlib', 'libuv'],
    "linux-extlibs": ["libcap"],
    "linux-libs": ["websockets", "curl", "z", "uv", "cap", "ssl", "crypto"],
    # static build: full ordered closure, ssl/crypto last (GNU ld order)
    "windows-static-libs": [
        'websockets_static', 'curl', 'uv', 'zlib',
        'winmm', 'iphlpapi', 'userenv', 'advapi32', 'user32', 'dbghelp',
        'ole32', 'uuid', 'ssl', 'crypto', 'crypt32', 'bcrypt',
    ],
    # dynamic build (default): import libs only
    "windows-shared-libs": ['websockets', 'curl'],
},
```

## Environment methods available in scons.py

### Build methods

| Method | Description |
|--------|-------------|
| `env.build_lib(sources, name=, static=, static_libs=[])` | Build shared/static library. Returns lib node. `static_libs=[...]` whole-archives static-only vcpkg `.a` (owning a process-global) into the module DLL on the windows dynamic build — PE has no symbol interposition. |
| `env.build_bin(sources, name=, libs=[], static_libs=)` | Build executable binary. `static_libs=True\|[...]` wraps libs in `-Bstatic/-Bdynamic`. |
| `env.build_test(sources, libs=[])` | Build test binary (only if `test=1`) |
| `env.build_bench(sources, libs=[])` | Build Google Benchmark binary into `<build_path>/bench/bin/` (only if `bench=1`), same options as `build_test`, test conf plus `bench_*` app conf |
| `env.build_fuzz(sources, libs=[])` | Build a libFuzzer binary into `<build_path>/fuzz/bin/` (only if `fuzz=1`), same options as `build_test`, `fuzz_*` app conf instead of `test_*`. See [Fuzzing](#fuzzing-libfuzzer) |
| `env.build_demo(source, name=, libs=[], android_dir=None)` | Build demo (only if `demo=1`) |
| `env.build_demos(sources)` | Build multiple demos (one per source file) |
| `env.build_cpp_modules(sources, module_name=, imports=[])` | Build C++20 module interfaces and register them for later imports |
| `env.export_test(includes=[], resources=[])` | Register include paths for dependent test builds and stage their headers into `EXPORT_PATH/<module>/test-include/` for sbt consumers (one header name per module); when `test=1`, copy resources into `EXPORT_PATH/<module>/`. |

When a target imports named modules, pass them explicitly with `cpp_modules=[...]`:

```python
cpp_modules = env.build_cpp_modules('test/modules/TestGreeting.cppm')

env.build_test(
    Glob('test/*.cpp') + cpp_modules,
    libs=[env.module_format_name()],
    cpp_modules=['mymodule.test.greeting'],
)
```

This does three things:

1. enables the active compiler backend for module consumption; on a lib, bin,
   test or demo only the sources holding an `import` line or a `module` declaration
   (implementation unit) get it, the others keep the precompiled header,
2. wires SCons dependencies so imported interfaces are compiled first,
3. links the interface object together with the importer target.

### Compiler support for `build_cpp_modules`

Current SBT support matrix:

| Compiler | Support | Notes |
|----------|---------|-------|
| GCC 15+ native Linux | supported | uses `gcm.cache/` + GCC mapper file |
| Clang 21+ native Linux | supported | uses one-phase `.pcm` emission via `-fmodule-output=` and consumption through `-fprebuilt-module-path=` |
| Cross builds / mingw / emscripten / Android NDK | unsupported | backend intentionally disabled for now |

The public SBT API is the same for GCC and Clang. The backend is selected automatically from the active compiler.

### Module info

| Method | Returns |
|--------|---------|
| `env.module_name()` | Module name: `"app"` |
| `env.module_format_name()` | Formatted lib name: `"project_app"` |
| `env.module_conf()` | Module config dict from app.py |
| `env.module_dir()` | Absolute path to module directory |
| `env.modules_to_build()` | List of all modules being built |
| `env.builder()` | Access to builder object (platform, paths, etc.) |
| `env.app()` | Access to app.py module |

### Configuration queries

| Method | Returns |
|--------|---------|
| `env.is_opt(name)` | `True` if CLI arg / env var is `"1"` or `"true"` |
| `env.get_opt(name, default="")` | Get CLI arg / env var value |

### Dynamic library discovery

| Method | Description |
|--------|-------------|
| `env.pkg_config(name)` | Run pkg-config for a package (native only) |
| `env.parse_config(cmd)` | Parse config tool output (native only) |

### File operations

| Method | Description |
|--------|-------------|
| `env.copy_into_build(src, dst)` | Copy files into build directory |
| `env.git_clone(url, branch, dest)` | Clone a git repo |
| `env.build_config_header(template, header, replacements)` | Generate a header from a module template, see below |
| `env.build_replace(patterns, replacements)` | Replace strings in build files |
| `env.file_replace(path, replacements)` | Replace strings in a file |
| `env.find_in_file(path, string)` | Search for string in file |
| `env.file_basename(path)` | Extract filename without extension |
| `env.filter_files(files, filter_list)` | Filter out files by name |
| `env.create_module_env(**kwargs)` | Create a sub-environment from current module config |

#### Generated headers

`build_config_header` fills a template of the module with values known at build time (version, enabled features):

```cpp
// modules/base/config.hpp.in
#define BASE_VERSION "@VERSION@"
```

```python
# modules/base/scons.py, before build_lib
env.build_config_header("config.hpp.in", "base/config.hpp", {"@VERSION@": env.app().version})
```

The module and the modules depending on it include `<base/config.hpp>`. The header is also copied to `build/include`, so installed packages and sbt dependents get the same values, unlike a `defines` entry. A changed value rebuilds only the sources including the header. Keep the template out of `include/`, which is copied as is; `$` in a value is a SCons variable, write `$$`.

### Builder object

```python
builder = env.builder()

builder.build_platform     # "linux", "windows", "web", "android"
builder.build_machine      # "x86_64", "arm64", "arm32", ...
builder.build_compiler     # "gcc", "clang", "mingw", "em", "ndk", "zig"
builder.build_mode         # "debug", "fast", "size", "release"
builder.build_static_libs  # True/False
builder.libc               # "gnu", "musl"
builder.build_tests        # True/False
builder.build_demo         # True/False
builder.build_path         # Full build path
builder.build_lib_path     # lib/ directory
builder.build_bin_path     # bin/ directory

builder.is_cross_building()   # True if host != target
builder.get_gnu_triplet()     # e.g. "aarch64-linux-gnu"
```

## scons.py patterns

### Platform-conditional sources

```python
Import('env')

builder = env.builder()

srcs = ["src/Common.cpp"]

if builder.build_platform == "android":
    srcs.append("src/AndroidBackend.cpp")
elif builder.build_platform == "windows":
    srcs.append("src/WindowsBackend.cpp")
elif builder.build_platform != "web":
    srcs.append("src/LinuxBackend.cpp")

lib = env.build_lib(srcs)
Return('lib')
```

### Optional features via env vars

```python
Import('env')

if env.is_opt("x11"):
    env.Append(LIBS=["X11"])
    env.Append(CPPDEFINES=["COMPILE_WITH_X11"])

lib = env.build_lib(Glob('src/*.cpp'))
Return('lib')
```

### Multiple demos from a directory

```python
Import('env')

lib = env.build_lib(Glob('src/*.cpp'))

for src in Glob('demo/*.cpp'):
    name = env.file_basename(src)
    env.build_demo(src, name=name, libs=[env.module_format_name()])

test = env.build_test(Glob('test/*.cpp'), libs=[env.module_format_name()])
Return('lib')
```

### Conditional compilation by modules present

```python
Import('env')

modules = env.modules_to_build()

srcs = [Dir("src").File("Base.cpp")]
tests = [Dir("test").File("main.cpp")]

for module in modules:
    if module == "mymodule":
        continue
    srcs += Glob(f"src/{module}/*.cpp")
    tests += Glob(f"test/{module}/*.cpp")

lib = env.build_lib(srcs)
test = env.build_test(tests, libs=[env.module_format_name()])
Return('lib')
```

Such a module is **adaptive**: it binds/compiles a sibling module only when that sibling is
in the build. Its own `depends` must therefore stay minimal — anything listed in `depends` is
*forced* into every build, which defeats the adaptation. Declare the optional siblings in
`conditional-depends` instead: they are linked only if they are already in the build for some
other reason.

### `m=` vs `fmod=`

`m=` (alias `modules=`) selects **what to build**, and for `make test` it *also* selects
**whose tests are run**. `fmod=` only **adds modules to the build** — their test suites are
not run.

This is what lets you compile a module purely so an adaptive module can bind it:

```bash
make test m=script              # build script (lean), run script's tests
make test m=script fmod=client  # ALSO build client so script binds it - but do NOT run client's tests
make test m=script fmod=all     # build everything, still only run script's tests
```

Without `fmod`, `make test m=script,client` would run client's entire test suite too.

## Conditional modules

Modules that are only built when explicitly requested.

> `conditional_modules` must be defined in `app.py` even if you have none — set
> `conditional_modules = {}`. The `modules=`/`m=` build filter reads it unconditionally.

```python
# app.py
conditional_modules = {
    "script": {
        "conditional-env": "script",        # activated by script=1
        "depends": ['base', 'io'],
        "conditional-depends": ['app'],     # depends on app only if app is being built
        "extlibs": ['lua', 'luabridge3'],
        "libs": ["lua"],
    },
}
```

| Key | Description |
|-----|-------------|
| `conditional-env` | Env var name that activates this module when set to `1` |
| `conditional-depends` | Dependencies that apply only if those modules are in the build |

### Activation

```bash
# Via env var
make script=1

# Via explicit module selection (also works)
make m=script
```

When built via `m=script`, the module's full dependency tree (`base`, `io`) is resolved automatically.

Dependencies are resolved recursively: if `client` depends on `io` which depends on `base`,
`make m=client` builds `base`, `io`, `client` in dependency order. Modules are sorted by
dependency depth and built in order.

## Build output

```
build/<machine>-<platform>-<libc>/<compiler>-<version>/<mode>/<static|dynamic>/
├── lib/           # Libraries (.so/.a/.dll)
├── bin/           # Binaries
├── demo/          # Demo executables
├── include/       # Copied and generated public headers
├── generated/     # Headers of build_config_header, one include dir per module
├── test/bin/      # Test binaries
├── export/        # Test resources grouped by provider module
├── obj/           # Intermediate object files
│   └── mymodule/
├── etc/           # Copied config files
├── share/         # Copied share files
└── extlib/        # Symlink → vcpkg installed packages
```

`build/last` symlinks to the most recent build.

Resources in `etc/`, `include/` and `share/` are copied incrementally: after deleting a source file, run `make clean` to drop its stale copy from `build/`.

## CLI reference

```bash
make                           # Build all modules
make m=base,app                # Build specific modules
make test=1                    # Build + compile tests
make demo=1                    # Build demos
make mode=debug                # Debug build
make mode=release              # Release build
make static=1                  # Static libraries
make v=1                       # Verbose output
make compiler=clang            # Use clang
make def=MY_DEFINE=1           # Add preprocessor define
```

Every build ends with `module build times`: per module, the span from its first compile
to its last compile or link (`up to date` when nothing ran, `not finished` when the build
failed before the module's library or binaries were built). With `-j`, module spans
overlap; the total `build succeeded (took ...)` also counts configuration time.

#### Make targets

| Target | Purpose |
|--------|---------|
| `info`, `conf [m=modules]` | Print active build settings or selected module configuration. |
| `dump`, `jdump` | Print the `app.py` configuration as text or JSON. |
| `path`, `targets` | Print the build path or list Make targets. |
| `venv`, `setup` | Create `.venv/` or install SCons (>= 4.11) into it. |
| `build_debug`, `build_dry` | Run SCons with diagnostics or as a dry run. |
| `mod <module> [m=modules]` | Build the requested module and any additional modules from `m=` with their dependencies. |
| `serve_bin`, `serve_demo` | Serve WebAssembly binaries or demos on `PORT` (default `8000`). |
| `clean`, `clean_dep`, `clean_dist`, `clean_cache` | Remove the current build, dependencies, distribution, or cache. |
| `cclean` | Remove current configuration outputs and the SCons cache. |
| `clean_build` | Remove the entire `build/` tree, including all configurations and build-local dependency state. |
| `fclean` | Remove build outputs, distributions, dependency installs, caches, and `.sconsign.dblite`. |
| `dep licenses` | Print installed vcpkg port licenses and write the JSON report. |
| `dep sbom` | Write the CycloneDX SBOM of installed vcpkg ports to `security/sbom.cdx.json`. |
| `dep cve` | Print the published CVEs of installed vcpkg ports and write `security/cve.json`. Fails only when a request failed. |

The `scripts/cli_helper.py` command-line helper also supports `keys`, `dump`, `compiler`,
`platform`, `machine`, `mode`, `termux`, `path`, `modules_path`, `static`, `triplet`,
`runner`, and `runner_env`. Its `conf`, `dump-config [--json]`, and `makevars` commands are
used by Make to resolve configuration and paths.

#### Build options reference

Options are passed as `make <option>=<value>` (environment variables work too). Cross-compilation options (`machine=`, `platform=`, `libc=`, `compiler=`) are detailed in [cross-compilation.md](cross-compilation.md), `test=`/`demo=` targets in the [Testing](#testing) section below.

Values are checked before anything runs (`make` stops with `invalid option values: ...`): flags (`static`, `asan`, `test`, `demo`, `brief`, ...) accept `0`, `1`, `true` or `false`; `j`, `jtest`, `fuzz_time` and `repeat` an integer >= 1; `SBT_LOCK_TIMEOUT` and `test_timeout` an integer >= 0; `PORT` 1-65535; `compiler`, `platform`, `machine`, `libc` and `dist` the values of [cross-compilation.md](cross-compilation.md) and of this table. Empty means unset.

| Option | Default | Effect |
|--------|---------|--------|
| `m=` / `modules=` | all | Build only the listed modules (plus their dependencies). See [`m=` vs `fmod=`](#m-vs-fmod). |
| `fmod=` | | Build only the listed modules, **without** their dependencies. |
| `mode=` | `default` | Build variant (`default`, `debug`, `release`, or project-defined modes). |
| `static=1` | off | Build static libraries (`.a`) instead of shared. |
| `combined=1` | off | Also produce a **single final library** `<app.name>` in `build/<...>/lib/` containing the objects of **all** built modules. Static (`.a`) when `static=1`, shared otherwise. Module-internal libs are absorbed; external libs (vcpkg/system) remain link-time dependencies for the consumer. Handy for distributing a one-file SDK. |
| `test=1` / `t=1` | off | Build test binaries. |
| `demo=1` | off | Build demo executables. |
| `bench=1` | off | Build benchmark binaries (`env.build_bench`); `make dep` installs `bench_extlibs`. Set by `make bench` and `make dep bench`. |
| `fuzz=1` | off | Build libFuzzer binaries (`env.build_fuzz`) and instrument every unit with `-fsanitize=fuzzer-no-link`. Native linux build only, `gcc` is switched to `clang`. Set by `make fuzztest`. |
| `compile_commands=1` | **on** | Generate `compile_commands.json` (clangd) in the build directory. `compile_commands=0` to disable. |
| `nocache=1` | off | Disable ccache for this build. |
| `compile_time=1` | off | Report per compile unit at the end of the build: clang wall time and top headers (inclusive, from `-ftime-trace`), line count after preprocessing. Needs `compile_commands=1`. Adds `-ftime-trace` (clang, ndk, emscripten, filc) or `-ftime-report` (gcc, mingw, zig; output inline, no per-unit time). Toggling it rebuilds every unit once. ccache hits report no time. |
| `v=1` / `verbose=1` | off | Verbose output. |
| `cpu=` | `$CPU` | Target CPU for `-march=`/`-mcpu=` (e.g. `cortex-a72`, `x86-64-v3`). |
| `triplet=` | auto | Override the vcpkg triplet used by `make dep`. |
| `cross_sysroot=` | | Path to a cross sysroot; sets `PKG_CONFIG_SYSROOT_DIR` and pkg-config search paths for cross builds. |
| `with-system-packages=<pm>` | off | `make dep`: skip extlibs mapped in `<pm>_packages`; supported values are `apt`, `pacman`, `apk`, and `yum`. |
| `fgit=1` | off | `make dep`: force re-clone of git dependencies. |
| `SBT_LOCK_TIMEOUT=seconds` | `7200` | Wait up to this many seconds for the lock of the build variant (`<build_path>/.sbt.lock`; other machine, platform, libc, compiler, mode or linkage run in parallel); `0` disables it. Read-only goals and the `adb`/`android-emu*` goals do not take the lock. `make dep` also holds `$VCPKG_ROOT/.sbt-vcpkg-<triplet>.lock` while vcpkg installs, so two fetches of one triplet never build the same port twice (the second restores the first one's archives); other triplets fetch in parallel. |
| `j=number` | logical cores - 1 | SCons parallel jobs. |
| `repeat=number` | | Repeat each test the requested number of times. |
| `jtest=number` | off | Run each test binary as `number` concurrent gtest shards (`GTEST_TOTAL_SHARDS` / `GTEST_SHARD_INDEX`, like `ctest -j`); modules stay sequential. Output is shown per module once all its shards finished. Ignored under gdb and on web/android. Tests sharing a fixed port or file must tolerate concurrent runs. |
| `test_timeout=seconds` | non-interactive goals (`itest`, `iasantest`, ...): `test_timeout` of `app.py`, else `300`; interactive goals: off | Stop each test binary (each shard with `jtest`) after `seconds`: `SIGTERM`, then `SIGKILL` 10 s later, to its whole process group on non-interactive goals and to the binary alone on interactive ones (which keep the terminal); the module fails and the recap says it timed out. `0` disables it. Ignored under gdb. |
| `save=name` | | `make bench`: keep the run's reports as baseline `name` (`<build_path>/bench/baselines/name/`, a path with a `/`). See [Benchmarks](#benchmarks). |
| `compare=name` | | `make bench`: compare the run with baseline `name` (`BENCH COMPARE` block, `<build_path>/bench/compare.json`). |
| `bench_threshold=percent` | `5` | `make bench compare=`: change past which a benchmark regresses or improves. |
| `fuzz_time=seconds` | `15` | `make fuzztest`: run time of each fuzzer (`-max_total_time`). |
| `fuzz_args=flags` | | `make fuzztest`: extra libFuzzer flags, e.g. `"-max_len=64 -fork=4"`. |
| `brief=1` | off | Keep passing test output in logs and show failures in the console. |
| `env=path` | `env.py` | Load the named environment module instead of the default project `env.py`. |
| `dist=type` | | Select a distribution type (`tar`, `apt`, `pacman`, or `docker`). |
| `pkgdep=manager` | | Select the system package manager for `make pkgdep` (or `auto`). |
| `asan=1`, `ubsan=1`, ... | off | Sanitizers — see below. |
| `coverage=1` | off | gcovr coverage instrumentation — see below. |
| `docker_builder_image=...` | `debian:trixie-slim` | Docker distribution builder image. |
| `docker_runtime_image=...` | `debian:trixie-slim` | Docker distribution runtime image. |
| `docker_build_local=1` | off | Build the Docker image from the local project tree. |
| `PORT=number` | `8000` | Port used by `serve_bin` and `serve_demo`. |
| `ANDROID_API=number` | `24` | Android NDK target API level. |
| `ANDROID_NDK_PATH=path` | | Android NDK root. |
| `ANDROID_NDK_HOST_TAG=tag` | detected | Override the NDK prebuilt host tag. |
| `ANDROID_SDK_PATH=path` | | Android SDK root. |
| `JAVA_HOME=path` | | JDK root used for Android builds. |
| `FILC_PATH=path` | | Fil-C toolchain root. |

#### Sanitizers (build flags)

| Flag | Sanitizer | Compiler | Notes |
|------|-----------|----------|-------|
| `asan=1` | AddressSanitizer (`-fsanitize=address`) | gcc, clang | Detects buffer overflows, use-after-free, heap/stack/global overflows. Includes LSan on Linux. |
| `ubsan=1` | UndefinedBehaviorSanitizer (`-fsanitize=undefined`) | gcc, clang | Signed overflow, null deref, misaligned access. Mutually exclusive with other primary sanitizers. |
| `tsan=1` | ThreadSanitizer (`-fsanitize=thread`) | gcc, clang | Data races and deadlocks. Mutually exclusive with ASan/MSan/LSan/HWASan. |
| `lsan=1` | LeakSanitizer (`-fsanitize=leak`) | gcc, clang | Standalone memory leak detection (integrated in ASan by default on Linux). |
| `msan=1` | MemorySanitizer (`-fsanitize=memory`) | **clang only** | Reads from uninitialized memory. Mutually exclusive with other primary sanitizers. |
| `hwasan=1` | HWAddressSanitizer (`-fsanitize=hwaddress`) | gcc, clang | Like ASan but via ARM MTE hardware tagging. **arm64 only**. |

Primary sanitizers (asan, tsan, msan, hwasan, lsan) are **mutually exclusive** — enable only one at a time. UBSan and coverage can be combined with them freely.

#### Code coverage (gcovr / Cobertura)

```bash
make coverage=1                # Build with --coverage instrumentation
make covtest m=base            # Build + run tests + emit coverage.xml (Cobertura) + coverage.html
```

Requires `gcovr` (`pip install gcovr`). Output files are written to `<build_path>/coverage/coverage.xml`, `<build_path>/coverage/index.html` and `<build_path>/coverage/summary.json` (gcovr `--json-summary`: line, branch and function totals and percents). `<build_path>/coverage/` is deleted at the start of each run, and `make covtest` first deletes the `.gcda` counters of the previous runs (gcov would merge them into the new ones).

Coverage gates, in `app.py` (unset = no gate):

```python
gcov_fail_under = 80          # minimum line coverage percent (gcovr --fail-under-line)
gcov_fail_under_branch = 60   # minimum branch coverage percent (gcovr --fail-under-branch)
```

Below a threshold, `make covtest` exits non-zero after writing every report. When
`GITHUB_STEP_SUMMARY` is set (GitHub Actions), a coverage table is appended to it.

#### Static analysis (cppcheck)

```bash
make cppcheck                  # Analyse all modules
make cppcheck m=base,app       # Analyse specific modules
make cppcheck base             # Short form (positional arg)
```

Requires `cppcheck` (install via package manager). Default checks: `--enable=warning,style,performance,portability`, `--inline-suppr`, `--error-exitcode=1`. No C/C++ standard or language is forced — cppcheck picks the language from file extensions and its own default standard, so modules written for older standards (or plain C) are analysed correctly.

Configuration lives in `app.py`, in two layers with the same keys: a top-level `cppcheck` dict for the whole project, and `cppcheck-*` keys in a module's conf for per-subproject overrides. Module keys win over global ones; `enable` replaces the check set at each layer, list keys accumulate, and raw `args` are appended last so they can override anything (cppcheck keeps the last occurrence of value flags like `--std`, `--language`, `--platform`, `--error-exitcode`, `-j`).

```python
cppcheck = {
    "std":        "c++17",     # --std= (none by default)
    "language":   "c++",       # --language= (none by default)
    "enable":     ["all"],     # replaces the default check set
    "suppresses": ["uninitvar"],
    "defines":    ["FOO=1"],   # -D prefix optional
    "undefines":  ["BAR"],     # -U prefix optional
    "includes":   ["/usr/include/python3.12"],
    "args":       ["--addon=misra;misc.config"],  # verbatim, final override
}

modules = {
    "my-module": {
        "cppcheck-std": "c++23",          # per-module override of "std"
        "cppcheck-suppresses": ["unusedFunction"],
        "cppcheck-skip": False,           # True excludes the module entirely
    },
}
```

`unusedFunction` and `missingInclude` warnings are suppressed by default. Reports land in `<build_path>/cppcheck/<module>/` (`report.xml`, `stdout.txt`, `html/` when `cppcheck-htmlreport` is installed) plus a merged errors-only `<build_path>/cppcheck/errors.xml` and `<build_path>/cppcheck/summary.json` (`{ "modules": { <module>: { "errors", "issues", "rc", "report" } }, "errors", "issues", "threshold", "status" }`; `errors` counts `severity="error"` findings, `issues` every finding). `<build_path>/cppcheck/` is deleted at the start of each run.

By default `make cppcheck` fails on any finding (`--error-exitcode=1`). To gate on errors only:

```python
cppcheck_fail_under = 0   # max severity="error" findings tolerated; warnings/style no longer fail
```

When `GITHUB_STEP_SUMMARY` is set (GitHub Actions), a per-module table is appended to it.

### Testing

```bash
make test m=app                     # Build + run tests
make itest                          # Non-interactive tests
make test m=script fmod=client      # Build client too, but run ONLY script's tests
make test m=script fmod=all         # Build every module, run ONLY script's tests
make valtest                        # Tests with valgrind
make lvaltest                       # Tests with valgrind leak checking
make ttest                          # Tests with strace
make asantest / make iasantest      # Tests with ASan (+ non-interactive)
make ubsantest / make iubsantest    # Tests with UBSan
make tsantest / make itsantest      # Tests with TSan
make lsantest / make ilsantest      # Tests with LSan (standalone)
make msantest / make imsantest      # Tests with MSan (clang only)
make hwasantest / make ihwasantest  # Tests with HWASan (arm64 only)
make covtest                        # Tests + Cobertura coverage report
make bench m=app                    # Build (mode=release) + run benchmark binaries only
make bench compare=main             # ... and compare with a saved baseline (save=main)
make fuzztest m=app t=Slice          # Build (clang) + run the libFuzzer binaries (fuzz_time=seconds each)
make perftest m=app                   # perf record each test binary + the slowest tests
make iperftest                       # Same, non-interactive
make test repeat=3 brief=1           # Repeat tests and keep passing output in logs
make test jtest=8                    # Run each test binary as 8 concurrent shards
```

#### What the tests get (self-contained run environment)

`make test` regenerates `<build_path>/test/.env` from the build description before each
run; `execute_tests.sh` sources it and runs each module's test binary from that module's
own source directory (so relative fixture paths resolve), with logs per module under
`<build_path>/test/logs/<module>/`.

The default test profile is `gtest`, selected with `TEST_PROFILE`; profiles live in
`makefile/scripts/tests/profiles/`. `repeat=N` substitutes `N` into the profile's repeat
flags, `brief=1` enables its brief-output flags, and `jtest=N` exports the profile's
`TEST_SHARD_ENV` (`@TOTAL@` = N, `@INDEX@` = 0..N-1) to N concurrent runs of each binary; a
profile without it does not shard. Set `TEST_PROFILE_DIR` to use a
different profile directory.

The `.env` exports, in order (later wins — a project `app.generate_test_env` / addon can
override any engine value):

1. **Engine paths and Python**: `APP_NAME`, `PROJECT_ROOT_PATH`, `MODULES_PATH`, `BUILD_PATH`,
   `LIB_PATH`, `BIN_PATH`, `ETC_PATH`, `SHARE_PATH`, `EXTLIB_PATH`, `EXTLIB_LIB_PATH`,
   `TEST_PATH`, `TEST_BIN_PATH`, `BENCH_PATH`, `BENCH_BIN_PATH`, `EXPORT_PATH`, `TEST_RUNNER`, `TEST_BIN_EXT`, `PYTHON_BIN`
   (the interpreter used for the test run).
2. **Engine platform facts**: `SBT_PLATFORM`, `SBT_MACHINE`, `SBT_LIBC`, `SBT_MODE`,
   `SBT_COMPILER`, `SBT_TRIPLET`, `SBT_LIBS_TYPE`, `SBT_CROSS` (`1`/`0`) — what the test
   process would otherwise have to guess from `uname`.
3. **App/addon test env**: whatever `app.generate_test_env(builder)` returns, then
   `TEST_RUN_FLAGS`-style overrides from `app.generate_test_command(builder)`.

The same facts are available to Make as `$(PLATFORM)`, `$(MACHINE)`, `$(LIBC)`,
`$(COMPILE_MODE)`, `$(COMPILER)`, `$(GNU_TRIPLET)`, `$(CROSS)`.

A module whose test binary needs a launcher (an `LD_PRELOAD` sandbox such as
`umockdev-wrapper`) gets it from `TEST_WRAPPER_MODULE_<module>`, exported by
`app.generate_test_env`; characters other than letters, digits and `_` in the module name
become `_`. The value is a command line put before the binary, outside the debugger and
perf, inside the test timeout; every `jtest` shard runs under it with its own shard env.
It applies to native runs only: under a test runner (wine, qemu, node) or on web and
android it is ignored with a warning, since it would launch the emulator. When its first
word is not found on `PATH` the module runs without it, with a warning: tests that need
the launcher skip themselves.

```python
def generate_test_env(builder):
    return {"TEST_WRAPPER_MODULE_usb": "umockdev-wrapper"}
```

#### Machine-readable reports

Each run ends with a `TEST RESULTS` recap, printed after the failure details: one line per
module (tests, failures, duration) followed by its `FAILED` and `SKIPPED` tests with their
duration, then the totals and the lists of failed and skipped tests (colored on a terminal only),
and a `results:` block with the absolute paths to look at: `summary` (`summary.json`), `report`
(the merged `report.xml`, when written), `reports/`, `logs/` (`<module>/output.log`) and, under
`make perftest`, `perf/`. Its last line, `open: file:///.../report.html`, is the html report: a terminal
hyperlink (ctrl+click) when the output is a terminal, a plain url otherwise; `BENCH COMPARE` ends the
same way.
`v=1` / `verbose=1` also lists the passed tests (`OK`). It is read from the gtest
XML reports (Google Benchmark JSON under `make bench`), so it needs them (see
`TEST_REPORT_FLAGS` below); a module without a report shows its exit code. With `repeat=N`,
gtest reports the last iteration only.

`test_timeout = seconds` in `app.py` sets the per binary limit of the non-interactive goals
(default `300`, `0` disables it); `test_timeout=` on the command line overrides it.
A binary that did not end on its own is told apart from failed tests: exit `124`/`137` under
`test_timeout` is `timed out after Ns`, any exit other than `0`/`1` is `crashed` (with the signal
name for `128+n`). The recap marks the module line and ends with `crashed:` / `timed out:` lists
naming the test that was running: one started in the log and never ended (profile
`TEST_START_PATTERN` / `TEST_END_PATTERN`; brief runs print no start line), or one named by
`TEST_INTERRUPT_PATTERN`, a regex an app can export from `generate_test_env` for the line its
own watchdog prints (group 1 = the test).

Each run also writes, even when tests fail:

- `<build_path>/test/reports/<app>_<module>.xml` — one gtest XML per module
  (`--gtest_output=xml:$REPORT_DIR/`, the engine default assigned through
  `TEST_REPORT_FLAGS`; set it empty to disable or to another flag — from the env, an
  app/addon `.env` export, or a custom profile — to change it). `test_module_reports =
  False` in `app.py` deletes them once merged.
- `<build_path>/test/report.xml` — all module reports merged into one JUnit-style
  `<testsuites>` (suites prefixed with `<module>.`), for CI test-report viewers. A crashed or
  timed out binary adds a suite named after its module with one `<error>` case (the
  interrupted test, else `(binary)`), counted in `errors`.
- `<build_path>/test/summary.json` — `{ "app", "status", "report", "tests": { "total",
  "passed", "failed", "skipped", "time" }, "failed_tests": [ { "module", "test" } ],
  "skipped_tests": [ { "module", "test" } ], "crashed": [ { "module", "exit_code", "signal",
  "tests" } ], "timed_out": [ { "module", "seconds", "tests" } ], "modules": { <module>: {
  "exit_code", "status", "outcome", "signal", "interruption", "unfinished_tests", "report",
  "log", "tests", "failed_tests" } } }`. `outcome` is `passed`, `failed`, `crashed` or
  `timeout`; `tests` is `null` for a module without a report. Post-process it
  (upload, gate, badge) from an [addon](addon.md) `addon/makefile/addon.mk` target.
- `<build_path>/test/report.json` — the whole run: `summary.json` plus `kind` (`test` or
  `bench`), `date`, `build` (the `.env` platform facts: `platform`, `machine`, `libc`, `mode`,
  `compiler`, `triplet`, `libs_type`, `cross`) and, per module, `cases`: `{ "name", "status",
  "time", "message" }` (the gtest failure or skip message). Under `make bench` each module also
  carries the raw Google Benchmark `benchmarks` runs and its `context`.
- `<build_path>/test/report.html` — one self-contained page (no network, opens from disk) made
  from `report.json`, for runs with many tests: a sticky toolbar filters every table by name or
  module (`/` focuses it, `Escape` clears it) and by status (chips with their counts), shows how
  many cases match, folds or unfolds everything; module blocks open on a match and count their
  matching cases; every column header sorts its table. The page holds overview cards, a
  results-by-module chart and a module table linking to each module, the failures (folded past
  10) with their message, every module's cases, links to the logs. `make bench` writes the same
  page under `<build_path>/bench/` with a median-time chart per module (log scale, one dot per
  repetition; folded past 30 benchmarks), a repetitions sparkline per benchmark (each
  repetition in run order against the median: drift, warmup or an outlier stand out), the
  baseline comparison (chart of the changed benchmarks past 30, status chips, sortable table)
  and the machine facts. Both pages use one stylesheet (`makefile/scripts/tests/report.css`,
  inlined), dark by default with a light theme button.

Each test run starts by deleting the previous `reports/*.xml`, `report.xml`, `report.json`,
`report.html` and `summary.json`
(whatever the modules it runs); `reports/perf/` is only emptied by `make perftest`.

When `GITHUB_STEP_SUMMARY` is set (GitHub Actions), a markdown table of modules and the
failed and skipped tests is appended to it.

#### Benchmarks

`make bench` builds the benchmarks alone (`bench=1`; tests too only with `test=1` on the command
line), then runs the binaries from `<build_path>/bench/bin/` through the test executor, with the
test goal's options: modules (`m=`, `make bench MODULE`), filter (`t=`, `make bench MODULE
FILTER`), `ls`, `repeat=`, `test_timeout=`, `v=`, `TEST_ARGS`, `DEBUGGER`, runners. Logs,
reports and `summary.json` land under `<build_path>/bench/`; the console says `benchmarking
module`, `BENCH RESULTS`. `jtest=` is ignored (shards would skew the timings), `brief=` too
(Google Benchmark has no brief output).

Without `mode=` on the command line `make bench` and `make dep bench` use `mode=release` (a
`-O0` measure is meaningless): run `make dep bench` once, and `build/last` then points to the
release tree. `make dep bench` installs the test deps too: the vcpkg manifest is per build
variant, so a bench-only manifest would remove the test deps from the release tree (and
`make dep test mode=release` alone removes the bench deps).

Benchmarks are [Google Benchmark](https://github.com/google/benchmark) binaries: the app
declares the library like its test framework, and `env.build_bench` builds with the `bench_*`
app conf and the module's pch, nothing from the test conf (`benchmark_main` provides `main`):

```python
# app.py
extlibs = {"benchmark": "1.9.5", ...}
bench_extlibs = ['benchmark']
bench_libs = ['benchmark_main', 'benchmark']

# <module>/scons.py
env.build_bench(Glob('bench/*.cpp'), libs=[env.module_format_name()])
```

The run uses the `benchmark` profile whatever `TEST_PROFILE` and the `.env` flag overrides
say: `t=` becomes `--benchmark_filter` (a regex), `repeat=N` `--benchmark_repetitions=N`
(one process: every repetition is kept in the report, plus mean, median, stddev and cv rows),
`ls` `--benchmark_list_tests`. `--benchmark_context` stores
the build facts in every report: `sbt_mode`, `sbt_compiler`, `sbt_triplet`, `sbt_libs_type` and
`git_rev` (`git describe --always --dirty` of the project, when it is a git checkout).

Each module writes `<build_path>/bench/reports/<app>_<module>.json` (`--benchmark_out`), which
the recap, `summary.json`, `report.json`, `report.html` and the merged `report.xml` (one
`<module>.benchmarks` JUnit suite per module) read: one case per benchmark, its repetitions merged (time summed,
iterations x real time; aggregates such as `_mean` left out). Google Benchmark exits `0` on
`SkipWithError`: the profile's `TEST_LOG_FAILURE_PATTERN` (`ERROR OCCURRED:`) fails the module
instead, and a `SkipWithMessage` run counts as skipped. The recap ends with `warnings:` (also
`warnings` in `summary.json`) when the reports' context makes the timings unreliable: CPU
frequency scaling or ASLR enabled, a debug build of the benchmark library, a mode other than
`release`, a load average above half the CPUs.

```bash
make bench save=main                 # Run, then keep the reports as baseline "main"
make bench compare=main              # Run, then compare with baseline "main"
make bench compare=main repeat=5     # Medians of 5 repetitions, noise-aware
make bench compare=main save=main    # Compare, then replace the baseline
make bench compare=ci/bench-main     # A path (relative to the project) instead of a name
```

`save=NAME` copies the run's reports to `<build_path>/bench/baselines/NAME/` (a value with a
`/` is a directory path) once every benchmark passed; `make clean` deletes the baselines with
`<build_path>/bench/`. `compare=NAME` compares each benchmark's median real time with the
baseline's: past `bench_threshold=` percent (default `5`) it is a `regression` or an
`improvement`, unless the change stays within twice the repetitions' coefficient of variation
(`noise`, needs `repeat=` >= 2); `new`, `removed` and `unmeasured` (errored or skipped on one
side) complete the statuses. The `BENCH COMPARE` block lists the changed benchmarks (all with
`v=1`), the counts, and the context keys that differ from the baseline (mode, compiler,
triplet, libs type, CPU count, library version), and ends with the path of
`<build_path>/bench/compare.json`, which it writes
(`baseline`, `threshold_percent`, `counts`, `context_mismatch`, `benchmarks`: `module`,
`benchmark`, `status`, `baseline_ns`, `current_ns`, `delta`, `cpu_delta`, `noise`) and appends
a table to `GITHUB_STEP_SUMMARY`. A regression does not fail the run: gate on `compare.json`;
a baseline without report for the modules run does.

#### Profiling the tests (perf)

`make perftest` (`iperftest` for the non-interactive variant) runs the tests like `make test`
with every test binary under `perf record` (`--call-graph dwarf` at 499 Hz, user space only,
so it works with `kernel.perf_event_paranoid=2`) and lists the 10 slowest tests in the recap
and as `slowest` in `summary.json`. Per module it writes, in `<build_path>/test/reports/perf/`:

- `<module>.data` — the raw recording, for `perf report -i` / `perf annotate` / `perf script`.
- `<module>.perf.txt` — `perf report --stdio` text, symbols above 1%.

`make perftest` empties `perf/` before recording; the other test goals leave it alone.

Needs `perf` (not installed by `make dep`). An optimized build is advised
(`mode=release`): a `-O0` profile is misleading.

With `jtest=N` each shard is recorded on its own (`<module>.<shard>.data` / `.perf.txt`,
`perf` cannot merge them) and test durations include the contention between shards:
use `jtest=1` for numbers to compare.

The recorded process starts with default signal dispositions and an empty signal mask (`perf`
blocks `SIGWINCH` and ignores `SIGUSR2` in its workload, which breaks tests of signal handling).

Under a runner (wine, qemu-user, node) `perf` would profile the emulator, not the test:
the profile is skipped with a warning and only the timings stay. A web build has no timings
unless the gtest XML reaches the host disk.

`make test ls` lists the tests of each module and exits non-zero when no test binary was
built.

#### Fuzzing (libFuzzer)

`make fuzztest` (`fuzz_test`) builds the libFuzzer binaries (`fuzz=1`, `asan=1`, `ubsan=1`; tests too only with
`test=1` on the command line) and runs each for `fuzz_time=` seconds (default `15`). Fuzzing is clang's
libFuzzer, so on a native linux build `fuzz=1` replaces `gcc`, `zig` and `filc` by `clang` (the build path is
the clang one) and warns `switching compiler gcc to clang`. `platform=windows|android|web` or a cross
`machine=` stops at startup with `fuzzing (fuzz) does not work on platform windows: it is clang's libFuzzer,
native linux only`. `fuzz` cannot be combined with another primary sanitizer. The goal has no non-interactive
variant; `DEBUGGER` and `DEBUGGER_ARGS` wrap each fuzzer (a memory cap, valgrind, ...).

A module declares its fuzzers in its `scons.py`, one per source file (one class per file, like the tests and
the benchmarks); `env.build_fuzz` builds nothing without `fuzz=1`:

```python
for src in Glob('fuzz/*.cpp'):
    env.build_fuzz(src, name=env.module_format_name() + '_' + env.file_basename(src),
                   libs=[env.module_format_name()])
```

Each source defines its own `LLVMFuzzerTestOneInput` (libFuzzer provides `main`; `<fuzzer/FuzzedDataProvider.h>`
ships with clang), so a fuzzer keeps one corpus and one coverage focus. Compared to a test binary the link adds
`-fsanitize=fuzzer`, the app conf is `fuzz_extlibs`, `fuzz_libs`, ... (`make dep fuzz=1` installs `fuzz_extlibs`)
instead of `test_*`, and the module pch is used without its test header. A harness reports a broken property
with `abort()`.

Binaries land in `<build_path>/fuzz/bin/`. `m=` keeps the binaries named `<app>_<module>` or
`<app>_<module>_*`, `t=` (or `make fuzztest MODULE FILTER`) those whose name contains the filter; without
either every binary of that directory runs, `fuzz_time` seconds each. Per binary, state lives in `<build_path>/fuzz/work/<binary>/`:

- `corpus/` — replayed and grown by every run, so coverage accumulates between runs.
- `artifacts/` — the `crash-*`, `oom-*` and `timeout-*` inputs; replay one with `<binary> <artifact>`.

A source `fuzz/Foo.cpp` can come with `fuzz/Foo.dict` (a libFuzzer dictionary: the tokens of the format) and
`fuzz/Foo.seeds/` (valid inputs, read-only): `env.build_fuzz` copies them next to the binary as
`<name>.dict` and `<name>.seeds/`, and the run passes them as `-dict=` and as a second corpus directory. A seed
is a raw input: `FuzzedDataProvider` reads integers from the end of the input and bytes or strings from the
front, so a seed is the payload followed by the bytes the harness reads as integers.

Every run uses `-timeout=10` (a unit slower than 10 s is a hang), `-use_value_profile=1` (comparisons against
multi-byte constants guide the mutations) and `-print_final_stats=1`; `ubsan` findings abort (`-fno-sanitize-recover`)
so they are crashes too. `fuzz_args="-max_len=64 -fork=4"` appends any libFuzzer flags, parsed after these
defaults so they win. Once done, a line sums up the coverage (`cov`), features (`ft`) and speed (`exec/s`) of
each fuzzer: a harness stuck at a tiny `cov` does not reach the code it targets.

The console log of each run is kept in `<build_path>/fuzz/logs/`. The goal fails when a fuzzer exits non-zero.
`make clean` deletes `<build_path>/fuzz/`, corpus included.
