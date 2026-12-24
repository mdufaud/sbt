"""SCons environment methods for module builds.

Every function defined here becomes an env.method() available in each module's
scons.py once register_methods(base_env, ctx) has been called.  The BuildContext
*ctx* is captured by the closure wrappers inside register_methods(), so the
private implementation functions receive it as an explicit parameter.

Public API (methods available in module scons.py scripts):
  env.build_lib(src, name=None, static=None, **kwargs)
  env.build_bin(src, name=None, libs=[], android_dir=None, static_stdlib=False, static_libs=False, **kwargs)
  env.build_test(src, name=None, libs=[], static_stdlib=False, static_libs=False, **kwargs)
  env.build_bench(src, name=None, libs=[], static_stdlib=False, static_libs=False, **kwargs)
  env.build_fuzz(src, name=None, libs=[], static_stdlib=False, static_libs=False, **kwargs)
  env.build_demo(src, name, libs=[], android_dir=None, static_stdlib=False, static_libs=False, **kwargs)
  # static_libs: True (wrap all LIBS, requires .a files) or list[str] (wrap named libs only)
  env.build_demos(srcs, **kwargs)
  env.build_cpp_modules(src, **kwargs)
  env.build_header(src, test=False)
  env.build_config_header(template, header, replacements)
  env.export_test(includes=[], resources=[])
  env.copy_into_build(src, dst)
  env.file_basename(path)
  env.git_clone(url, branch, dest, recursive=False)
  env.file_replace(path, dic)
  env.build_replace(to_replace, replace_dic)
  env.create_module_env(**kwargs)
  env.pkg_config(config)
  env.parse_config(config)
  env.find_in_file(src, search_str)
  env.filter_files(files_lst, filter_lst)
  env.is_opt(name, default="")
  env.get_opt(name, default="")
  env.module_name()
  env.module_format_name()
  env.module_conf()
  env.module_dir()
  env.modules_to_build()
  env.app()
  env.builder()
  env.logger()
  env.is_dry_run()
"""

from glob import glob
from glob import escape as glob_escape
import time
import json
import os
from os import path as os_path

from SCons.Script import Action, NoCache

from sbt.core import builder
from sbt.core import logger
from sbt.core.utils import dedupe_keep_order
from sbt.build import cpp_module_parse as build_cpp_modules
from sbt.build import modules as build_modules_util
from sbt.scons import utils as scons_utils
from sbt.scons import android as scons_android
from sbt.scons import cpp_modules as scons_cpp_modules
from sbt.scons import env_factory
from sbt.scons import pch as scons_pch

# export/<module>/<TEST_INCLUDE_DIR>: exported test headers, linked into consumers' extlib
TEST_INCLUDE_DIR = "test-include"
TEST_HEADER_EXTENSIONS = (".h", ".hh", ".hpp", ".hxx", ".inl", ".ipp", ".tpp")


###############################################################################
# Private helpers
###############################################################################

def _track_time(env, result, ctx, objects=None):
    times = ctx.state.module_times.setdefault(env['APP_MODULE_NAME'], [None, None, False])

    def _start(target, source, env):
        now = time.time()
        if times[0] is None or now < times[0]:
            times[0] = now

    def _end(target, source, env):
        now = time.time()
        if times[1] is None or now > times[1]:
            times[1] = now

    def _final_end(target, source, env):
        _end(target, source, env)
        times[2] = True

    final = scons_utils.as_list(result)
    if objects is None:
        objects = [src for node in final for src in node.sources]
    objects = scons_utils.as_list(objects)
    env.AddPreAction(objects + final, Action(_start, None))
    # objects rebuilt identical leave the final targets up to date: their end counts too
    env.AddPostAction(objects, Action(_end, None))
    env.AddPostAction(final, Action(_final_end, None))


def _origin_rpath_flags(env, artifact_dir):
    """$ORIGIN-relative -rpath flags so an artifact in *artifact_dir* finds its libs.

    Relpath to the lib dirs follows the layout and survives `make install` (bin stays
    a sibling of lib). Each lib needs its own rpath: DT_RUNPATH is not inherited from
    the loader. Emitted as LINKFLAGS via Literal() because the RPATH var routes through
    RDirs and consumes the literal $ORIGIN.
    """
    if builder.do_distribution() or builder.build_compiler in ("mingw", "em", "ndk"):
        return []
    flags = []
    seen = set()
    lib_dirs = (builder.build_lib_path, builder.build_extlib_lib_path)
    if env.get("SBT_LINKS_DEV"):
        # first: a stale build/lib copy of a module now built as dev must not win
        lib_dirs = (builder.build_dev_lib_path,) + lib_dirs
    for lib_dir in lib_dirs:
        rel = os_path.relpath(lib_dir, artifact_dir)
        origin = "$ORIGIN" if rel == os_path.curdir else os_path.join("$ORIGIN", rel)
        if origin not in seen:
            seen.add(origin)
            flags.append(env.Literal("-Wl,-rpath," + origin))
    for extra in env.get("RPATH_EXTRA_DIRS", []):
        flags.append(env.Literal("-Wl,-rpath," + extra))
    return flags


def _android_java_dirs(env, program_closure, ctx):
    """Java source dirs of the module and of every local module it links: each ships into the APK."""
    module_name = env['APP_MODULE_NAME']
    conf = env['APP_MODULE_CONF']
    java_dirs = []
    for modname in [module_name] + conf.get("depends", []) + list(program_closure):
        modconf = conf if modname == module_name else ctx.build_modules.get(modname, {})
        if modconf.get("external"):
            continue
        for rel in modconf.get("android-java-dirs", []):
            path = os_path.join(builder.build_modules_path, modname, rel)
            if path not in java_dirs:
                java_dirs.append(path)
    return java_dirs


