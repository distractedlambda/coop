# Releases

A release is a GitHub release with `coop` and `coop-hardened` for each platform and the Rhombus
library's packages. The Racket package catalog (pkgs.racket-lang.org) serves every one of those
packages from the *latest* release's assets, so publishing a release updates them all. There
has been no release yet; until the first, the protocol may change freely.

## Versions

coop's version is in `project(coop VERSION ...)` in `CMakeLists.txt`, and `Info` reports it. It
is also the version of every Rhombus package, so it must be a valid Racket version:
`<major>.<minor>`, or `<major>.<minor>.<patch>`, where `<minor>` is at most 99 and `<patch>` is
from 1 to 999, without leading zeros or suffixes (`0.2`, `0.2.1`; not `0.2.0`, `0.100`, or
`0.2-rc1`). The package system treats a package whose version is invalid as having version
`0.0`, and rejects an invalid version in a dependency. `rhombus/coop-lib`, `rhombus/coop`, and
`rhombus/coop-hardened` each declare it in their `info.rkt`, and require it of the coop packages
they depend on (the package system only knows lower bounds, but those keep a newer library from
being installed with older executables). `scripts/set-version.sh <version>` sets it in all of
those places, and `scripts/ci/check-version.sh` (which CI runs) checks that they agree, and that
a release's tag is `v<version>`.

The package system decides whether a package has an update by its checksum, not its version;
the version matters only to those lower bounds. They work only if every release raises it, which
is why a release's tag must be `v<version>`: tags can't be reused, so a release can't go out with
the previous release's version by mistake.

## Packages

- `coop-lib` depends, with `#:platform`, on `coop-x86_64-linux`, `coop-aarch64-linux`, and
  `coop-aarch64-macosx` (platforms as `system-library-subpath` names them), each holding the
  `release` executable in a collection of the package's name. The optional `coop-hardened`
  package depends on `coop-hardened-<platform>` the same way.
- `scripts/racket-binary-package.sh` makes those (deps `base`; a license expression covering
  coop and the third-party code). They are zip archives (GitHub refuses files over 100 MB in
  git), and `raco pkg` keeps the executable bit when it unpacks them.
- Every package, `coop-lib` and `coop` included, is served from
  `releases/latest/download/<package>.zip`, so a release moves them all together.
- Because of the platform dependency, a development installation needs local builds installed
  as those packages before `coop-lib` is linked (`scripts/link-dev-coop.sh`); CI's
  `test-rhombus.sh` installs `coop-lib` with `--deps force` instead.
- License notices: `coop -licenses` prints coop's `LICENSE` and the texts in `licenses/` that
  apply to the build, embedded by CMake, so a bare executable carries the notices that its
  third-party licenses require of binary copies (see [`licenses/README.md`](../licenses/README.md)).

## Making a release

1. Set the new version with `scripts/set-version.sh <version>`. If the library now needs a
   newer Racket or Rhombus, see [below](#raising-the-minimum-racket-or-rhombus) first.
2. Commit, tag the commit `v<version>`, and push both. On the tag, CI runs as usual, and when
   every job but the macOS tests has passed, its `release` job creates a **draft** release with:
   - `coop-<arch>-<os>.tar.xz` and `coop-hardened-<arch>-<os>.tar.xz`, each holding just the
     executable, and their `-debug.tar.xz` counterparts (12 archives);
   - the Racket packages `coop-<platform>.zip` and `coop-hardened-<platform>.zip` (one per
     platform, holding the executable), and `coop-lib.zip`, `coop.zip`, and `coop-hardened.zip`,
     each with the `.CHECKSUM` file that the package system reads;
   - `coop-catalog-<name>.tar` (`<name>` is the tag without its `v`), a local catalog of all
     those packages with relative sources that works wherever it's unpacked (see its
     `README.txt`), for trying a release with one download; the job installs from it and runs
     the library's tests first;
   - `SHA256SUMS`.
