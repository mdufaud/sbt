###############################################################################
# Env
###############################################################################

import os
import re
import sys
from os import getenv

# semver.org 2.0.0
SEMVER = re.compile(
    r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
    r'(-(0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)(\.(0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*))*)?'
    r'(\+[0-9a-zA-Z-]+(\.[0-9a-zA-Z-]+)*)?'
)

def split_version(version):
    precedence, _, build = version.partition('+')
    numbers, _, prerelease = precedence.partition('-')
    return numbers, prerelease, build

def dedupe_keep_order(values):
    """Remove duplicates from *values* while preserving first-seen order."""
    return list(dict.fromkeys(values))

def dedupe_keep_last_order(values):
    """Remove duplicates from *values* while preserving the last occurrence of
    each entry: a static archive must follow every entry referencing it, and
    the last occurrence is its lowest-level consumer."""
    kept = []
    for value in reversed(values):
        if value not in kept:
            kept.append(value)
    kept.reverse()
    return kept

###############################################################################
# Filesystem
###############################################################################

def link_tree(src, dst):
    """Recursively create symlinks in dst for each file found under src."""
    if not os.path.isdir(src):
        return
    os.makedirs(dst, exist_ok=True)
    for entry in os.scandir(src):
        # Resolve to absolute real path to avoid chaining symlinks
        s = os.path.realpath(entry.path)
        d = os.path.join(dst, entry.name)
        if entry.is_dir(follow_symlinks=False):
            # a dir link left by an earlier run would receive the links inside its target
            if os.path.islink(d):
                os.unlink(d)
            link_tree(entry.path, d)
        else:
            if os.path.islink(d) or os.path.exists(d):
                os.unlink(d)
            os.symlink(s, d)

def get_opt(argname, default_val=""):
    """Read a build option: first non-empty `name=value` argv token, else the
    process environment (env.py variables, make's export of command-line
    vars). Whether a name is an option at all is core/options.py's concern."""
    prefix = argname + "="
    for arg in sys.argv:
        if arg.startswith(prefix):
            val = arg[len(prefix):]
            if len(val) > 0:
                return val
    return getenv(argname, "") or default_val

def is_opt(argname, default_val=""):
    ret = get_opt(argname, default_val)
    return ret == "1" or ret.lower() == "true"
