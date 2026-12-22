"""
vcpkg dependency installer for SBT.

Resolves modules/extlibs, writes the vcpkg manifest, and dispatches
vcpkg install/list/tree commands.
Sub-modules handle triplet detection, cross-compilation, and manifest building.
"""

import sys
import os

# Ensure site_scons/ is on sys.path for `from sbt...` imports
_site_scons = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
if _site_scons not in sys.path:
    sys.path.insert(0, _site_scons)

from pprint import PrettyPrinter
pp = PrettyPrinter(indent=2)

from sbt.core import loader

from sbt.build import modules
from sbt.core import builder
from sbt.core import logger
from sbt.core import architectures
from sbt.core import utils

from sbt.vcpkg.triplets import detect_triplet
from sbt.vcpkg.cross import build_overlay_triplet_with_flags, generate_pkgconfig_wrapper
from sbt.vcpkg import cve as vcpkg_cve
from sbt.vcpkg import licenses as vcpkg_licenses
from sbt.vcpkg import sbom as vcpkg_sbom
from sbt.vcpkg.manifest import (
    build_vcpkg_manifest,
    write_vcpkg_manifest,
    build_cross_linux_foundation_manifest,
    _get_baseline,
)
from sbt.vcpkg.patches import generate_overlay_ports
from sbt.scripts import build_lock

app = loader.load_app()

# VCPKG_ROOT is the standard env var for sharing a vcpkg installation directory
vcpkg_dir_path = builder.vcpkg_path
vcpkg_bin_path = os.getenv("VCPKG_PATH", None)
if vcpkg_bin_path is None:
    vcpkg_bin_path = os.path.join(vcpkg_dir_path, "vcpkg")
    if builder.is_msys():
        vcpkg_bin_path += ".exe"

vcpkg_build_path = os.path.join(builder.build_path, "vcpkg")
vcpkg_build_manifest_path = os.path.join(vcpkg_build_path, "vcpkg.json")
lock_timeout = float(os.environ.get("SBT_LOCK_TIMEOUT") or 7200)

sbt_triplet_path = f"{builder.sbt_path}/vcpkg/triplets"

# Addon paths: project-specific additions live in addon/vcpkg/
sbt_vcpkg_addon_path = os.path.join(builder.build_root_path, "site_scons", "addon", "vcpkg")
sbt_vcpkg_addon_overlay_ports_path = os.path.join(sbt_vcpkg_addon_path, "overlay-ports")
addon_triplet_path = os.path.join(sbt_vcpkg_addon_path, "triplets")

gen_overlay_path = os.path.join(vcpkg_build_path, "gen-overlay-ports")

if builder.verify_args(app) == False or builder.verify_options() == False:
    exit(1)

modules_to_build = builder.get_modules()
modules_forced_to_build = builder.get_force_build_modules()

modules_lst = builder.get_modules_lst()
if modules_forced_to_build:
    if modules_forced_to_build == "all":
        modules_lst.extend(app.modules.keys())
    else:
        modules_lst.extend(builder.get_force_build_modules_lst())

build_platform = builder.build_platform
verbose = builder.build_verbose

if verbose:
    if modules_lst:
        logger.debug("getting libs from modules -> {}".format(modules_lst))
    if builder.build_tests:
        logger.debug("including test libs")
    if builder.build_demo:
        logger.debug("including demo libs")

skip_libs = list(getattr(app, "extlibs_skip", []))
skip_libs.extend(getattr(app, f"extlibs_skip_{build_platform}", []))

# with-system-packages=apt|pacman|apk|yum — skip all extlibs covered by that package manager
_with_sys_pkg = utils.get_opt("with-system-packages", "")
if _with_sys_pkg:
    _pkg_conf_name = "{}_packages".format(_with_sys_pkg)
    _pkg_conf = getattr(app, _pkg_conf_name, None)
    if _pkg_conf is None:
        logger.warning("with-system-packages: app has no '{}' configuration".format(_pkg_conf_name))
    else:
        skip_libs.extend(_pkg_conf.keys())
