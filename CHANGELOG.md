# Changelog

## 0.3.5-beta (2026-11-30)
- Smaller download: the release no longer ships unused parts of Python, numpy, scipy and PyNifly. scipy is now
  used only for its fast nearest-point search (cKDTree), loaded without the rest of scipy, so its 20 MB
  linear-algebra library is gone; the conversion math is unchanged. Without scipy the tool falls back to an
  exact numpy search (same results, slower).
- The mesh-smoothing step of the HIMBO -> UBE body fit uses plain numpy instead of scipy's sparse matrices
  (identical results).
- make_release.ps1 builds the trimmed Nexus archive from the tool folder and checks that it starts.

## 0.3.4-beta (2026-11-30)
- Outfits whose own UBE patch leaves pieces out are completed automatically: the merged patch now takes the
  pieces no UBE patch covers (BDOR Beate's patch has the body, skirt, hands and shoes but not the veil or wig, so
  UBE characters wore an invisible veil and a wig that hid their hair - bald). Base-game and Creation Club
  plugins are left out.
- Head pieces (helmets, veils, circlets) are converted too and keep the author's bone weights.

## 0.3.3-beta (2026-11-29)
- Head-slot pieces (hair, circlet, helmet slots) are judged by the mesh like every other piece: a hood, veil or
  long helmet that reaches below the neck gets a UBE version; one that stays on the head is still skipped.

## 0.3.2-beta (2026-11-29)
- The throat under the jaw is never hidden any more. The UBE body's neck was zapped on every piece that carries a
  body (HIMBO's neck is shaped differently, so the surface check took it for a part the author had cut away),
  which left a hole between the head and the collar. Pieces converted before need a new Batch Build.

## 0.3.1-beta (2026-11-29)
- Stage 1 read the HIMBO mesh BodySlide had built (into BodySlide's output mod, at the armor's own path) as the
  armor's "original" vanilla mesh when no earlier copy was kept - 402 pieces were converted from already converted
  meshes. Stage 1 now always reads the original: mod and BSA copies only, never MO2's overwrite, the output mod or
  BodySlide's output folder (read from BodySlide's Config.xml). The health check no longer reports every stage-1
  piece as "changed by its mod" after a Batch Build.
- HIMBO's reference templates were never read: HIMBO writes the attribute 'sourcefile' in lower case. They are now
  read in any case, so 'Convert: Vanilla to HIMBO' (and the SOS / SAM ones, Dress A / B and Cloak refits) are used
  instead of fitting the vanilla body. The HIMBO body the HIMBO -> UBE stage uses stays the same as before.
- New outfits window: scrolls (its Apply button was off screen with hundreds of mods), has a search box, and ticks
  the mods whose pieces you already converted.
- HIMBO hands / feet come from HIMBO's own body projects again, as before 0.3.1 (25 hand / shoe pieces failed with
  'Could not open' once the templates were read).
- A conversion that fails part-way no longer leaves a new .nif next to an old .osd (that mismatch crashed BodySlide's
  Batch Build): the previous project is put back, or a half-written one is removed. Full errors go to
  work\failures.log.
- Renamed on screen to Ultimate UBE Conversion Tool (start it with 'Ultimate UBE Conversion Tool.bat'); black
  interface. The plugin, output mods and settings folders keep their names, so existing conversions stay as they are.
- Conversion method 4: stage-1 pieces are listed as outdated once more (Health check > Fix all).

## 0.3.0-beta (2026-11-28) - stage 1 follows the HIMBO refit guide
Armor that came WITHOUT a HIMBO / CBBE BodySlide project (stage 1) fitted badly; it now follows the steps of the
HIMBO refit guide (Nexus, Skyrim SE article 3347):
- Coordinates fix: skinned shapes are read through their skin (global-to-skin) transform. Meshes whose transform
  differs from the body's were read off the body ("floating" in Outfit Studio) and conformed to the wrong places.
  Armor that shares the body's transform (every Outfit Studio project) is read exactly as before. The head-piece
  check uses the same coordinates.
- Source weight: stage 1 converts from the _0 mesh, the weight 'Convert: Vanilla to HIMBO' is made on (the guide:
  pick _0). _1 is kept only when it clearly matches the source body better, when the mod has no _0, or when the
  _0 present is one BodySlide built (other shapes than _1). The _0 original is kept next to the _1 copy.
- Pre-fit: armor points inside the source (vanilla / SOS / SAM) body are pushed out of it before conforming, the
  job the guide does with the brushes, so clipping is not carried onto HIMBO. Deep linings are left alone.
- Robes, dresses and cloaks get HIMBO's sliders from HIMBO's own 'Refit: HIMBO Dress A' (flared, cone),
  'Refit: HIMBO Dress B' (straight, hourglass) and 'Refit: HIMBO Cloak' references instead of the plain body, so
  skirts no longer tear between the legs. Not installed: the body is used and the log says so.
- Warning in the log when an armor's own body is far from every source body (check it in BodySlide).
- A re-convert after a Batch Build still finds the untouched _0: every copy the game can see is tried and the one
  whose shapes match the _1 original is kept (the winning _0 is then the HIMBO mesh BodySlide built).
- Stage 2 reads armor in HIMBO's body space, so HIMBO projects made in Outfit Studio convert exactly as before.
- Pants / greaves with a loincloth flap are never taken for a dress; a Dress / Cloak reference that lacks most of
  HIMBO's sliders is not used.
- The window no longer names the original tool: it shows the tool's own tagline, and the original author is in
  CREDITS.md (the GPL copyright notices in the source files stay, as the license requires).
