# Ultimate UBE Conversion Tool - build the Nexus release archive.
# Copies the tool to a temporary folder, leaves out everything the tool does not need (backups, tests, caches, the
# unused parts of Python / numpy / scipy / PyNifly), checks that the trimmed copy still starts, and packs it.
# Your working folder is not changed. Run:  powershell -ExecutionPolicy Bypass -File "<this file>"
$ErrorActionPreference = "Stop"
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
$ver = (Get-Content (Join-Path $src "VERSION") -ErrorAction SilentlyContinue | Select-Object -First 1)
if (-not $ver) { $ver = "dev" }
$name = "Ultimate UBE Conversion Tool $ver"
$stage = Join-Path $env:TEMP "ube_release\$name"
$outDir = Split-Path -Parent $src
if (Test-Path (Join-Path $env:TEMP "ube_release")) { Remove-Item (Join-Path $env:TEMP "ube_release") -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null
Write-Host "copying $src ..."
robocopy $src $stage /E /NFL /NDL /NJH /NJS /NP /XF make_release.ps1 *.orig *.keep *.bak *.pyc | Out-Null

function Drop([string[]]$rel) {
    foreach ($r in $rel) {
        Get-Item -Path (Join-Path $stage $r) -Force -ErrorAction SilentlyContinue | ForEach-Object {
            Remove-Item $_.FullName -Recurse -Force
        }
    }
}

# --- the tool: backups, tests, the original fork's icons, superseded female docs
Drop @("backup*", "tests", "tailor_icon_256.png", "tailor_icon_64.png", "tailor_icon_32.png",
       "female\backup*", "female\tests", "female\CHANGELOG.md", "female\README.md",
       "female\tailor_icon_256.png", "female\tailor_icon_64.png", "female\tailor_icon_32.png")

# --- Python: test modules, installer leftovers, libraries the tool never imports (OpenSSL: no downloads, and
#     hashlib falls back to Python's own SHA code)
Drop @("python\DLLs\_test*.pyd", "python\DLLs\_ctypes_test.pyd", "python\DLLs\_msi.pyd", "python\DLLs\*.ico",
       "python\DLLs\_sqlite3.pyd", "python\DLLs\sqlite3.dll", "python\DLLs\winsound.pyd", "python\DLLs\python_lib.cat",
       "python\DLLs\_ssl.pyd", "python\DLLs\libssl-3.dll", "python\DLLs\_hashlib.pyd", "python\DLLs\libcrypto-3.dll",
       "python\Lib\curses", "python\Lib\dbm", "python\Lib\msilib", "python\Lib\sqlite3", "python\Lib\wsgiref",
       "python\Lib\xmlrpc", "python\Lib\__phello__", "python\Lib\tomllib", "python\Lib\turtle.py",
       "python\Lib\__hello__.py", "python\Lib\antigravity.py", "python\Lib\this.py",
       "python\tcl\tix8.4.3", "python\tcl\tk8.6\demos", "python\tcl\tcl8.6\tzdata", "python\tcl\*.lib", "python\tcl\*.sh")

# --- numpy: tests, type stubs, C headers (f2py stays: scipy looks it up)
$np = "python\Lib\site-packages\numpy"
Drop @("$np\_pyinstaller", "$np\_core\include", "$np\_core\lib", "$np\random\lib", "$np\random\_examples",
       "$np\conftest.py")

# --- scipy: only cKDTree (and the sparse matrices it uses) - no linear algebra, so no 20 MB BLAS library
$sp = "python\Lib\site-packages\scipy"
Drop @("python\Lib\site-packages\scipy.libs", "$sp\conftest.py", "$sp\*.dll.a", "$sp\sparse\linalg", "$sp\sparse\csgraph")
Get-ChildItem (Join-Path $stage $sp) -Directory | Where-Object { $_.Name -notin @("_lib", "_external", "sparse", "spatial") } |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force }
Get-ChildItem (Join-Path $stage "$sp\spatial") -Force | Where-Object { $_.Name -ne "__init__.py" -and $_.Name -notlike "_ckdtree*" } |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force }

# --- PyNifly: only the nif reader / writer and Skyrim's reference skeleton (the Blender add-on parts, the shader
#     library and the other games' skeletons are not used)
$pn = "pynifly\io_scene_nifly"
Drop @("$pn\blender_assets", "$pn\bgsm.csv", "$pn\nif", "$pn\kf", "$pn\sfmorph", "$pn\scripts",
       "$pn\skeletons\FO4", "$pn\skeletons\FONV", "$pn\skeletons\SF",     # Skyrim's stays: PyNifly reads it for bone positions
       "$pn\util", "$pn\osd", "$pn\tri", "$pn\hkx", "$pn\animation.py", "$pn\blender_defs.py", "$pn\gamefinder.py",
       "$pn\pyn\pynifly.md", "$pn\pyn\sf_*.py", "$pn\pyn\cloth_autounpack.py", "$pn\pyn\havok_*.py",
       "$pn\pyn\dismember.py", "$pn\pyn\triangulate.py")