# vcpkg/manifest.py reads it to keep system-package libs out of the forced no-default-features set
app.extlibs_skip = skip_libs

extlibs = {}
build_modules = {}

if modules_to_build != "NONE":
    # Get modules configuration for this build
    try:
        build_modules = modules.build_modules_conf(app, specific_modules=modules_lst, programs=builder.build_programs)
    except RuntimeError as e:
        logger.error(str(e))
        exit(1)

    # Checking module availability on platforms
    deleted_modules = modules.check_platform(build_modules, build_platform)
    for mod in deleted_modules:
        logger.warning("module '{}' cannot compile on platform: {}".format(mod, build_platform))

    # exit if no modules to build after deleted
    if not build_modules:
        exit(0)

    if verbose:
        logger.debug("modules configuration: ")
        pp.pprint(build_modules)
        print()

    # get external libraries from modules, tests and demo
    extlibs.update(modules.get_modules_extlibs(app, build_modules, build_platform))

    if builder.build_tests and hasattr(app, "test_extlibs"):
        extlibs.update(modules.get_extlibs_versions(app, app.test_extlibs))

    if builder.build_benches and hasattr(app, "bench_extlibs"):
        extlibs.update(modules.get_extlibs_versions(app, app.bench_extlibs))

    if builder.build_demo and hasattr(app, "demo_extlibs"):
        extlibs.update(modules.get_extlibs_versions(app, app.demo_extlibs))

    # Remove specifically skipped libraries
    for skip_lib in skip_libs:
        if skip_lib in extlibs:
            logger.warning(f"skipping library {skip_lib}")
            del extlibs[skip_lib]

    if verbose:
        logger.debug("modules external libs:")
        pp.pprint(extlibs)
        print()


# Auto-detect vcpkg triplet
vcpkg_triplet = detect_triplet(vcpkg_bin_path, sbt_triplet_path, addon_triplet_path)


###############################################################################
# Helpers
###############################################################################

# Link-time library names that imply X11/Wayland headers are needed at build time.
# app.py can extend this set via `display_libs = {"custom-lib", ...}`
_DISPLAY_LIBS = {"glfw", "glfw3", "SDL3", "GL", "GLEW", "X11", "wayland-client"}
_DISPLAY_LIBS |= set(getattr(app, "display_libs", []))


def _needs_display_libs() -> bool:
    """
    Deduce whether X11/Wayland foundation packages are needed by inspecting
    the resolved modules' link libraries and environment variables.

    Returns True when:
      - Any module declares a display-related lib (glfw, SDL3, GL, X11, etc.)
        in its cross/native/platform-specific libs keys, OR
      - The x11=1 or wayland=1 environment flags are set (util clipboard/screenshot).
    """
    # Check env flags (util x11=1 / wayland=1)
    if os.getenv("x11") == "1" or os.getenv("wayland") == "1":
        return True

    # Inspect every resolved module's libs under all platform-qualified keys
    lib_keys = [
        "libs",
        "linux-libs",
        "linux-cross-libs",
        "linux-native-libs",
        "cross-libs",
        "native-libs",
    ]
    for _name, conf in build_modules.items():
        for key in lib_keys:
            if _DISPLAY_LIBS & set(conf.get(key, [])):
                return True
    return False


def _foundation_packages_installed() -> bool:
    """
    Check whether X11/Wayland foundation packages are already present in vcpkg_installed.
    We probe for libX11 (X11 core) and libwayland-client (Wayland core) as sentinels.
    """
    installed_lib = _vcpkg_installed_path("lib")
    for sentinel in ("libX11.so", "libwayland-client.so"):
        if not os.path.exists(os.path.join(installed_lib, sentinel)):
            return False
    return True


