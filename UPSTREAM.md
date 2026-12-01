# Upstream project and source notes

This repository is a derivative work based on UBE Tailor by Desertravel:

- Upstream repository: https://github.com/YORICHIS/UBE-Tailor
- License: GNU General Public License v3 or later; see `LICENSE` and `CREDITS.md`.

This repository contains the complete current Python source for this fork, including the changes made for the Ultimate UBE Conversion Tool. The inherited modules are present as source files in this repository; the source is not supplied only as a patch.

## Bundled third-party component

The runnable release bundles PyNifly 30.2.0 and its NiflyDLL.dll. The PyNifly Python source files are included in the repository root. See CREDITS.md for license notices. PyNifly identifies the native Nifly library source at https://github.com/ousnius/nifly (GPL-3.0). See CREDITS.md for third-party notices and bundled runtime details.

The bundled Python runtime and compiled dependencies are excluded from this source repository; the full application release contains those runtime files and their license notices.
