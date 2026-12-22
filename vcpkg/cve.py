"""Published CVEs of the vcpkg ports installed by SBT, from the OSV database."""

import json
import math
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from sbt.vcpkg.patches import find_source_path_call

_OSV_URL = "https://api.osv.dev/v1"
_DEBIAN_RELEASE = "Debian:14"
_DEBIAN_NAMES = {"libusb": "libusb-1.0", "libuv": "libuv1", "liblzma": "xz-utils"}
_SEVERITIES = ("unknown", "none", "low", "medium", "high", "critical")
_REQUEST_ERRORS = (OSError, subprocess.SubprocessError, RuntimeError, ValueError)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    # curl and not urllib: urllib waits for the IPv6 timeout on hosts with broken IPv6
    return subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=200, check=False, env=env)


def _osv(path: str, payload: dict | None = None) -> dict | None:
    cmd = ["curl", "-sSf", "--retry", "2", "--max-time", "60", "-w", "\n%{http_code}"]
    if payload is not None:
        cmd += ["-d", json.dumps(payload)]
    proc = _run([*cmd, f"{_OSV_URL}/{path}"])
    body, _, status = proc.stdout.rpartition("\n")
    if payload is None and status == "404":
        return None
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"curl exited with {proc.returncode}")
    return json.loads(body)


def _query(payload: dict) -> list[dict]:
    vulns = []
    while True:
        answer = _osv("query", payload)
        vulns += answer.get("vulns", [])
        token = answer.get("next_page_token")
        if not token:
            return vulns
        payload = {**payload, "page_token": token}


def port_repository(name: str, overlay_ports_path: tuple[str, ...], vcpkg_ports_path: str) -> str | None:
    for ports_path in (*overlay_ports_path, vcpkg_ports_path):
        portfile = os.path.join(ports_path, name, "portfile.cmake")
        if os.path.isfile(portfile):
            break
    else:
        return None
    with open(portfile, encoding="utf-8") as f:
        text = f.read()
    call = find_source_path_call(text)
    if call is None:
        return None
    open_idx, close_idx = call
    args = dict(re.findall(r'\b(REPO|GITLAB_URL)\s+"?([^\s")]+)', text[open_idx:close_idx]))
    repo = args.get("REPO")
    if not repo or "$" in repo:
        return None
    function = text[:open_idx].rstrip()
    if function.endswith("vcpkg_from_github"):
        return f"https://github.com/{repo}"
    if function.endswith("vcpkg_from_gitlab"):
        return f"{args.get('GITLAB_URL', 'https://gitlab.com').rstrip('/')}/{repo}"
    return None


def tag_commit(ls_remote: str, version: str) -> str | None:
    # a digit before the version, even past a separator, is the tag of another version
    pattern = re.compile(r"(?<!\d)(?<!\d[._])" + re.escape(version).replace(r"\.", "[._]") + "$")
    commits = {}
    for line in ls_remote.splitlines():
        sha, _, ref = line.partition("\trefs/tags/")
        tag = ref.removesuffix("^{}")
        if pattern.search(tag) and (tag not in commits or ref != tag):
            commits[tag] = sha
    return commits[min(commits, key=lambda tag: (len(tag), tag))] if commits else None


def _ls_remote(repository: str) -> str:
    proc = _run(["git", "ls-remote", "--tags", repository])
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git exited with {proc.returncode}")
    return proc.stdout


def _cvss3_score(vector: str) -> float:
    metrics = dict(part.split(":", 1) for part in vector.split("/"))
    changed = metrics["S"] == "C"
    cia = {"H": 0.56, "L": 0.22, "N": 0.0}
    iss = 1 - (1 - cia[metrics["C"]]) * (1 - cia[metrics["I"]]) * (1 - cia[metrics["A"]])
    impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if changed else 6.42 * iss
    if impact <= 0:
        return 0.0
    privileges = {"N": 0.85, "L": 0.68 if changed else 0.62, "H": 0.5 if changed else 0.27}
    exploitability = (
        8.22
        * {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}[metrics["AV"]]
        * {"L": 0.77, "H": 0.44}[metrics["AC"]]
        * privileges[metrics["PR"]]
        * {"N": 0.85, "R": 0.62}[metrics["UI"]]
    )
    score = min((1.08 if changed else 1) * (impact + exploitability), 10)
    return math.ceil(round(score * 10, 4)) / 10


def severity(record: dict) -> str:
    for entry in record.get("severity", []):
        if entry["type"] == "CVSS_V3":
            score = _cvss3_score(entry["score"])
            bounds = ((9, "critical"), (7, "high"), (4, "medium"), (0.1, "low"), (0, "none"))
            return next(level for bound, level in bounds if score >= bound)
    label = str(record.get("database_specific", {}).get("severity", "")).lower()
    label = {"moderate": "medium"}.get(label, label)
    return label if label in _SEVERITIES else "unknown"