###############################################################################
# vcpkg commands
###############################################################################

def _check_vcpkg():
    if os.path.exists(vcpkg_bin_path) is False:
        logger.error(f"VCPKG path does not exist: {vcpkg_bin_path}")
        logger.error(f"deploy VCPKG with: make vcpkg deploy")
        raise RuntimeError("no VCPKG installed")
    _check_vcpkg_baseline()


def _git_vcpkg(*args):
    from subprocess import run as subprocess_run
    return subprocess_run(["git", "-C", vcpkg_dir_path, *args], capture_output=True, text=True)


def _check_vcpkg_baseline():
    """Versioning resolves the manifest builtin-baseline with git: a clone missing
    that commit (shallow clone, checkout far behind) dies mid-install with an
    obscure read-tree error — repair here or fail with the exact command."""
    if not os.path.exists(os.path.join(vcpkg_dir_path, ".git")):
        return
    baseline = _get_baseline(app)
    pinned = f"{baseline}^{{commit}}"
    if _git_vcpkg("cat-file", "-e", pinned).returncode == 0:
        return
    with build_lock.held(os.path.join(vcpkg_dir_path, ".sbt-vcpkg.lock"), lock_timeout):
        if _git_vcpkg("cat-file", "-e", pinned).returncode == 0:
            return
        logger.warning(f"vcpkg clone is missing the manifest baseline: {baseline}")
        shallow = _git_vcpkg("rev-parse", "--is-shallow-repository")
        repair = ["fetch", "--unshallow"] if shallow.stdout.strip() == "true" else ["fetch", "origin", baseline]
        fetch = _git_vcpkg(*repair)
        if _git_vcpkg("cat-file", "-e", pinned).returncode != 0:
            logger.error(f"cannot resolve vcpkg baseline {baseline}: {fetch.stderr.strip()}")
            logger.error(f"repair the clone with: git -C {vcpkg_dir_path} fetch --unshallow")
            raise RuntimeError("vcpkg baseline unreachable")


def _append_generated_overlay_ports(args):
    """Generate overlay ports from app.vcpkg_ports and append --overlay-ports."""
    try:
        gen = generate_overlay_ports(
            app,
            gen_overlay_path,
            vcpkg_dir_path,
            _get_baseline(app),
            sbt_vcpkg_addon_path,
            sbt_vcpkg_addon_overlay_ports_path,
            builder.build_compiler,
        )
    except RuntimeError:
        sys.exit(1)
    if gen:
        args.append(f"--overlay-ports={gen}")


def _vcpkg_installed_path(*parts):
    """Path inside vcpkg_installed/<triplet> for the current build triplet."""
    return os.path.join(vcpkg_build_path, "vcpkg_installed", vcpkg_triplet, *parts)


def _append_addon_overlays(args):
    """Append the addon overlay-triplets/ports and generated overlay ports shared by commands."""
    if os.path.isdir(addon_triplet_path):
        args.append(f"--overlay-triplets={addon_triplet_path}")
    if os.path.isdir(sbt_vcpkg_addon_overlay_ports_path):
        args.append(f"--overlay-ports={sbt_vcpkg_addon_overlay_ports_path}")
    _append_generated_overlay_ports(args)


