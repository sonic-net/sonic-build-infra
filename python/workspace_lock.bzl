"""Pinned uv for workspace lock operations."""

_DEFAULT_PIN = {
    "version": "0.13.13",
    "sha256": {
        "aarch64-unknown-linux-gnu": "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e",
        "x86_64-unknown-linux-gnu": "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9",
    },
}

def _root_pin_path(ctx):
    path = ctx.attr.root_pin
    if any([part in ["", ".", ".."] for part in path.split("/")]):
        fail("the uv pin must be a path relative to the Bazel workspace root")
    return ctx.workspace_root.get_child(path)

def _uv_impl(ctx):
    config = json.decode(ctx.read(_root_pin_path(ctx))) if ctx.attr.root_pin else _DEFAULT_PIN
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(ctx.os.arch, ctx.os.arch)
    platform = arch + "-unknown-linux-gnu"
    if ctx.os.name != "linux" or platform not in config["sha256"]:
        fail("No pinned uv archive for execution host {} {}".format(ctx.os.name, ctx.os.arch))

    version = config["version"]
    archive = "uv-" + platform
    ctx.download_and_extract(
        url = "https://github.com/astral-sh/uv/releases/download/{}/{}.tar.gz".format(version, archive),
        sha256 = config["sha256"][platform],
        stripPrefix = archive,
    )
    ctx.file("version", version + "\n", executable = False)
    ctx.file("BUILD.bazel", 'exports_files(["uv", "version"])\n', executable = False)

_uv_repository = repository_rule(
    implementation = _uv_impl,
    attrs = {
        "root_pin": attr.string(),
    },
)

def _workspace_uv_impl(ctx):
    pins = [
        tag.pin
        for mod in ctx.modules
        if mod.is_root
        for tag in mod.tags.configure
    ]
    if len(pins) > 1:
        fail("the build root may select only one workspace uv pin")
    _uv_repository(name = "sonic_workspace_uv", root_pin = pins[0] if pins else "")
    return ctx.extension_metadata(reproducible = True)

workspace_uv = module_extension(
    implementation = _workspace_uv_impl,
    tag_classes = {
        "configure": tag_class(attrs = {"pin": attr.string(mandatory = True)}),
    },
)