def _android_build_apk(env, src, name, output_dir, libs, ctx, android_dir=None, program_closure=(), **kwargs):
    """Orchestrate building an Android APK from the given source(s).

    Stages a Gradle project from templates, compiles a SharedLibrary, copies
    the .so into jniLibs, then runs gradle assembleDebug.
    """
    module_dir = env['APP_MODULE_DIR']

    apk_env = env.Clone()
    apk_env.Prepend(LIBS=libs)
    _add_program_depends(apk_env, program_closure, False, ctx)
    scons_utils.add_env_app_conf(ctx.app, apk_env, "demo")
    for app_conf in ctx.default_app_conf_to_get:
        scons_utils.add_env_app_conf(ctx.app, apk_env, "demo", app_conf)
    scons_pch.verify(apk_env)

    module_android_dir = os_path.join(module_dir, android_dir) if android_dir else None
    project_name = ctx.app.name
    config = scons_android.load_override_config(module_android_dir, project_name=project_name) if module_android_dir else {
        "namespace": f"{scons_android.java_safe(project_name)}.{scons_android.TEMPLATE_NAMESPACE_SUFFIX}",
        "native_activity": False,
    }

    sanitized_name = name.replace("-", "_").lower()
    extra_srcs = []
    ndk_root = builder.get_ndk_root()

    if config["native_activity"]:
        glue_src = os_path.join(
            ndk_root, "sources", "android", "native_app_glue", "android_native_app_glue.c"
        )
        extra_srcs.append(glue_src)
        apk_env.Append(SHLINKFLAGS=[
            '-u', 'ANativeActivity_onCreate',
            '-Wl,--no-undefined',
            '-static-libstdc++',
        ])
    else:
        bridge_src = scons_android.stage_bridge_source(
            os_path.join(builder.build_path, "apk-obj", sanitized_name, "terminal_bridge.cpp"),
            config["namespace"], project_name, name,
        )
        extra_srcs.append(bridge_src)
        # The bridge defines __wrap_exit: exit() in this .so returns to the terminal instead of killing the app.
        apk_env.Append(SHLINKFLAGS=['-Wl,--no-undefined', '-static-libstdc++', '-Wl,--wrap=exit'])
        for lib in ['android', 'log']:
            if lib not in apk_env.get('LIBS', []):
                apk_env.Append(LIBS=[lib])

    all_srcs = scons_utils.as_list(src)
    objects = apk_env.SharedObject(all_srcs)
    pch = apk_env.get("PCH")
    if pch:
        apk_env.Depends(objects, pch["node"])
    extra_env = apk_env.Clone()
    scons_pch.strip(extra_env, log=False)
    for extra_src in extra_srcs:
        basename = os_path.splitext(os_path.basename(extra_src))[0]
        obj_path = os_path.join(builder.build_path, "apk-obj", sanitized_name, basename)
        objects.extend(extra_env.SharedObject(obj_path, extra_src))

    so_path = os_path.join(builder.build_lib_path, sanitized_name)
    so_lib = apk_env.SharedLibrary(so_path, objects)

    staging_dir = os_path.join(builder.build_path, "apk-staging", sanitized_name)
    apk_output = os_path.join(output_dir, f"{name}.apk")
    android_permissions = env['APP_MODULE_CONF'].get('android-permissions', [])
    java_dirs = _android_java_dirs(env, program_closure, ctx)

    # Compute the Gradle build type from the sbt compile "mode". The mapping is a
    # project decision declared via `android_release_modes` (a list) in app.py.
    # The Gradle caches are kept in a single shared dir per build configuration
    # (a sibling of lib/ and demo/, removed by `make clean`).
    build_type = scons_android.get_gradle_build_type(ctx.app, builder.build_mode)
    gradle_cache_dir = scons_android.get_gradle_cache_dir()
    ndk_version = builder.get_ndk_version() or (os_path.basename(ndk_root) if ndk_root else None)
    sign_config = scons_android.sign_config_path(getattr(ctx.app, "android_sign_config", None))

    # Staging is input-driven, not rebuilt on every run: bundled templates,
    # the module's android/ overrides, keystore config. The stage action
    # content-syncs the staging dir (android.stage_gradle_project), so
    # Gradle's up-to-date checks and caches survive incremental builds.
    stage_inputs = list(scons_android.template_files())
    if module_android_dir and os.path.isdir(module_android_dir):
        for root, _dirs, files in os.walk(module_android_dir):
            for f in files:
                if f != "config.py":
                    stage_inputs.append(os_path.join(root, f))
    for java_dir in java_dirs:
        for root, _dirs, files in os.walk(java_dir):
            stage_inputs.extend(os_path.join(root, f) for f in files)
    if sign_config:
        stage_inputs.append(sign_config)

    # The stage substitutions that are derived values (namespace, permissions,
    # ndk version, signing...) are not files, so record them in a fingerprint
    # used as a stage input: any change re-runs staging, whose content-sync
    # rewrites the staged project (and drops files made obsolete by the change).
    stage_config_fp = {
        "config": config,
        "name": name,
        "permissions": android_permissions,
        "java_dirs": java_dirs,
        "build_type": build_type,
        "ndk_version": ndk_version or "",
        "gradle_cache_dir": gradle_cache_dir or "",
        "sign_config": sign_config or "",
    }
    stage_inputs.append(apk_env.Value(json.dumps(stage_config_fp, sort_keys=True, default=str)))

    stage_stamp = os_path.join(builder.build_path, "apk-staging", f"{sanitized_name}.stage.stamp")

    def _stage_apk(target, source, env):
        scons_android.stage_gradle_project(
            staging_dir, name, module_android_dir, permissions=android_permissions, java_dirs=java_dirs,
            project_name=project_name,
            gradle_cache_dir=gradle_cache_dir,
            ndk_version=ndk_version,
            sign_config=sign_config,
        )
        # The stamp must carry content: SCons decides out-of-date-ness by
        # content, and an empty stamp would never mark the APK stale after a
        # config-only change (permissions, namespace, ndk version, signing).
        with open(str(target[0]), "wb") as fd:
            fd.write(source[-1].get_contents())

    stage_cmd = apk_env.Command(stage_stamp, stage_inputs, _stage_apk)

    def _package_apk(target, source, env):
        # In a shared (non-static) build the module libs are separate .so that
        # the entry links against via DT_NEEDED. Android only ships real .so in
        # the APK, so bundle every module .so into jniLibs too: Android's app
        # namespace resolves DT_NEEDED against the extracted native lib dir, so
        # jniLibs is all the dynamic linker needs to load the module chain when
        # System.loadLibrary(entry) runs. The .so list is resolved at build
        # time (none exist yet when the env is configured); a module .so change
        # relinks so_lib, which re-runs this action, so copies stay fresh.
        module_sos = []
        if not builder.build_static_libs:
            module_sos = scons_android.collect_module_sos(
                builder.build_lib_path, list(apk_env["LIBS"])
            )
        # SharedLibrary returns a list of nodes; entry [0] is the .so itself.
        scons_android.copy_so_to_jnilibs(staging_dir, str(scons_utils.as_list(so_lib)[0]), sanitized_name)
        scons_android.copy_module_sos_to_jnilibs(staging_dir, module_sos)
        return scons_android.build_apk(
            staging_dir, str(target[0]),
            build_type=build_type,
            gradle_cache_dir=gradle_cache_dir,
            apk_name=sanitized_name,
        )

    apk_cmd = apk_env.Command(apk_output, [so_lib, stage_stamp], _package_apk)
    ctx.state.add_targets(src)
    return apk_cmd