def _execute_vcpkg_install():
    _check_vcpkg()

    from time import time
    start_time = time()

    logger.info("fetching external libraries for {}".format(app.name))

    copy_env = os.environ.copy()

    # Zig is a self-contained toolchain forced to musl. A chainload toolchain
    # bypasses vcpkg's flag-injection, so the per-arch `-target` cannot be passed
    # through CMAKE_*_FLAGS reliably. Pass it to the zig-cc/zig-cxx wrappers via
    # this env var instead; without it `zig cc` defaults to the native (glibc)
    # target and builds deps a musl-linked binary cannot load.
    if builder.build_compiler == "zig":
        zig_target = architectures.get_zig_target(builder.build_machine)
        if zig_target:
            copy_env["ZIG_TARGET"] = zig_target

    # filc-toolchain.cmake reads FILC_PATH to locate the compiler. Re-export it
    # from the resolved option so `make dep compiler=filc FILC_PATH=...` works
    # even when it was passed as an argument rather than an environment variable.
    if builder.build_compiler == "filc":
        copy_env["FILC_PATH"] = builder.get_filc_root()

    # Cross-linux: create a pkg-config wrapper that isolates from host .pc files
    if builder.is_cross_building() and builder.build_platform == "linux":
        overlay_dir = os.path.join(vcpkg_build_path, "overlay-triplets")
        wrapper_path = generate_pkgconfig_wrapper(
            overlay_dir, vcpkg_triplet, vcpkg_build_path, vcpkg_bin_path
        )
        copy_env["PKG_CONFIG"] = wrapper_path

    args = [
        vcpkg_bin_path,
        "install",
        f"--triplet={vcpkg_triplet}",
        "--allow-unsupported",
        # per-variant roots: vcpkg wipes buildtrees/<port>/src for every triplet, archives/ stays shared
        f"--x-buildtrees-root={os.path.join(vcpkg_build_path, 'buildtrees')}",
        f"--x-packages-root={os.path.join(vcpkg_build_path, 'packages')}",
        "--clean-buildtrees-after-build",
    ]

    # Inject extra compiler flags via an overlay triplet (if defined in app.py)
    overlay_flags_dir = build_overlay_triplet_with_flags(
        app, vcpkg_triplet, vcpkg_build_path, vcpkg_bin_path, sbt_triplet_path, addon_triplet_path
    )
    if overlay_flags_dir:
        args.append(f"--overlay-triplets={overlay_flags_dir}")

    args.append(f"--overlay-triplets={sbt_triplet_path}")
    _append_addon_overlays(args)

    # force recompilation
    # if builder.build_platform == "web":
    #     args.append("--no-binarycaching")

    copy_env["VCPKG_BINARY_SOURCES"] = "clear;default,readwrite"
    # Force vcpkg to use its own bundled cmake/ninja instead of the system ones.
    # The system cmake version is included in every port's ABI hash, so a pacman
    # upgrade of cmake invalidates the entire binary cache and triggers a full
    # rebuild across all architectures.
    copy_env["VCPKG_FORCE_DOWNLOADED_BINARIES"] = "1"

    if copy_env.get("VCPKG_DEFAULT_BINARY_CACHE", None) is None:
        vcpkg_archive_path = os.path.join(vcpkg_dir_path, "archives")
        copy_env["VCPKG_DEFAULT_BINARY_CACHE"] = vcpkg_archive_path
        if not os.path.isdir(vcpkg_archive_path):
            os.makedirs(vcpkg_archive_path)

    if builder.is_msys():
        args += ["--host-triplet=x64-mingw-dynamic"]

    if verbose:
        logger.debug(f"executing '{args}' in '{vcpkg_build_path}'")

    from subprocess import run as subprocess_run
    if not extlibs:
        # everything was covered by with-system-packages — nothing for vcpkg to do
        logger.info("no external libraries left to fetch with vcpkg")
        return 0
    number_of_seconds_per_lib = 1000
    # same triplet = same ports: the second fetch waits, then restores the first one's archives
    with build_lock.held(os.path.join(vcpkg_dir_path, f".sbt-vcpkg-{vcpkg_triplet}.lock"), lock_timeout):
        proc = subprocess_run(args, cwd=vcpkg_build_path, timeout=(number_of_seconds_per_lib * len(extlibs)), env=copy_env)

    logger.info("fetched in {:.3f} seconds".format(time() - start_time))

    return proc.returncode