- Audit: slider data of a shape with its own (rotated) skin transform is written in that shape's skin space; the
  skin transform is used only when it brings the mesh clearly closer to the body (a stale transform on a mesh that
  already sits on the body is ignored, so armor that converted well before is read as before); the head-piece check
  runs as before plus once more after the transform; the original _0 is taken from where the original _1 came from,
  never from MO2's overwrite folder or the output mod; a quiver / backpack is no longer taken for a cloak.
- Conversion method 3: stage-1 pieces made earlier are listed as outdated (Health check > Fix all redoes them).
  Pieces read from a HIMBO BodySlide project are unchanged and not listed.

## 0.2.1-beta (2026-11-28)
- The female-outfit mode is gone: female outfits now go through UBE Tailor's own all-in-one fork (vanilla -> CBBE 3BA
  -> UBE female), which shares this tool's stage 1 code. 'tailor.py female-scan / female-convert' are removed.
- The CBBE body lookup no longer takes UBE's '3BA to UBE 2.0' reference for the CBBE body.

## 0.2.0-beta (2026-11-28) - all in one: vanilla / SOS / SAM -> HIMBO -> UBE male
- Armor WITHOUT a HIMBO BodySlide project is no longer read as if it were HIMBO. It first gets a real HIMBO
  BodySlide project (stage 1), then goes on to UBE from that project's zero-slider shape, in the same run.
  - The source body is picked per armor: HIMBO's own conversion references ('Convert: Vanilla to HIMBO', and the
    SOS / SAM ones when installed) are tried against the armor's own body, and the closest wins. Without a 'Convert:
    Vanilla to ...' reference, the game's untouched vanilla body (read from Skyrim - Meshes0.bsa, never the loose
    built HIMBO body) is fitted onto HIMBO instead. Armor already HIMBO-shaped is used as it is.
  - References made the other way round (target -> source) are turned around automatically.
  - The HIMBO project builds to the armor's OWN mesh path (group 'HIMBO Auto Conversions'), so HIMBO NPCs get a
    proper HIMBO version too. A mesh the female model also uses gets the project but is left out of the group.
  - The original mesh is kept the first time; re-converts read it, never the HIMBO mesh BodySlide built over it.
  - Settings key 'himbo_preset': anti-clip the HIMBO version at that preset too (default: HIMBO's zero shape).
- Female outfits (Body: Female outfits, or 'tailor.py female-scan / female-convert'): vanilla outfits get a CBBE 3BA
  BodySlide project the same way (group 'CBBE Auto Conversions'); UBE Tailor then converts them to the female UBE
  body like any 3BA outfit. Outfits whose mod already ships a CBBE / 3BA project are listed as such.
- New list column 'Base body (stage 1)': HIMBO from its mod, HIMBO made here (and from which body), or to be made.
- Conversion method 2: projects made earlier from a non-HIMBO mesh are listed as outdated (Health check > Fix all
  redoes them); projects made from a HIMBO BodySlide project are still right and are not.
- 'tailor.py stage1' lists the source bodies found; the requirements screen shows the conversion references.
- Includes 0.1.2-beta's preset check (below).

## 0.1.2-beta (2026-11-27)
- Convert now checks the chosen UBE male preset before anything is written. If the preset uses [LDD] Male Shape
  Shifters sliders that UBE's male Body / Hands / Feet projects don't have, it stops and says how to import them.
- A preset that barely moves UBE's base body (e.g. Zeroed Sliders picked in the converter) is refused.
- Fit grading (QA) runs the same check. New requirements item: "The male preset's sliders are in UBE's male body".
- The "Next:" build hint names the preset to build with: '-Zeroed Sliders-' when OBody NG is installed.

## 0.1.1-beta (2026-11-27)
- HIMBO was reported missing although installed: it was only recognised through a reference template named exactly
  'Refit: HIMBO Vanilla'. Now also: the old single RefTemplates.xml, any plain-body HIMBO template (whatever its name),
  and - without any template - the BodySlide project that builds HIMBO's body (output 'malebody'). HIMBO hands / feet
  the same way. 'Check again' re-reads the files.
- When HIMBO is still not found, the requirements screen says what it searched and which HIMBO-named projects it saw;
  the settings key 'refit_template' accepts a template or a project name.

## 0.1.0-beta (2026-11-27) - HIMBO -> UBE male fork of UBE Tailor 0.9.1-beta
- Converts HIMBO armor into UBE BodySlide projects built on UBE 2.0's MALE sets ('UBE SE 2.0 Release Body Male',
  hands, feet) instead of 3BA outfits onto the female UBE body.
- No official HIMBO -> UBE reference exists, and UBE's male shape comes from sliders, so the reference is made by
  fitting HIMBO's base body onto the UBE male body at the user's UBE male preset (smoothed non-rigid fit) and
  expressing it on UBE's base shape. Cached per preset. Converting needs a UBE male preset.
- Source: each armor's HIMBO BodySlide project at zero sliders when it has one (the built mesh is at the user's
  HIMBO preset), else the game mesh.
- Anti-clip against the UBE male preset at weight 0 and 100; linings judged at the preset.
- Plugin 'UBE Male Tailor.esp' points the MALE model (MOD2) of UBE-race armor addons at meshes\!UBEM\...; the
  female model (MOD3) is never touched, so it works next to UBE Tailor (whose plugin it overrides, never edits).
- Built body hidden by the old body's surface (no see-through gaps), HIMBO's own slider data names kept.