###############################################################################
# Build method implementations
###############################################################################

def _get_static_stdlib_flags():
    """Return per-compiler flags to link the C++ stdlib statically.

    Returns [] when it is already handled globally (build_static_libs)
    or when the compiler/platform embeds its stdlib unconditionally (em, zig, ndk).
    """
    if builder.build_static_libs:
        return []
    compiler = builder.build_compiler
    if compiler in ("gcc", "mingw"):
        return ["-static-libgcc", "-static-libstdc++"]
    if compiler == "clang":
        return ["-static-libstdc++"]
    # em, ndk, zig: stdlib always statically embedded — no extra flags needed
    return []


def _wrap_libs_static(env, static_libs):
    """Wrap selected LIBS with -Wl,-Bstatic/-Bdynamic to force static linking.

    static_libs can be:
      True        - wrap every string lib in LIBS (requires .a files to exist)
      list[str]   - wrap only the named libs; others remain in LIBS unchanged

    File-node LIBS (explicit .a/.so paths) are always left in LIBS untouched.
    No-op when build_static_libs is already set (entire build is static)
    or on compilers where the flag is irrelevant (em, zig).

    The wrapped flags are injected AFTER $SOURCES in LINKCOM so that static
    archives (.a) are resolved correctly (linker must see object undefined
    references before scanning the archive).
    """
    if builder.build_static_libs or builder.build_compiler in ("em", "zig"):
        return
    all_libs = list(env["LIBS"])
    if static_libs is True:
        to_wrap = [l for l in all_libs if isinstance(l, str)]
        keep = [l for l in all_libs if not isinstance(l, str)]
    else:
        wrap_set = set(static_libs)
        to_wrap_from_libs = [l for l in all_libs if isinstance(l, str) and l in wrap_set]
        keep = [l for l in all_libs if not isinstance(l, str) or l not in wrap_set]
        # Libs named in static_libs but not in LIBS are added directly to the static section
        found = set(to_wrap_from_libs)
        to_wrap = to_wrap_from_libs + [l for l in static_libs if l not in found]
    if not to_wrap:
        return
    env.Replace(LIBS=keep)
    wrapped_str = " ".join(["-Wl,-Bstatic"] + [f"-l{l}" for l in to_wrap] + ["-Wl,-Bdynamic"])
    env["_SBT_STATIC_LIBFLAGS"] = wrapped_str
    if "${_SBT_STATIC_LIBFLAGS}" not in str(env["LINKCOM"]):
        env["LINKCOM"] = str(env["LINKCOM"]) + " ${_SBT_STATIC_LIBFLAGS}"


def _is_dev(env):
    return build_modules_util.is_dev_module(env['APP_MODULE_CONF'])


def _dev_artifact_files(artifacts):
    files = list(artifacts.get("files", []))
    for lib_path in artifacts.get("libs", []):
        lib_dir, name = os_path.split(lib_path)
        for stem in ("lib" + name, name):
            files += glob(os_path.join(lib_dir, glob_escape(stem)) + ".*")
    return [path for path in files if os_path.lexists(path)]


def sync_dev_modules(ctx):
    """A module built for real loses every dev artifact a previous build left
    for it; the dev modules of this build are recorded for the next one."""
    if ctx.is_dry_run:
        return
    manifest_path = os_path.join(builder.build_dev_path, "modules.json")
    try:
        with open(manifest_path) as f:
            manifest = json.load(f)
    except (OSError, ValueError):
        manifest = {}
    for modname, conf in ctx.build_modules.items():
        if build_modules_util.is_dev_module(conf):
            manifest[modname] = {
                "libs": [info["path"] for info in ctx.state.generated_libs.get(modname, [])],
                "files": [info["path"] for info in ctx.state.generated_bins.get(modname, [])]
                         + ctx.state.dev_resources.get(modname, []),
            }
        elif modname in manifest:
            for path in _dev_artifact_files(manifest.pop(modname)):
                logger.info(f"removing dev copy of a built module: {path}")
                os.remove(path)
    if manifest:
        os.makedirs(builder.build_dev_path, exist_ok=True)
        with open(manifest_path, "w") as f:
            json.dump(manifest, f, indent=2)
    elif os_path.exists(manifest_path):
        os.remove(manifest_path)