def _execute_vcpkg_depend_info():
    _check_vcpkg()
    args = [vcpkg_bin_path, "depend-info"] + list(extlibs.keys())
    args += [
        f"--triplet={vcpkg_triplet}",
        f"--overlay-triplets={sbt_triplet_path}",
        "--format=tree",
        "--max-recurse=-1"
    ]
    _append_addon_overlays(args)
    if verbose:
        logger.debug(f"executing '{args}' in '{vcpkg_build_path}'")

    from subprocess import run as subprocess_run
    proc = subprocess_run(args, cwd=vcpkg_build_path)

    return proc.returncode


def _execute_vcpkg_list():
    _check_vcpkg()
    args = (
        vcpkg_bin_path,
        "list",
    )
    if verbose:
        logger.debug(f"executing '{args}' in '{vcpkg_build_path}'")

    from subprocess import run as subprocess_run
    proc = subprocess_run(args, cwd=vcpkg_build_path)

    return proc.returncode


def _execute_vcpkg_licenses():
    vcpkg_installed_path = os.path.join(vcpkg_build_path, "vcpkg_installed")
    if not os.path.isdir(vcpkg_installed_path):
        logger.error(f"vcpkg installed directory not found: {vcpkg_installed_path}")
        logger.error("run 'make dep' first")
        return 1

    vcpkg_ports_path = os.path.join(os.path.dirname(vcpkg_bin_path), "ports")
    output_path = os.path.join(builder.build_security_path, "licenses.json")

    port_licenses = vcpkg_licenses.collect_licenses(
        vcpkg_installed_path,
        vcpkg_triplet,
        (gen_overlay_path, sbt_vcpkg_addon_overlay_ports_path),
        vcpkg_ports_path,
    )
    vcpkg_licenses.dump_licenses(port_licenses, output_path)
    logger.info(f"licenses written to {output_path}")
    return 0


def _execute_vcpkg_sbom():
    vcpkg_installed_path = os.path.join(vcpkg_build_path, "vcpkg_installed")
    if not os.path.isdir(vcpkg_installed_path):
        logger.error(f"vcpkg installed directory not found: {vcpkg_installed_path}")
        logger.error("run 'make dep' first")
        return 1

    vcpkg_ports_path = os.path.join(os.path.dirname(vcpkg_bin_path), "ports")
    output_path = os.path.join(builder.build_security_path, "sbom.cdx.json")

    bom = vcpkg_sbom.build_sbom(
        app.name,
        app.version,
        vcpkg_installed_path,
        vcpkg_triplet,
        (gen_overlay_path, sbt_vcpkg_addon_overlay_ports_path),
        vcpkg_ports_path,
    )
    vcpkg_sbom.dump_sbom(bom, output_path)
    logger.info(f"sbom written to {output_path}")
    return 0


def _execute_vcpkg_cve():
    vcpkg_installed_path = os.path.join(vcpkg_build_path, "vcpkg_installed")
    if not os.path.isdir(vcpkg_installed_path):
        logger.error(f"vcpkg installed directory not found: {vcpkg_installed_path}")
        logger.error("run 'make dep' first")
        return 1

    vcpkg_ports_path = os.path.join(os.path.dirname(vcpkg_bin_path), "ports")
    output_path = os.path.join(builder.build_security_path, "cve.json")

    components = vcpkg_cve.build_report(
        vcpkg_sbom.read_installed_packages(vcpkg_installed_path, vcpkg_triplet),
        (gen_overlay_path, sbt_vcpkg_addon_overlay_ports_path),
        vcpkg_ports_path,
    )
    vcpkg_cve.print_report(components)
    vcpkg_cve.dump_report(components, output_path)
    logger.info(f"cve report written to {output_path}")

    failed = [component for component in components if "error" in component]
    for component in failed:
        logger.error(f"cve lookup failed for {component['name']}: {component['error']}")
    return 1 if failed else 0


