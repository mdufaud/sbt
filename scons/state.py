"""Mutable build state shared across all module builds.

A single BuildState instance is created at the start of the build and passed
through the BuildContext to every env method. It replaces the ~10 module-level
global dicts/lists that previously lived directly in sbt/scons.py.
"""

from sbt.core import logger


class BuildState:
    """Registry of everything produced or exported during a build session."""

    def __init__(self, verbose):
        self.verbose = verbose

        # Registered build artefacts per module
        self.generated_libs = {}
        self.generated_bins = {}
        self.generated_tests = {}
        self.generated_benches = {}
        self.generated_fuzzes = {}
        self.generated_demos = {}

        # Test infrastructure shared between modules
        self.exported_test_includes = {}
        self.config_header_dirs = {}       # module_name -> include dir holding its generated headers
        self.exported_test_headers = {}  # module_name -> {header path in test-include: exported dir}
        self.deferred_program_links = []   # (program env, program depends closure, static_libs)
        self.dev_resources = {}            # dev module name -> installed resource paths

        # C++20 module support
        self.exported_bmis = {}    # module_name -> list of BMI names exported by that module
        self.cpp_modules = {}      # cpp_module_name -> {owner, compiler, bmi_dir, bmi_path, objects}

        # Precompiled header support
        self.pch_backends = {}           # CXX command -> ('gcc' | 'clang', version) | None
        self.pch_headers = {}            # header module -> {"node", "flag", "tokens", "module"}
        self.pch_test_headers = {}       # header module -> same, for test binaries
        self.pch_unsupported_logged = False

        # Git repositories cloned during the build
        self.cloned_git_repos = {}

        # Object nodes keyed by module, used to assemble the combined library
        self.lib_objects = {}

        # All source file nodes touched during the build (used for progress bar)
        self.targets = set()

        self.module_times = {}     # module_name -> [first action start, last action end, a final target built]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def add_generated(self, gentype, registry, module_name, name, path):
        """Register a produced artefact in *registry* and log it if verbose."""
        registry.setdefault(module_name, []).append({"name": name, "path": path})
        if self.verbose:
            logger.debug(f"module '{module_name}' registered {gentype}: {path}")

    def add_targets(self, src):
        """Add *src* to the targets set, converting strings to SCons File nodes."""
        from SCons.Script import File
        if isinstance(src, str):
            self.targets.add(File(src))
        elif isinstance(src, list):
            self.targets.update(File(s) if isinstance(s, str) else s for s in src)
        else:
            self.targets.add(src)