def _add_program_depends(env, program_closure, static_libs, ctx):
    """Headers and exports of a program's program-only depends now; their lib
    names only exist once every module ran, see finalize_program_depends."""
    if not program_closure:
        return
    if any(build_modules_util.is_dev_module(ctx.build_modules.get(dep, {})) for dep in program_closure):
        env_factory.link_dev_libs(env)
    env.AppendUnique(CPPPATH=env_factory.depends_include_dirs(program_closure, ctx))
    for dep in program_closure:
        dep_conf = ctx.build_modules.get(dep, {})
        env.AppendUnique(
            CPPDEFINES=dep_conf.get("_resolved_export_defines", []),
            CPPFLAGS=dep_conf.get("_resolved_export_flags", []),
            LINKFLAGS=dep_conf.get("_resolved_export_link", []),
        )
    ctx.state.deferred_program_links.append((env, program_closure, static_libs))


def finalize_program_depends(ctx):
    """Prepend the program-only depends libs to their programs: SCons reads LIBS at build time."""
    for env, program_closure, static_libs in ctx.state.deferred_program_links:
        libs = [lib_info["name"] for dep in program_closure for lib_info in ctx.state.generated_libs.get(dep, [])]
        for dep in program_closure:
            libs += ctx.build_modules.get(dep, {}).get("_resolved_export_libs", [])
        env.Prepend(LIBS=dedupe_keep_order(libs))
        if static_libs:
            _wrap_libs_static(env, static_libs)


def _clone_env_with_new_libs(self, libs, static_stdlib):
    """Clone the module env for a bin/test/demo artifact: prepend LIBS + static stdlib."""
    artifact_env = self.Clone()
    artifact_env.Prepend(LIBS=libs)
    if static_stdlib:
        artifact_env.Append(LINKFLAGS=_get_static_stdlib_flags())
    return artifact_env


def _apply_bin_linkflags(self, env, rpath_target):
    """Append BIN_LINKFLAGS and the $ORIGIN rpath flags shared by bin/test/demo links."""
    if self['BIN_LINKFLAGS']:
        env.Append(LINKFLAGS=self['BIN_LINKFLAGS'])
    env.Append(LINKFLAGS=_origin_rpath_flags(env, rpath_target))


def _static_link_into_shared_lib(self, lib_env, static_libs):
    """Whole-archive static-only libs into the shared lib; drop them from consumers.

    PE has no symbol interposition: an archive linked into both this DLL and a
    consumer yields two copies of any global, breaking libs with process-global
    state. Bundling the full archive into the DLL keeps a single copy.

    Windows shared build only; elsewhere the libs link normally.
    """
    if builder.build_platform != "windows" or builder.build_static_libs:
        return
    drop = set(static_libs)
    archives = [os_path.join(builder.build_extlib_lib_path, f"lib{l}.a") for l in static_libs]
    self["LIBS"] = [l for l in self["LIBS"] if l not in drop]
    lib_env["LIBS"] = [l for l in lib_env["LIBS"] if l not in drop]
    lib_env.Append(LINKFLAGS=["-Wl,--whole-archive"] + archives + ["-Wl,--no-whole-archive"])


def _build_lib(self, src, name, static, ctx, **kwargs):
    static_libs = kwargs.pop("static_libs", None)
    module_name = self['APP_MODULE_NAME']
    if name is None:
        name = self["APP_MODULE_FORMAT_NAME"]

    dev = _is_dev(self)
    lib_dir = builder.build_dev_lib_path if dev else builder.build_lib_path
    lib_path = os_path.join(lib_dir, name)
    cpp_mods, build_kwargs = scons_cpp_modules.extract_imports(kwargs)

    if (static is not None and static is True) or builder.build_static_libs:
        objects = scons_cpp_modules.build_split_objects(self, src, ctx, cpp_modules=cpp_mods, **build_kwargs)
        lib = NoCache(self.StaticLibrary(lib_path, objects, **build_kwargs))
    else:
        objects = scons_cpp_modules.build_split_objects(self, src, ctx, shared=True, cpp_modules=cpp_mods, **build_kwargs)
        lib_env = self.Clone()
        lib_env.Append(LINKFLAGS=_origin_rpath_flags(lib_env, lib_dir))
        if static_libs:
            _static_link_into_shared_lib(self, lib_env, static_libs)
        # A shared Android module .so must carry the same C++ runtime as the
        # entry .so (-static-libstdc++): Android has no system libstdc++, and a
        # mixed static/shared STL across DSOs breaks the C++ runtime ABI. Each
        # module .so embeds its own copy, so no STL .so needs to be bundled.
        if builder.build_platform == "android" and not builder.build_static_libs:
            lib_env.Append(LINKFLAGS=["-static-libstdc++"])
        lib = NoCache(lib_env.SharedLibrary(lib_path, objects, **build_kwargs))

    _track_time(self, lib, ctx, objects)
    ctx.state.add_targets(src)
    ctx.state.add_generated("lib", ctx.state.generated_libs, module_name, name, lib_path)

    if builder.build_combined and not dev:
        ctx.state.lib_objects.setdefault(module_name, []).extend(
            objects if isinstance(objects, list) else [objects]
        )
    return lib


