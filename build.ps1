# Builds Knurl Cutter: src/knurl_cutter.c -> build/knurl_cutter.wasm -> build/Knurl Cutter.sfplugin
#                     -> build/Knurl Cutter.sfpack (pack.json + the plugin).
#
# Needs:
#   zig 0.17.1 (used as the C compiler; a zig.exe, or `pip install ziglang==0.17.1`)
#   sfplugin.py from SculptForge (tools/plugin/sfplugin.py in the SculptForge repository, GPL-3.0; not included here)
#
#   ./build.ps1 -Zig C:\path\to\zig.exe -SfPlugin C:\path\to\sfplugin.py
# or set the ZIG and SFPLUGIN environment variables. Without -Zig or ZIG, `zig` on the PATH is used.
#
# The module is built without debug info and stripped, so it carries no local file paths.
param(
    [string]$Zig = $(if ($env:ZIG) { $env:ZIG } else { 'zig' }),
    [string]$SfPlugin = $env:SFPLUGIN
)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
if (-not $SfPlugin -or -not (Test-Path $SfPlugin)) { throw "Give -SfPlugin (or SFPLUGIN): the path to SculptForge's sfplugin.py" }
$out = Join-Path $here 'build'
New-Item -ItemType Directory -Force $out | Out-Null

$wasm = Join-Path $out 'knurl_cutter.wasm'
$cflags = @('cc', '--target=wasm32-freestanding', '-O2', '-g0', '-nostdlib', '-ffreestanding',
            '-Wall', '-Wextra', '-Werror',
            '-Wl,--no-entry', '-Wl,--strip-all', '-Wl,--export=sf_alloc', '-Wl,--export=sf_run', '-Wl,--export-memory')
Push-Location $here
try {
    # Relative paths, run from this folder.
    & $Zig @cflags -I 'src' -o 'build/knurl_cutter.wasm' 'src/knurl_cutter.c'
    if ($LASTEXITCODE) { throw "compile failed ($LASTEXITCODE)" }
} finally { Pop-Location }

$plugin = Join-Path $out 'Knurl Cutter.sfplugin'
python -I $SfPlugin $wasm (Join-Path $here 'knurl_cutter.json') -o $plugin
if ($LASTEXITCODE) { throw "sfplugin.py refused the module ($LASTEXITCODE)" }

# The pack: a ZIP with pack.json and plugins/Knurl Cutter.sfplugin (SculptForge docs/pack-format.md).
$stage = Join-Path $out 'pack'
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force (Join-Path $stage 'plugins') | Out-Null
Copy-Item (Join-Path $here 'pack.json') $stage
Copy-Item $plugin (Join-Path $stage 'plugins')
$pack = Join-Path $out 'Knurl Cutter.sfpack'
if (Test-Path $pack) { Remove-Item -Force $pack }
python -I -c "import sys,zipfile,os; s=sys.argv[1]; z=zipfile.ZipFile(sys.argv[2],'w',zipfile.ZIP_DEFLATED); [z.write(os.path.join(s,p),p) for p in ('pack.json','plugins/Knurl Cutter.sfplugin')]; z.close()" $stage $pack
if ($LASTEXITCODE) { throw "pack zip failed" }

foreach ($f in $wasm, $plugin, $pack) {
    $h = (Get-FileHash -Algorithm SHA256 $f).Hash.ToLower()
    "{0}  {1} ({2} bytes)" -f $h, (Split-Path $f -Leaf), (Get-Item $f).Length
}
