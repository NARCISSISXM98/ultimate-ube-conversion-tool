# Ultimate UBE Conversion Tool

**vanilla / SOS / SAM / HIMBO -> UBE male, all in one** · version 0.4.0-beta · all in one · includes UBE Tailor 0.9.5-beta's fixes

Your male armor - **HIMBO, vanilla, SOS or SAM** - made for the **UBE 2.0 male body**. Armor that has no HIMBO
BodySlide project gets a real one first (stage 1: vanilla / SOS / SAM -> HIMBO, built to the armor's own path so
HIMBO NPCs wear it too), and is then converted to UBE from it in the same run (stage 2). Female outfits: use UBE Tailor's
all-in-one fork (vanilla -> CBBE 3BA -> UBE female), which shares this stage-1 code. UBE Male Tailor turns HIMBO armor into real UBE BodySlide
projects built on UBE's male sets (`UBE SE 2.0 Release Body Male`, hands, feet): the armor is fitted to **your UBE
male preset**, gets every UBE male slider and UBE's bone weights, and is pushed out of that body at weight 0 and 100
so nothing clips. Plus one small plugin, `UBE Male Tailor.esp`, so male UBE characters wear the converted meshes.

## How the fit works
There is no official "HIMBO to UBE" conversion reference, and UBE's male sets share UBE's base shape - the male body
comes from sliders (UBE's own, or e.g. [LDD] Male Shape Shifters). So the Tailor makes the reference itself: HIMBO's
base body is fitted onto the UBE male body **at your preset** and then expressed on UBE's base shape. Armor carried
that way lands exactly on the male body once BodySlide applies your preset. That is why **converting needs your UBE
male preset**, and why the Health check offers a re-convert when you change it.

Each armor is read from its own **HIMBO BodySlide project at zero sliders** when it has one (the mesh in your game is
built at your HIMBO preset, which would bake that preset in); otherwise from the game mesh.

## Stage 1: armor without HIMBO
- HIMBO's own conversion references (`Convert: Vanilla to HIMBO`, plus SOS / SAM ones when installed) are tried
  against each armor's own body; the closest one is used. No `Convert: Vanilla to ...` installed: the game's untouched
  vanilla body (from `Skyrim - Meshes0.bsa`) is fitted onto HIMBO instead. Armor already HIMBO-shaped is used as is.
- Follows the HIMBO refit guide: converts from the `_0` mesh, reads each shape through its skin transform (no
  floating meshes), pushes armor out of its old body before conforming, and gives robes / dresses / cloaks the
  sliders of `Refit: HIMBO Dress A` / `Dress B` / `Cloak` (when installed) instead of the plain body's.
- Result: a HIMBO project in group **HIMBO Auto Conversions**, building to the armor's own mesh path, with all HIMBO
  sliders and weights. Stage 2 reads its zero-slider shape, exactly like an armor that came with a HIMBO project.

## What it does
- Finds every male armor model (MOD2) in your load order that UBE races can wear, and shows what is converted.
- Converts whole sets together into BodySlide projects in the group **UBE Male Auto Conversions**: UBE male body,
  feet and hands added, the old HIMBO body hidden, all UBE male sliders, anti-clip at your preset.
- Keeps HDT-SMP physics working, and the built meshes follow OBody / RaceMenu morphs.
- Builds `UBE Male Tailor.esp`: UBE copies of the armor addons whose **male model** points at
  `meshes\!UBEM\...` once BodySlide has built it (no invisible pieces). The female model is never touched.
- Works next to the original UBE Tailor: its `UBE Tailor.esp` (female conversions) is overridden, never edited -
  keep `UBE Male Tailor.esp` loading after it (the Health check watches this).
- Grades each piece at your preset (fit A / B / C, and how it follows the body moving). Health check with Fix all.

## You need
| | |
|---|---|
| [UBE 2.0](https://www.nexusmods.com/skyrimspecialedition/mods/92989) | with `UBE_AllRace.esp` enabled; its male BodySlide sets are read from your mods |
| HIMBO (Kreiste) with its BodySlide files | the HIMBO armor is read against HIMBO's base body (`Refit: HIMBO Vanilla`) |
| a UBE male preset | e.g. on `UBE SE 2.0 Release Body Male` with [[LDD] Male Shape Shifters](https://www.nexusmods.com/skyrimspecialedition/mods/164074) imported (its guide shows how), saved as a preset |
| [BodySlide and Outfit Studio](https://www.nexusmods.com/skyrimspecialedition/mods/201) | to build the converted armor |
| optional: RaceMenu, OBody NG | body morphs / presets in game |

Python, numpy, scipy and PyNifly come with the full download. It never downloads anything by itself.

## Use
1. Start `Ultimate UBE Conversion Tool.bat` and pick a pipeline (male armor, or female outfits - the female AIO is in the
   `female` folder of this package), or start `UBE Male Tailor.bat` for male armor directly, pick your MO2 folder, install anything the Requirements screen shows missing.
2. Pick your **UBE male preset** (top right).
3. Tick HIMBO armor, press **Convert selected**.
4. Close MO2 (or start the Tailor from MO2) and press **Scan**: it enables `UBE Male Tailor Output` and ticks
   `UBE Male Tailor.esp` at the end of your load order.
5. BodySlide: group **HIMBO Auto Conversions** (if the log says HIMBO versions were made), your HIMBO preset
   (`-Zeroed Sliders-` with OBody), *Build Morphs*, **Batch Build**. Then group **UBE Male Auto Conversions**, your
   UBE male preset (`-Zeroed Sliders-` with OBody), *Build Morphs*, **Batch Build**. The order does not matter.
6. Press **Scan** again: every built piece now uses its UBE mesh. Play.

Settings (`%LOCALAPPDATA%\UBE Male Tailor\settings.json`): `ube_male_sets` (list of set names) if your UBE male sets
are named differently; `refit_template` to read the armor against another HIMBO body variant; `himbo_preset` to
anti-clip the HIMBO versions at a preset too.

## Not supported yet
Single-weight meshes, Skyrim LE meshes, armor for non-UBE races (HIMBO keeps working there - this only adds UBE
versions).

## Credits and license
Based on **UBE Tailor** by Desertravel; GNU GPL v3 or later ([LICENSE](LICENSE)). See [CREDITS.md](CREDITS.md).
UBE 2.0, HIMBO, BodySlide and the armor mods belong to their authors and are not included.