def _build_bin(self, src, name, libs, android_dir, ctx, **kwargs):
    static_stdlib = kwargs.pop("static_stdlib", False)
    static_libs = kwargs.pop("static_libs", False)
    module_name = self['APP_MODULE_NAME']
    if name is None:
        name = self['APP_MODULE_FORMAT_NAME']
    dev = _is_dev(self)
    bin_dir = builder.build_dev_bin_path if dev else builder.build_bin_path

    if ctx.build_platform == "android":
        apk = _android_build_apk(self, src, name, bin_dir, libs, ctx, android_dir, **kwargs)
        ctx.state.add_generated(
            "bin", ctx.state.generated_bins, module_name,
            f"{name}.apk", os_path.join(bin_dir, f"{name}.apk")
        )
        return apk

    bin_env = _clone_env_with_new_libs(self, libs, static_stdlib)
    if static_libs:
        _wrap_libs_static(bin_env, static_libs)

    cpp_mods, build_kwargs = scons_cpp_modules.extract_imports(kwargs)

    _apply_bin_linkflags(self, bin_env, bin_dir)

    name += ctx.bin_ext
    bin_path = os_path.join(bin_dir, name)
    if cpp_mods or bin_env.get("PCH"):
        objects = scons_cpp_modules.build_split_objects(bin_env, src, ctx, cpp_modules=cpp_mods, **build_kwargs)
        result = bin_env.Program(bin_path, objects, **build_kwargs)
        _track_time(self, result, ctx, objects)
    else:
        result = bin_env.Program(bin_path, src, **build_kwargs)
        _track_time(self, result, ctx)

    ctx.state.add_targets(src)
    ctx.state.add_generated("bin", ctx.state.generated_bins, module_name, name, bin_path)
    return result


def _add_phase_app_conf(env, ctx, phase):
    scons_utils.add_env_app_conf(ctx.app, env, phase)
    for app_conf in ctx.default_app_conf_to_get:
        scons_utils.add_env_app_conf(ctx.app, env, phase, app_conf)


def _build_test(self, src, name, libs, ctx, **kwargs):
    return _build_test_program(self, src, name, libs, ctx, builder.build_tests,
                               builder.build_test_path, "test", ctx.state.generated_tests, **kwargs)


def _build_bench(self, src, name, libs, ctx, **kwargs):
    return _build_test_program(self, src, name, libs, ctx, builder.build_benches,
                               builder.build_bench_path, "bench", ctx.state.generated_benches, **kwargs)


def _build_fuzz(self, src, name, libs, ctx, **kwargs):
    return _build_test_program(self, src, name, libs, ctx, builder.build_fuzz,
                               builder.build_fuzz_path, "fuzz", ctx.state.generated_fuzzes, **kwargs)


def _build_test_program(self, src, name, libs, ctx, enabled, out_path, gentype, registry, **kwargs):
    static_stdlib = kwargs.pop("static_stdlib", False)
    static_libs = kwargs.pop("static_libs", False)
    if not enabled or _is_dev(self):
        return None
    module_name = self['APP_MODULE_NAME']
    if ctx.modules_lst and module_name not in ctx.modules_lst:
        return None

    test_env = _clone_env_with_new_libs(self, libs, static_stdlib)
    if gentype == "fuzz":
        test_env.Append(LINKFLAGS=["-fsanitize=fuzzer"])
    cpp_mods, build_kwargs = scons_cpp_modules.extract_imports(kwargs)
    if cpp_mods and not builder.is_cpp_modules:
        return None
    conf = self['APP_MODULE_CONF']
    program_closure = conf.get("_program_depends", {}).get(gentype, [])

    exported_test_cpppaths = []
    for dep_modname in conf.get("depends", []) + program_closure:
        for include_path in ctx.state.exported_test_includes.get(dep_modname, []):
            exported_test_cpppaths.append(
                os_path.join(builder.build_modules_path, dep_modname, include_path)
            )
        dep_conf = ctx.build_modules.get(dep_modname, {})
        if dep_conf.get("external"):
            project = dep_modname.partition(":")[0]
            for exported in dep_conf.get("_exported_test_modules", []):
                path = os_path.join(builder.build_extlib_path, "export", project, exported, TEST_INCLUDE_DIR)
                if os_path.isdir(path):
                    exported_test_cpppaths.append(path)
    scons_utils.prepend_unique_paths(test_env, "CPPPATH", exported_test_cpppaths)
    _add_program_depends(test_env, program_closure, static_libs, ctx)

    # benches take bench_* conf and the module pch only: they build without test=1
    _add_phase_app_conf(test_env, ctx, gentype)
    if gentype == "test":
        scons_pch.use_test_header(test_env, ctx)
    scons_pch.verify(test_env)

    if static_libs and not program_closure:
        _wrap_libs_static(test_env, static_libs)

    _apply_bin_linkflags(self, test_env, os_path.join(out_path, "bin"))

    if name is None:
        name = self["APP_MODULE_FORMAT_NAME"]
    # test suffix, not bin suffix: on web the runner executes the .js node
    # binary, not the .html page a plain bin produces
    name += ctx.test_ext
    test_path = os_path.join(out_path, "bin", name)

    if cpp_mods or test_env.get("PCH"):
        objects = scons_cpp_modules.build_split_objects(test_env, src, ctx, cpp_modules=cpp_mods, **build_kwargs)
        test = test_env.Program(test_path, objects, **build_kwargs)
        _track_time(self, test, ctx, objects)
    else:
        test = test_env.Program(test_path, src, **build_kwargs)
        _track_time(self, test, ctx)

    if gentype == "fuzz":
        _install_fuzz_inputs(test_env, module_name, scons_utils.as_list(src)[0], os_path.relpath(test_path, builder.build_path))

    ctx.state.add_targets(src)
    ctx.state.add_generated(gentype, registry, module_name, name, test_path)
    return test


