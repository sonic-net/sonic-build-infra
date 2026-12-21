"""Build execution tools that run with a declared Trixie runtime for Trixie."""

# Build tools started with the Trixie loader and libraries must be built for
# Trixie. On a Trixie execution platform this changes nothing. On an older
# build host, such as x86_64_bookworm or @platforms//host as the execution
# platform, it selects the Trixie platform for the host CPU. The tool still runs
# on the build host, through its launcher.
_TRIXIE = {
    "aarch64": Label("//platforms:aarch64_trixie"),
    "x86_64": Label("//platforms:x86_64_trixie"),
}
_KEEP = [str(label) for label in _TRIXIE.values()]
_CPU = {"aarch64": "aarch64", "arm64": "aarch64", "k8": "x86_64", "x86_64": "x86_64"}

def _trixie_runtime_impl(settings, _attr):
    platforms = settings["//command_line_option:platforms"]
    if len(platforms) == 1 and str(platforms[0]) in _KEEP:
        return {"//command_line_option:platforms": platforms}

    # Used on execution-configuration edges, where --cpu is the host CPU.
    cpu = settings["//command_line_option:cpu"]
    if cpu not in _CPU:
        fail("No Trixie runtime platform for host CPU " + cpu)
    return {"//command_line_option:platforms": [_TRIXIE[_CPU[cpu]]]}

trixie_runtime_transition = transition(
    implementation = _trixie_runtime_impl,
    inputs = ["//command_line_option:platforms", "//command_line_option:cpu"],
    outputs = ["//command_line_option:platforms"],
)

def _trixie_runtime_binary_impl(ctx):
    default = ctx.attr.actual[0][DefaultInfo]
    return [DefaultInfo(files = default.files, default_runfiles = default.default_runfiles)]

trixie_runtime_binary = rule(
    implementation = _trixie_runtime_binary_impl,
    attrs = {"actual": attr.label(mandatory = True, allow_single_file = True, cfg = trixie_runtime_transition)},
    doc = """Forward a binary built for Trixie, for a launcher that starts it with the Trixie runtime.

    Use it on an execution-configuration edge, such as build_tool's binary or a
    genrule tool. The forwarded file keeps its path, so a Trixie execution
    platform sees no change.""",
)
