# Wheel installation and runtime locks

`wheel_layer` installs source-owner and pinned external wheels with PyPA installer.
It preserves wheel metadata, resources and entry points, and emits one reproducible
TAR as `DefaultInfo`. It does not resolve dependencies or run package code.

The rule also emits `PythonRuntimeInfo` and the `metadata`/`runtime_tars` output
groups. Each selected wheel supplies its own runtime JSON from the exact METADATA
and WHEEL files installed in that TAR. Records retain distribution, version,
Requires-Python, Requires-Dist including markers, declared extras, wheel tags and
the SHA256 of the wheel and its METADATA. Filename name/version/tags must agree
with the wheel metadata; PyPA installer checks the complete RECORD before install.
The owning wheel label becomes the producer identity in a runtime plan.

```starlark
load("@sonic_build_infra//python:wheel_layer.bzl", "wheel_layer")
load("@sonic_build_infra//python:runtime_lock.bzl", "python_runtime_plan", "checked_python_runtime")
load("@image_pip//:requirements.bzl", "all_whl_requirements")

wheel_layer(
    name = "owner_python",
    wheels = ["@service//:service_wheel", "@common//:common_wheel"],
    site_packages = "/usr/local/lib/python3.13/dist-packages",
)
python_runtime_plan(
    name = "runtime_plan",
    packages = [":owner_python"],
    roots = ["service[metrics]"],
    source_distributions = ["service", "common"],
    site_packages = ["/usr/local/lib/python3.13/dist-packages"],
    python_version = "3.13",
    python_platform = "x86_64-unknown-linux-gnu",
    uv_version = "0.12.18",
)
wheel_layer(
    name = "external_python",
    wheels = all_whl_requirements,
    site_packages = "/usr/local/lib/python3.13/dist-packages",
)
checked_python_runtime(
    name = "runtime",
    plan = ":runtime_plan",
    requirements = "requirements.in",
    lock = "requirements_lock.txt",
    inputs = "lock-inputs.json",
    sources = [":owner_python"],
    third_party = [":external_python"],
    update_command = "tools/update-image-python-lock",
)
```

Use actual package names, owner update command and target paths. Generate the
reviewed requirements, lock and input record with the existing `runtime_lock`
updater, then install only `:runtime` into the image. Keep owner and external
wheels in separate layers: the checker verifies the complete source set and
external locked set separately and rejects duplicates or substitutions. Installed
metadata must match the source plan; missing transitives and stale locks fail.
The exact selected owner wheel identity participates in the plan digest, so a
changed wheel requires a reviewed lock-input update even when dependencies stay
unchanged. Ordinary builds never resolve dependencies or rewrite locks.

### A lock another tool generates

When the consumer keeps the lock itself, for example a `uv pip compile --universal`
lock it regenerates and checks against its own sources, omit `requirements` and
`inputs`. The lock must carry SHA256 hashes (`--generate-hashes`), as `pip.parse`
requires:

```starlark
checked_python_runtime(
    name = "runtime",
    plan = ":runtime_plan",
    lock = "//python:requirements_lock.txt",
    sources = [":owner_python"],
    third_party = [":external_python"],
    update_command = "the consumer's lock update command",
)
```

The check reads only the lock lines whose markers apply to the plan's target, as
pip and `pip.parse` do. Every request from the roots and the source closure must
be locked at a version that satisfies it, so the check fails when a root or a
source's Requires-Dist moves past the lock. The lock may name a distribution the
plan builds from source only at that source's version; it is then expected from
the source layer, not the third-party layer. A consumer that installs
`all_whl_requirements` from the same lock must leave the names it builds from
source out of `third_party`; the installation check fails otherwise. The
third-party payloads, new and inherited together, must install exactly the
lock's lines for the target, so each image checks against a lock of its own
closure; one lock cannot serve images that each install a subset of it. The
installation check also verifies the third-party packages' own requirements from
their installed metadata; `check --external-lock` without `--verify-installation`
checks only the plan's requests.

`runtime_lock` never resolves or writes this lock, and nothing here checks that it
matches the consumer's sources: that is the consumer's own lock check. The plan's
`constraints` belong in that lock's own sources and are rejected here; its index
and `uv_version` settings are not used. When the lock's markers test
`python_full_version`, give `python_version` with the patch release the image
runs (for example `3.13.5`); the check fails on `3.13`, which would read as
`3.13.0` and could pick the wrong side of a split.

Optional `runtime_deps` collects other source `PythonRuntimeInfo` providers without
installing their files in this layer. The provider contains the transitive TARs
and metadata; this target's `DefaultInfo` remains its own TAR. Inherited image
payloads can use `checked_python_runtime`'s `inherited_sources` and
`inherited_third_party` arguments once the consumer verifies those exact artifacts
are installed in the parent. Wheel tag consistency is not proof of target ABI or
runtime compatibility; those remain installed-image acceptance checks.

Provider package structs expose `producer`, `tar`, `metadata` and, for wheels,
`wheel`. Distribution and version are execution-time facts in the JSON; do not
assume static `distribution`/`version` fields for wheel producers. Existing direct
source producers retain their previous fields and can coexist in collectors.