def _install_fuzz_inputs(env, module_name, src, program):
    module_dir = os_path.join(builder.build_modules_path, module_name)
    stem = os_path.splitext(os_path.relpath(env.File(src).srcnode().abspath, module_dir))[0]
    for suffix in (".dict", ".seeds"):
        scons_utils.install_module_res_into_build(env, module_name, stem + suffix, program + suffix, must_exist=False)


def _build_demo(self, src, name, libs, android_dir, ctx, **kwargs):
    static_stdlib = kwargs.pop("static_stdlib", False)
    static_libs = kwargs.pop("static_libs", False)
    if not builder.build_demo or _is_dev(self):
        return None
    module_name = self['APP_MODULE_NAME']
    if ctx.modules_lst and module_name not in ctx.modules_lst:
        return None
    program_closure = self['APP_MODULE_CONF'].get("_program_depends", {}).get("demo", [])

    if ctx.build_platform == "android":
        demo = _android_build_apk(self, src, name, builder.build_demo_path, libs, ctx, android_dir,
                                  program_closure=program_closure, **kwargs)
        ctx.state.add_generated(
            "demo", ctx.state.generated_demos, module_name,
            f"{name}.apk", os_path.join(builder.build_demo_path, f"{name}.apk")
        )
        return demo

    demo_env = _clone_env_with_new_libs(self, libs, static_stdlib)

    cpp_mods, build_kwargs = scons_cpp_modules.extract_imports(kwargs)
    scons_utils.add_env_app_conf(ctx.app, demo_env, "demo")
    for app_conf in ctx.default_app_conf_to_get:
        scons_utils.add_env_app_conf(ctx.app, demo_env, "demo", app_conf)

    _add_program_depends(demo_env, program_closure, static_libs, ctx)
    scons_pch.verify(demo_env)

    if static_libs and not program_closure:
        _wrap_libs_static(demo_env, static_libs)

    _apply_bin_linkflags(self, demo_env, builder.build_demo_path)

    name += ctx.bin_ext
    demo_path = os_path.join(builder.build_demo_path, name)
    if cpp_mods or demo_env.get("PCH"):
        objects = scons_cpp_modules.build_split_objects(demo_env, src, ctx, cpp_modules=cpp_mods, **build_kwargs)
        demo = demo_env.Program(demo_path, objects, **build_kwargs)
        _track_time(self, demo, ctx, objects)
    else:
        demo = demo_env.Program(demo_path, src, **build_kwargs)
        _track_time(self, demo, ctx)

    ctx.state.add_targets(src)
    ctx.state.add_generated("demo", ctx.state.generated_demos, module_name, name, demo_path)
    return demo


def _build_demos(self, srcs, **kwargs):
    for src in srcs:
        name = self.file_basename(src)
        self.build_demo(src, name=name, **kwargs)


def _build_header(self, src, ctx, test=False):
    """Compile *src* into a precompiled header owned by this module. Modules
    listing this one in their own 'depends' consume it; with *test*, only their
    test binaries do, and only when tests are built (see docs/pch.md)."""
    if not test:
        return scons_pch.build_header(self, src, ctx)
    if not builder.build_tests:
        return None
    test_env = self.Clone()
    _add_phase_app_conf(test_env, ctx, "test")
    return scons_pch.build_header(test_env, src, ctx, test=True)


def _build_config_header(self, template, header, replacements, ctx):
    module_name = self['APP_MODULE_NAME']
    include_dir = os_path.join(builder.build_path, "generated", module_name)
    nodes = self.Substfile(
        os_path.join(include_dir, header),
        os_path.join(builder.build_modules_path, module_name, template),
        SUBST_DICT=replacements,
    )
    staged_root = builder.build_dev_path if _is_dev(self) else builder.build_path
    staged = self.InstallAs(os_path.join(staged_root, "include", header), nodes[0])
    if _is_dev(self):
        ctx.state.dev_resources.setdefault(module_name, []).extend(node.abspath for node in staged)
    ctx.state.config_header_dirs[module_name] = include_dir
    self.AppendUnique(CPPPATH=[include_dir])
    return nodes


