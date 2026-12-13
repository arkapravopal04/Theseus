# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org)

## What is signed

Only `Theseus-Setup.exe`, the Windows installer attached to each
[GitHub release](https://github.com/arkapravopal04/Theseus/releases). It is built from this
repository's source by the [release workflow](.github/workflows/release.yml) on GitHub Actions,
never on a personal machine.

The installer downloads theseus and its dependencies from PyPI when it runs. Those upstream
packages (for example the OpenCascade and VTK libraries) are not signed by this project; they come
from their own maintainers.

## Team roles

theseus has one maintainer, [arkapravopal04](https://github.com/arkapravopal04), who holds all
three roles:

- Committers: arkapravopal04.
- Reviewers: arkapravopal04. Changes from anyone else arrive as pull requests and are reviewed
  before they are merged.
- Approvers: arkapravopal04. Every release is approved by hand before it is signed.

All team members use multi-factor authentication on GitHub and SignPath.

## Privacy policy

This program will not transfer any information to other networked systems unless specifically
requested by the user or the person installing or operating it.

In detail:

- Comparing files, the reports and the 3D views all work offline. Your CAD files never leave your
  computer.
- The installer contacts PyPI and GitHub to download theseus and the tools it needs, and does
  nothing else on the network.
- The GitHub pull-request report runs only if you add it (`theseus setup github`), in GitHub
  Actions on your own repository.
- If you connect an AI app (Claude, Cursor, VS Code, …), what theseus answers becomes part of
  your conversation with that app, so its own privacy terms cover it. The installer connects them
  only if you leave that box ticked, and uninstalling puts their settings back.

See also the [Privacy section of the README](README.md#privacy).