def _link_to_extlibs():
    downloaded_path = _vcpkg_installed_path()
    if os.path.exists(downloaded_path):
        if os.path.islink(builder.build_extlib_path):
            os.unlink(builder.build_extlib_path)
        if os.path.isdir(builder.build_extlib_path):
            # extlib is a real directory (pre-populated by sbt_deps); add vcpkg artifacts as symlinks
            utils.link_tree(downloaded_path, builder.build_extlib_path)
            return
        if os.path.exists(builder.build_extlib_path):
            os.unlink(builder.build_extlib_path)
        builder.safe_symlink(downloaded_path, builder.build_extlib_path)


###############################################################################
# Cross-linux display foundation pre-install
###############################################################################

def _pre_install_display_foundation():
    """
    Cross-linux only: ensure X11/Wayland foundation packages are installed
    before the main vcpkg install.

    Ports like glfw3/sdl3 use cmake FindX11/FindWayland at configure time
    but don't declare vcpkg dependencies on them (they expect system packages).
    On cross builds there are no system X11/Wayland headers, so vcpkg must
    provide them. A two-phase install guarantees they exist before any port
    that needs them is configured.

    Phase 1 uses a reduced manifest (only X11/Wayland packages) so vcpkg
    installs them first. We skip it entirely when:
      - Not cross-building for linux
      - No resolved extlib actually needs display libs (no imgui/glfw3/sdl3)
    """
    if not (builder.is_cross_building() and builder.build_platform == "linux"):
        return

    if not _needs_display_libs():
        if verbose:
            logger.debug("cross-linux: no module needs X11/Wayland, skipping foundation install")
        return

    cross_extlibs = getattr(app, "vcpkg_cross_linux_extlibs", {})
    if not cross_extlibs:
        return

    logger.info("cross-linux phase 1: installing X11/Wayland foundation packages")
    foundation_manifest = build_cross_linux_foundation_manifest(app)
    write_vcpkg_manifest(vcpkg_build_manifest_path, foundation_manifest)
    return_code = _execute_vcpkg_install()
    if return_code != 0:
        logger.error("cross-linux phase 1 failed")
        sys.exit(return_code)
    # Rewrite the full manifest for phase 2
    logger.info("cross-linux phase 2: installing all packages")
    write_vcpkg_manifest(vcpkg_build_manifest_path, build_vcpkg_manifest(app, extlibs, needs_display_libs=True))


###############################################################################
# Entry points
###############################################################################

def _write_default_manifest():
    """Write the full vcpkg manifest, including display foundations when needed."""
    display = _needs_display_libs()
    write_vcpkg_manifest(vcpkg_build_manifest_path, build_vcpkg_manifest(app, extlibs, needs_display_libs=display))


def fetch():
    """Write manifest, pre-install display foundations if needed, then install all."""
    _write_default_manifest()
    _pre_install_display_foundation()
    return_code = _execute_vcpkg_install()
    if return_code == 0:
        _link_to_extlibs()
    sys.exit(return_code)


def list_packages():
    """Write manifest and list installed packages."""
    _write_default_manifest()
    _execute_vcpkg_list()


def depend_info():
    """Write manifest and show dependency tree."""
    _write_default_manifest()
    _execute_vcpkg_depend_info()


def licenses():
    """Show SPDX licenses for all installed vcpkg ports."""
    sys.exit(_execute_vcpkg_licenses())


def sbom():
    """Write a CycloneDX SBOM for all installed vcpkg ports."""
    sys.exit(_execute_vcpkg_sbom())


def cve():
    """Report published CVEs for all installed vcpkg ports."""
    sys.exit(_execute_vcpkg_cve())


if __name__ == "__main__":
    if "fetch" in sys.argv:
        fetch()
    elif "list" in sys.argv:
        list_packages()
    elif "tree" in sys.argv:
        depend_info()
    elif "licenses" in sys.argv:
        licenses()
    elif "sbom" in sys.argv:
        sbom()
    elif "cve" in sys.argv:
        cve()