3. Check that the run's `macos` job passed: the `release` job doesn't wait for it, since
   GitHub's macOS runners are often unavailable (see [`ci.md`](ci.md)), so the draft's macOS
   files may not have run anywhere yet. If the job never got a runner, re-run it. Check the draft
   too (e.g., download an archive and run `coop -licenses`, or install the packages from
   `coop-catalog-<name>.tar`), then publish it. Drafts (and prereleases) are invisible to
   `releases/latest`, so nothing changes for users before this.
4. The catalog notices the new assets when it next checks each package's source. Until it has
   checked a package, its recorded checksum is the previous release's, so installing that package
   fails with an "unexpected checksum" error (updates just find nothing new). To shorten that
   window, have the catalog check each package right away from its page on pkgs.racket-lang.org.

To redo a release, delete the draft (and the tag, if the commit changes) and push the tag again.

A tag `v<version>-<suffix>` (e.g., `v0.2-rc1`; the suffix is letters, digits, dots, and hyphens)
makes a draft **prerelease** of the same files instead. The catalog never sees a prerelease,
even once it is published, so its packages keep the plain `<version>` (which the final
`v<version>` release then shares) and the version needn't change between candidates.

## The first release

Register the nine packages on pkgs.racket-lang.org, each with the source
`https://github.com/distractedlambda/coop/releases/latest/download/<package>.zip`: `coop-lib`,
`coop`, `coop-hardened`, `coop-x86_64-linux`, `coop-aarch64-linux`, `coop-aarch64-macosx`,
`coop-hardened-x86_64-linux`, `coop-hardened-aarch64-linux`, and `coop-hardened-aarch64-macosx`.

## Raising the minimum Racket or Rhombus

`coop-lib` requires minimum versions of `base` (i.e., Racket) and `rhombus-lib`; keep them at
what CI tests against (the Rhombus release pinned in `scripts/ci/install-racket.sh`, and the
Racket version it is built on), and raise them together. An installation can't get a newer
`base` or `rhombus-lib` through `raco pkg` (each Rhombus or Racket release's own catalog pins
them), so a release with higher minimums can't be installed on the Racket versions it drops, and
`raco pkg update` there refuses it (leaving the installed packages alone).

So that those installations keep getting the last release that supports them, give each of the
nine packages a version exception on pkgs.racket-lang.org (the catalog's `versions` table, keyed
by Racket version; `raco pkg` sends its version with every lookup) for each dropped Racket
version, pointing at that release's fixed URL (`releases/download/v<old>/<package>.zip`) with
the checksum from its `.CHECKSUM` file. Add them before publishing the release that raises the
minimums, and keep them afterwards. Each Rhombus release is built on a Racket release of its own
(Rhombus 1.0 on Racket 9.2, 1.1 on 9.3), so keying by Racket version works; development builds of
Racket match no exception and get the latest release.

## Testing before publishing

- Every CI run builds and tests the packages (the `packages` jobs, and the `macos` job for
  macOS's; see [`ci.md`](ci.md)).
- `scripts/ci/racket-packages.sh --catalog <dir>` writes such a catalog anywhere, for trying
  packages by hand with `raco pkg install --catalog file://<dir>/ coop-lib` (use a scratch
  `PLTUSERHOME`).
- A draft's `coop-catalog-<name>.tar` does the same for every platform at once:
  `raco pkg install --catalog "file://$PWD/" --auto coop-lib` in the unpacked directory.
  `scripts/ci/catalog-archive.sh <tag> <dir>` makes one from a directory of packages (e.g.,
  this machine's, from `racket-packages.sh`, for trying them elsewhere).
- To rehearse what the catalog does across releases, serve fake releases and a catalog over HTTP:
  catalog entries are files `pkg/<name>` holding a hash table with `source`, `checksum`, and
  optionally `versions`, and a server that redirects `releases/latest/download/<file>` to a
  release's directory stands in for GitHub. (The catalog's URL must end in `/`.)
- A prerelease tag (e.g., `v<version>-test`, with the current version) exercises the `release`
  job without changing the version; delete the draft and the tag afterwards.
