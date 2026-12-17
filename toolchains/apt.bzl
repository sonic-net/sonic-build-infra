"""The APT extension under a separate namespace for the packages named by version.

A root module may select its own lock for the rules_distroless namespace. The
compilers, sysroots and build tools this module names by version import this
module's lock here, so that root lock does not need to carry those versions.
"""

load("@rules_distroless//apt:extensions.bzl", _apt = "apt")

apt = _apt