def _build_cpp_modules_method(self, src, ctx, **kwargs):
    owner_module_name = self['APP_MODULE_NAME']
    if not builder.is_cpp_modules:
        raise RuntimeError(
            "C++ modules are not supported with compiler '{}' on this build target".format(
                builder.build_compiler
            )
        )
    local_kwargs = kwargs.copy()
    explicit_module_names = local_kwargs.pop('module_name', None)
    imports = scons_utils.as_list(local_kwargs.pop('imports', []))
    sources = scons_utils.as_list(src)
    backend = builder.cpp_modules_backend
    module_dir = self['APP_MODULE_DIR']

    if explicit_module_names is None:
        module_names = [
            build_cpp_modules.parse_module_name(
                build_cpp_modules.resolve_source_path(module_dir, s)
            )
            for s in sources
        ]
    else:
        module_names = scons_utils.as_list(explicit_module_names)

    if len(module_names) != len(sources):
        raise RuntimeError("module_name must match the number of C++ module sources")

    cppm_env = self.Clone()
    # Only enable on the clone used for compiling the module interface unit.
    # The parent env must NOT be mutated here: build_lib/build_test/build_demo
    # already call enable() themselves when cpp_modules= is passed, and mutating
    # self would inject -fmodules/-fmodule-mapper into every source registered
    # before this call (SCons is lazy: flags are evaluated at build time).
    scons_cpp_modules.enable(cppm_env, ctx)
    scons_pch.strip(cppm_env)

    bmi_dir = build_cpp_modules.get_bmi_dir(backend, builder.build_path, ctx.is_dry_run)
    imported_objects = scons_cpp_modules.resolve_nodes(imports, ctx) if imports else []
    objects = []

    if backend == 'gcc':
        objects = scons_utils.as_list(cppm_env.Object(sources, **local_kwargs))
        if imported_objects:
            cppm_env.Depends(objects, imported_objects)
    elif backend == 'clang':
        for source, module_name in zip(sources, module_names):
            source_env = cppm_env.Clone()
            bmi_path = build_cpp_modules.get_bmi_path(backend, builder.build_path, module_name, ctx.is_dry_run)
            source_env.AppendUnique(CXXFLAGS=[f'-fmodule-output={bmi_path}'])
            source_objects = scons_utils.as_list(source_env.Object(source, **local_kwargs))
            if imported_objects:
                source_env.Depends(source_objects, imported_objects)
            objects.extend(source_objects)
    else:
        raise RuntimeError("unsupported C++ modules backend '{}'".format(backend))

    exported = ctx.state.exported_bmis.setdefault(owner_module_name, [])
    for module_name, object_node in zip(module_names, objects):
        if module_name not in exported:
            exported.append(module_name)
        ctx.state.cpp_modules[module_name] = {
            'owner': owner_module_name,
            'compiler': builder.build_compiler,
            'bmi_dir': bmi_dir,
            'bmi_path': build_cpp_modules.get_bmi_path(
                backend, builder.build_path, module_name, ctx.is_dry_run
            ),
            'objects': [object_node],
        }

    if backend == 'gcc':
        build_cpp_modules.write_gcc_mapper(builder.build_path, ctx.state.cpp_modules, ctx.is_dry_run)

    ctx.state.add_targets(src)
    return objects


def _export_test(self, includes, resources, ctx):
    module_name = self['APP_MODULE_NAME']
    if includes:
        normalized = [
            scons_utils.normalize_module_relative_path(module_name, p) for p in includes
        ]
        store = ctx.state.exported_test_includes.setdefault(module_name, [])
        for path in normalized:
            if path not in store:
                store.append(path)
                _stage_test_headers(self, module_name, path, ctx)
    if resources and builder.build_tests:
        for path in resources:
            path = scons_utils.normalize_module_relative_path(module_name, path)
            dst = os_path.relpath(
                os_path.join(builder.build_export_path, module_name, path), builder.build_path
            )
            scons_utils.install_module_res_into_build(self, module_name, path, dst)


def _stage_test_headers(env, module_name, include, ctx):
    """Install the headers of an exported test dir under export/<module>/test-include, the
    root sbt consumers' tests include from. Each dir keeps its layout under that one root."""
    src_root = os_path.join(builder.build_modules_path, module_name, include)
    dest_root = os_path.join(builder.build_export_path, module_name, TEST_INCLUDE_DIR)
    staged = ctx.state.exported_test_headers.setdefault(module_name, {})
    for root, _dirs, files in os.walk(src_root):
        for fname in sorted(files):
            if not fname.endswith(TEST_HEADER_EXTENSIONS):
                continue
            rel = os_path.relpath(os_path.join(root, fname), src_root)
            if rel in staged:
                raise RuntimeError("module '{}' exports test header '{}' from both '{}' and '{}'".format(
                    module_name, rel, staged[rel], include))
            staged[rel] = include
            env.InstallAs(os_path.join(dest_root, rel), os_path.join(root, fname))


def _copy_into_build(self, src, dst, ctx):
    module_name = self['APP_MODULE_NAME']
    scons_utils.install_module_res_into_build(self, module_name, src, dst)


def _file_basename(self, path):
    return os_path.basename(os_path.splitext(str(path))[0])


def _git_clone(self, url, branch, dest, recursive, ctx):
    modname = self['APP_MODULE_NAME']
    if not os_path.isabs(dest):
        dest = os_path.join(builder.build_modules_path, modname, dest)
    ret = True
    if os_path.isdir(dest):
        logger.info("repository already cloned: {}".format(dest))
    else:
        logger.info("cloning repository: {} -> {}".format(url, dest))
        from subprocess import call as subprocess_call
        args = ['git', 'clone']
        if recursive:
            args.append("--recursive")
        args.extend(['--branch', branch, '--depth', '1', url, dest])
        if ctx.verbose:
            logger.info("git clone cmd: '{}'".format(" ".join(args)))
        if not ctx.is_dry_run:
            ret = subprocess_call(args) == 0
    if ret:
        ctx.state.cloned_git_repos.setdefault(modname, []).append(dest)
    return ret


def _replace_in_file(self, path, dic, ctx):
    module_name = self['APP_MODULE_NAME']
    if not os_path.isabs(path):
        path = os_path.join(builder.build_modules_path, module_name, path)
    logger.debug("replacing file: " + path)
    if not ctx.is_dry_run:
        scons_utils.fileinput_replace(path, dic)


def _replace_in_build(self, to_replace, replace_dic, ctx):
    module_name = self['APP_MODULE_NAME']
    files_to_replace = []
    for pattern in to_replace:
        ret = glob(os_path.join(builder.build_path, module_name, pattern), recursive=True)
        files_to_replace += ret if ret else [pattern]
    if ctx.verbose:
        logger.debug("replacing values in build files - {} files to replace".format(len(files_to_replace)))
    for path in files_to_replace:
        logger.debug("replacing file: " + path)
        if not ctx.is_dry_run:
            scons_utils.fileinput_replace(path, replace_dic)


def _create_module_env(self, ctx, **kwargs):
    return env_factory.create_module_env(self["APP_MODULE_CONF"], ctx, **kwargs)


def _pkg_config(self, config):
    return scons_utils.load_env_packages_config(self, config)