def _version_key(version: str) -> tuple[list[int], str]:
    # the letter orders openssl 1.1.1f before 1.1.1g
    numbers, letter = re.match(r"(?:\d+:)?((?:\d+(?:\.\d+)*)?)([a-z]?)", version).groups()
    key = [int(number) for number in numbers.split(".") if number]
    while key and key[-1] == 0:
        key.pop()
    return key, letter


def _fixed_in_debian(record: dict, package: dict, version: str) -> bool:
    fixed = [
        event["fixed"]
        for affected in record["affected"]
        if affected["package"]["name"] == package["name"] and affected["package"]["ecosystem"] == package["ecosystem"]
        for version_range in affected.get("ranges", [])
        for event in version_range["events"]
        if "fixed" in event
    ]
    return bool(fixed) and all(_version_key(f) <= _version_key(version) for f in fixed)


def _cve_id(record: dict) -> str:
    names = (record["id"], *record.get("aliases", []), *record.get("upstream", []))
    return next((name for name in names if name.startswith("CVE-")), record["id"])


def _lookup(name: str, version: str, overlay_ports_path: tuple[str, ...], vcpkg_ports_path: str) -> dict:
    repository = port_repository(name, overlay_ports_path, vcpkg_ports_path)
    commit = tag_commit(_ls_remote(repository), version) if repository else None
    exact = {_cve_id(record): severity(record) for record in _query({"commit": commit})} if commit else {}

    package = {"name": _DEBIAN_NAMES.get(name, name), "ecosystem": _DEBIAN_RELEASE}
    records = _query({"version": version, "package": package})
    for record in records:
        if exact.get(_cve_id(record)) == "unknown":
            exact[_cve_id(record)] = severity(record)
    return {
        "repository": repository if commit else None,
        "exact": exact,
        "debian": [r for r in records if _cve_id(r) not in exact and not _fixed_in_debian(r, package, version)],
        # an empty answer means "no CVE" only for a package Debian tracks
        "in_debian": bool(records or (not commit and _osv("query", {"package": package}).get("vulns"))),
    }


def _same_repository(record: dict | None, repository: str) -> bool:
    def normalize(url):
        return url.lower().rstrip("/").removesuffix(".git")

    return any(
        version_range["type"] == "GIT" and normalize(version_range.get("repo", "")) == normalize(repository)
        for affected in (record or {}).get("affected", [])
        for version_range in affected.get("ranges", [])
    )


def _component(name: str, version: str, lookup: dict | Exception, upstream: dict) -> dict:
    component = {"name": name, "version": version, "count": None, "severity": None, "source": "none", "ids": []}
    if isinstance(lookup, Exception):
        return {**component, "error": str(lookup)}
    repository = lookup["repository"]
    found = dict(lookup["exact"])
    debian = {}
    for record in lookup["debian"]:
        if repository:
            answer = upstream[_cve_id(record)]
            if isinstance(answer, Exception):
                return {**component, "error": str(answer)}
            if _same_repository(answer, repository):
                continue
        debian[record["id"]] = severity(record)
    if not repository and not lookup["in_debian"]:
        return component
    found.update(debian)
    if repository:
        source = "exact+debian" if debian else "exact"
    else:
        source = "debian"
    return {
        **component,
        "count": len(found),
        "severity": max(found.values(), key=_SEVERITIES.index, default=None),
        "source": source,
        "ids": sorted(found),
    }


def _attempt(function, *args):
    try:
        return function(*args)
    except _REQUEST_ERRORS as error:
        return error


def build_report(packages: dict[str, str], overlay_ports_path: tuple[str, ...], vcpkg_ports_path: str) -> list[dict]:
    ports = sorted(packages.items())
    with ThreadPoolExecutor(max_workers=16) as pool:
        lookups = list(pool.map(lambda p: _attempt(_lookup, *p, overlay_ports_path, vcpkg_ports_path), ports))
        cves = sorted({
            _cve_id(record)
            for lookup in lookups
            if not isinstance(lookup, Exception) and lookup["repository"]
            for record in lookup["debian"]
        })
        upstream = dict(zip(cves, pool.map(lambda cve: _attempt(_osv, f"vulns/{cve}"), cves)))
    return [_component(*port, lookup, upstream) for port, lookup in zip(ports, lookups)]


def print_report(components: list[dict]) -> None:
    rows = [("component", "version", "cve", "severity", "source", "ids")]
    for component in components:
        unknown = component["count"] is None
        rows.append((
            component["name"],
            component["version"],
            "?" if unknown else str(component["count"]),
            "?" if unknown else component["severity"] or "-",
            component["source"],
            " ".join(component["ids"]),
        ))
    widths = [max(map(len, column)) for column in zip(*rows)][:-1]
    for row in rows:
        print("  ".join([*(cell.ljust(width) for cell, width in zip(row, widths)), row[-1]]).rstrip())


def dump_report(components: list[dict], output_path: str) -> None:
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump({"components": components}, f, indent=2)
        f.write("\n")