# --- everywhere: Python caches, test folders, type stubs, Cython / C headers
Get-ChildItem $stage -Recurse -Directory -Force | Where-Object { $_.Name -in @("__pycache__", "tests") } |
    Sort-Object { $_.FullName.Length } -Descending | ForEach-Object { if (Test-Path $_.FullName) { Remove-Item $_.FullName -Recurse -Force } }
Get-ChildItem $stage -Recurse -File -Force -Include *.pyi, *.pxd, *.h, *.lib | ForEach-Object { Remove-Item $_.FullName -Force }

# --- check the trimmed copy still starts (Python, numpy, cKDTree, tkinter, PyNifly) - male and female
$py = Join-Path $stage "python\python.exe"
$check = @'
import os, sys, hashlib, multiprocessing
def _square(x):
    return x * x
if __name__ == "__main__":
  root = sys.argv[1]
  os.chdir(root); sys.path.insert(0, root)
  assert hashlib.sha1(b"x").hexdigest() == "11f6ad8ec52a2984abaafd7c3b516503785c2072"
  with multiprocessing.get_context("spawn").Pool(1) as pool:      # the converter's worker processes
      assert pool.map(_square, [3]) == [9]
  import numpy, tkinter
  t = tkinter.Tk(); t.withdraw(); t.destroy()
  import nifly_env
  if nifly_env._KDTree is None:
      print("cKDTree did not load in", root); sys.exit(3)
  import numpy as np
  P = np.random.rand(2000, 3); d, i = nifly_env.knn(P, P, 4); assert (d[:, 0] < 1e-9).all()
  print("OK", os.path.basename(root), "numpy", numpy.__version__, "kdtree yes")
'@
$checkFile = Join-Path $env:TEMP "ube_release\check.py"
Set-Content -Path $checkFile -Value $check -Encoding UTF8
function Check-All {
    foreach ($d in @($stage, (Join-Path $stage "female"))) {
        & $py -s -E $checkFile $d | Write-Host
        if ($LASTEXITCODE -ne 0) { return $LASTEXITCODE }
    }
    return 0
}
$rc = Check-All
if ($rc -eq 3) {        # the cut-down scipy did not load here: ship the full scipy instead (bigger, but it works)
    Write-Host "keeping the full scipy (the cut-down one did not load on this PC)"
    foreach ($x in @("scipy", "scipy.libs")) {
        $t = Join-Path $stage "python\Lib\site-packages\$x"
        if (Test-Path $t) { Remove-Item $t -Recurse -Force }
        robocopy (Join-Path $src "python\Lib\site-packages\$x") $t /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ tests | Out-Null
    }
    $rc = Check-All
}
if ($rc -ne 0) { throw "the trimmed copy failed to start - nothing was packed" }
Get-ChildItem $stage -Recurse -Directory -Force -Filter __pycache__ | ForEach-Object { Remove-Item $_.FullName -Recurse -Force }

# --- pack: 7-Zip (much smaller) when installed, else a normal zip
$sz = @("$env:ProgramFiles\7-Zip\7z.exe", "${env:ProgramFiles(x86)}\7-Zip\7z.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
$before = (Get-ChildItem $src -Recurse -File -Force | Measure-Object Length -Sum).Sum
$after = (Get-ChildItem $stage -Recurse -File -Force | Measure-Object Length -Sum).Sum
if ($sz) {
    $out = Join-Path $outDir "$name.7z"
    if (Test-Path $out) { Remove-Item $out -Force }
    & $sz a -t7z -mx=9 -ms=on $out (Join-Path $env:TEMP "ube_release\$name") | Out-Null
} else {
    $out = Join-Path $outDir "$name.zip"
    if (Test-Path $out) { Remove-Item $out -Force }
    Compress-Archive -Path (Join-Path $env:TEMP "ube_release\$name") -DestinationPath $out -CompressionLevel Optimal
}
$packed = (Get-Item $out).Length
Write-Host ("tool folder {0:N0} MB -> release {1:N0} MB -> archive {2:N1} MB" -f ($before / 1MB), ($after / 1MB), ($packed / 1MB))
Write-Host "archive: $out"