def _parse_config(self, config):
    return scons_utils.parse_config_command(self, config)


def _find_in_file(self, src, search_str, ctx):
    module_name = self['APP_MODULE_NAME']
    if not os_path.isabs(src):
        src = os_path.join(builder.build_modules_path, module_name, src)
    with open(src, 'r') as fd:
        for line in fd:
            if search_str in line:
                return True
    return False


def _filter_files(self, files_lst, filter_lst):
    return [f for f in files_lst if os_path.basename(str(f)) not in filter_lst]


###############################################################################
# Method registration
###############################################################################

def register_methods(base_env, ctx):
    """Attach all module build methods to *base_env*, capturing *ctx* via closure.

    After this call, every module's scons.py can access these methods on the
    *env* object exported to it via SConscript.
    """
    from sbt.core import utils as build_utils

    # --- Artefact builders ---

    def build_lib(self, src, name=None, static=None, **kwargs):
        return _build_lib(self, src, name, static, ctx, **kwargs)

    def build_bin(self, src, name=None, libs=[], android_dir=None, **kwargs):
        return _build_bin(self, src, name, libs, android_dir, ctx, **kwargs)

    def build_test(self, src, name=None, libs=[], **kwargs):
        return _build_test(self, src, name, libs, ctx, **kwargs)

    def build_bench(self, src, name=None, libs=[], **kwargs):
        return _build_bench(self, src, name, libs, ctx, **kwargs)

    def build_fuzz(self, src, name=None, libs=[], **kwargs):
        return _build_fuzz(self, src, name, libs, ctx, **kwargs)

    def build_demo(self, src, name, libs=[], android_dir=None, **kwargs):
        return _build_demo(self, src, name, libs, android_dir, ctx, **kwargs)

    def build_demos(self, srcs, **kwargs):
        return _build_demos(self, srcs, **kwargs)

    def build_cpp_modules(self, src, **kwargs):
        return _build_cpp_modules_method(self, src, ctx, **kwargs)

    def build_header(self, src, test=False):
        return _build_header(self, src, ctx, test=test)

    def build_config_header(self, template, header, replacements):
        return _build_config_header(self, template, header, replacements, ctx)

    def export_test(self, includes=[], resources=[]):
        return _export_test(self, includes, resources, ctx)

    # --- File / path helpers ---

    def copy_into_build(self, src, dst):
        return _copy_into_build(self, src, dst, ctx)

    def file_basename(self, path):
        return _file_basename(self, path)

    def git_clone(self, url, branch, dest, recursive=False):
        return _git_clone(self, url, branch, dest, recursive, ctx)

    def file_replace(self, path, dic):
        return _replace_in_file(self, path, dic, ctx)

    def build_replace(self, to_replace, replace_dic):
        return _replace_in_build(self, to_replace, replace_dic, ctx)

    # --- Environment introspection / creation ---

    def create_module_env(self, **kwargs):
        return _create_module_env(self, ctx, **kwargs)

    def pkg_config(self, config):
        return _pkg_config(self, config)

    def parse_config(self, config):
        return _parse_config(self, config)

    def find_in_file(self, src, search_str):
        return _find_in_file(self, src, search_str, ctx)

    def filter_files(self, files_lst, filter_lst):
        return _filter_files(self, files_lst, filter_lst)

    # --- Register all methods ---

    base_env.AddMethod(build_lib, "build_lib")
    base_env.AddMethod(build_bin, "build_bin")
    base_env.AddMethod(build_test, "build_test")
    base_env.AddMethod(build_bench, "build_bench")
    base_env.AddMethod(build_fuzz, "build_fuzz")
    base_env.AddMethod(build_demo, "build_demo")
    base_env.AddMethod(build_demos, "build_demos")
    base_env.AddMethod(build_cpp_modules, "build_cpp_modules")
    base_env.AddMethod(build_header, "build_header")
    base_env.AddMethod(build_config_header, "build_config_header")
    base_env.AddMethod(export_test, "export_test")
    base_env.AddMethod(copy_into_build, "copy_into_build")
    base_env.AddMethod(file_basename, "file_basename")
    base_env.AddMethod(git_clone, "git_clone")
    base_env.AddMethod(file_replace, "file_replace")
    base_env.AddMethod(build_replace, "build_replace")
    base_env.AddMethod(create_module_env, "create_module_env")
    base_env.AddMethod(pkg_config, "pkg_config")
    base_env.AddMethod(parse_config, "parse_config")
    base_env.AddMethod(find_in_file, "find_in_file")
    base_env.AddMethod(filter_files, "filter_files")

    # Delegates to build_utils
    base_env.AddMethod(lambda self, *a, **kw: build_utils.is_opt(*a, **kw), "is_opt")
    base_env.AddMethod(lambda self, *a, **kw: build_utils.get_opt(*a, **kw), "get_opt")

    # Simple env accessors
    base_env.AddMethod(lambda self: self['APP_MODULE_NAME'], "module_name")
    base_env.AddMethod(lambda self: self['APP_MODULE_FORMAT_NAME'], "module_format_name")
    base_env.AddMethod(lambda self: self['APP_MODULE_CONF'], "module_conf")
    base_env.AddMethod(lambda self: self['APP_MODULE_DIR'], "module_dir")
    base_env.AddMethod(lambda self: self['APP_MODULES_BUILD'], "modules_to_build")

    # Shared singletons exposed on the env for convenience
    base_env.AddMethod(lambda self: ctx.app, "app")
    base_env.AddMethod(lambda self: builder, "builder")
    base_env.AddMethod(lambda self: logger, "logger")
    base_env.AddMethod(lambda self: ctx.is_dry_run, "is_dry_run")
