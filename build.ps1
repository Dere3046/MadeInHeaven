# Build the single-file MadeInHeaven.sh release artifact on Windows.
#
# No arguments: the tools are discovered from the environment and the pinned
# build inputs are downloaded into build\deps\cache on first use, then reused.
# The kernel module and payload packing run in WSL; the UI, native libraries
# and the final ELF are compiled with the Windows NDK toolchain.
#
# Produces dist\MadeInHeaven.sh (Android ARM64 ELF64 PIE).
$ErrorActionPreference = 'Stop'
$source = $PSScriptRoot
$build = Join-Path $source 'build'
$out = Join-Path $source 'dist'
$kernel = Join-Path $build 'kernel'
$ui = Join-Path $build 'ui'
$native = Join-Path $build 'native'
$headers = Join-Path $build 'deps/headers'
$overlay = Join-Path $source 'src/ui/java/org/madeinheaven/overlay'
$classes = Join-Path $ui 'classes'
$dex = Join-Path $ui 'dex'

function Find-Sdk {
    $candidates = @($env:ANDROID_SDK_ROOT, $env:ANDROID_HOME,
        'D:\Android\Sdk', 'C:\Android\Sdk')
    if ($env:LOCALAPPDATA) { $candidates += Join-Path $env:LOCALAPPDATA 'Android\Sdk' }
    foreach ($path in $candidates) {
        if ($path -and (Test-Path -LiteralPath (Join-Path $path 'platforms/android-35/android.jar'))) {
            return $path
        }
    }
    return $null
}

function Find-Ndk([string]$Sdk) {
    $candidates = @()
    foreach ($name in 'ANDROID_NDK_HOME', 'ANDROID_NDK_ROOT') {
        $value = [Environment]::GetEnvironmentVariable($name)
        if ($value) { $candidates += $value }
    }
    $ndkRoot = Join-Path $Sdk 'ndk'
    if (Test-Path -LiteralPath $ndkRoot) {
        $candidates += Get-ChildItem -LiteralPath $ndkRoot -Directory |
            Sort-Object Name -Descending | ForEach-Object FullName
    }
    $compiler = 'toolchains/llvm/prebuilt/windows-x86_64/bin/aarch64-linux-android26-clang.cmd'
    foreach ($path in $candidates) {
        if ((Split-Path $path -Leaf) -like '27.*' -and
            (Test-Path -LiteralPath (Join-Path $path $compiler))) {
            return $path
        }
    }
    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath (Join-Path $path $compiler)) { return $path }
    }
    return $null
}

function Find-D8([string]$Sdk) {
    $preferred = Join-Path $Sdk 'build-tools/35.0.0/lib/d8.jar'
    if (Test-Path -LiteralPath $preferred) { return $preferred }
    $tools = Join-Path $Sdk 'build-tools'
    if (Test-Path -LiteralPath $tools) {
        foreach ($dir in Get-ChildItem -LiteralPath $tools -Directory | Sort-Object Name -Descending) {
            $jar = Join-Path $dir.FullName 'lib/d8.jar'
            if (Test-Path -LiteralPath $jar) { return $jar }
        }
    }
    return $null
}

function Find-JdkTool([string]$Name) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    if ($env:JAVA_HOME) {
        $path = Join-Path $env:JAVA_HOME "bin/$Name.exe"
        if (Test-Path -LiteralPath $path) { return $path }
    }
    return $null
}

function LinuxPath([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path).Replace('\','/')
    if ($full -notmatch '^([A-Za-z]):/(.*)$') { throw "Expected Windows drive path: $Path" }
    return '/mnt/' + $Matches[1].ToLowerInvariant() + '/' + $Matches[2]
}

# Native tools write informational lines to stderr, which PowerShell 5.1 turns
# into terminating errors while $ErrorActionPreference is Stop. Run them with
# Continue, capture stderr to a log, and fail on the exit code so real compiler
# errors still abort the build.
function Invoke-Native {
    param([string]$Description, [scriptblock]$Command, [string]$Log)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($Log) { & $Command 2> $Log } else { & $Command }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code) {
        if ($Log -and (Test-Path -LiteralPath $Log)) { Get-Content -LiteralPath $Log | Write-Host }
        throw "$Description failed (exit $code)"
    }
    if ($Log) { Remove-Item -LiteralPath $Log -ErrorAction SilentlyContinue }
}

$sdk = Find-Sdk
if (-not $sdk) { throw 'No SDK with platforms/android-35 found (set ANDROID_SDK_ROOT/ANDROID_HOME)' }
$ndk = Find-Ndk $sdk
if (-not $ndk) { throw 'No NDK found (set ANDROID_NDK_HOME/ANDROID_NDK_ROOT)' }
$d8 = Find-D8 $sdk
if (-not $d8) { throw "No build-tools with lib/d8.jar found under $sdk" }
$javac = Find-JdkTool 'javac'
if (-not $javac) { throw 'javac is required (set JAVA_HOME or add a JDK to PATH)' }
$java = Find-JdkTool 'java'
if (-not $java) { throw 'java is required (set JAVA_HOME or add a JDK to PATH)' }
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    throw 'WSL is required (the kernel module and payload packing run in Linux)'
}
$clang = Join-Path $ndk 'toolchains/llvm/prebuilt/windows-x86_64/bin/aarch64-linux-android26-clang.cmd'
$android = Join-Path $sdk 'platforms/android-35/android.jar'

Write-Host "NDK:    $ndk"
Write-Host "SDK:    $sdk"
Write-Host "Java:   $javac"

$null = New-Item -ItemType Directory -Force -Path $out, $kernel, $ui, $native, $classes, $dex
$linuxSource = LinuxPath $source
$linuxBuild = LinuxPath $build

$depsEnv = @()
foreach ($name in 'https_proxy','http_proxy','all_proxy','no_proxy',
                  'HTTPS_PROXY','HTTP_PROXY','ALL_PROXY','NO_PROXY',
                  'MADEINHEAVEN_DEPS_PROXY','MADEINHEAVEN_DEPS_URL') {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($value) { $depsEnv += "$name=$value" }
}

Write-Host '== build inputs =='
Invoke-Native 'Build input preparation' {
    & wsl.exe --exec env @depsEnv python3 "$linuxSource/scripts/build.py" deps --build $linuxBuild
}
Write-Host '== kernel module =='
Invoke-Native 'Kernel module build' {
    & wsl.exe --exec env @depsEnv python3 "$linuxSource/scripts/build.py" kernel `
        --build $linuxBuild --vdso-shadow
}

Write-Host '== framework UI =='
Invoke-Native 'UI Java compilation' -Log (Join-Path $ui 'javac.log') -Command {
    & $javac -encoding UTF-8 -source 8 -target 8 -nowarn -classpath $android -d $classes `
        (Join-Path $overlay 'Controls.java') (Join-Path $overlay 'LucideIcons.java')
}
$inputs = @(Get-ChildItem -LiteralPath (Join-Path $classes 'org/madeinheaven/overlay') -Filter '*.class' | ForEach-Object FullName)
Invoke-Native 'UI DEX compilation' -Log (Join-Path $ui 'd8.log') -Command {
    & $java -cp $d8 com.android.tools.r8.D8 --min-api 26 --lib $android --output $dex @inputs
}
Copy-Item -LiteralPath (Join-Path $dex 'classes.dex') -Destination (Join-Path $ui 'madeinheaven-ui-105.dex')
Invoke-Native 'UI native agent compilation' {
    & $clang -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared `
        (Join-Path $source 'src/ui/ui_agent.c') -o (Join-Path $ui 'libmadeinheaven_ui-105.so') -ldl -llog
}
Invoke-Native 'UI injector compilation' {
    & $clang -std=c11 -O2 -Wall -Wextra -Werror -I (Join-Path $source 'src/ui') `
        -I (Join-Path $source 'src/audio') `
        (Join-Path $source 'src/loader/ui_loader.c') -o (Join-Path $ui 'madeinheaven-ui-loader') -ldl
}

Write-Host '== audio bridge =='
Invoke-Native 'Audio loader build' {
    & $clang -std=c11 -O2 -Wall -Wextra -Werror -I (Join-Path $source 'src/audio') `
        (Join-Path $source 'src/loader/audio_loader.c') -o (Join-Path $native 'madeinheaven-audio-loader') -ldl
}
Invoke-Native 'Audio service compilation' {
    & $clang -std=c11 -O2 -Wall -Wextra -Werror -DSONIC_INTERNAL -fPIC -c -I $source `
        (Join-Path $source 'src/audio/audio_service.c') -o (Join-Path $native 'audio_service.o')
}
Invoke-Native 'Sonic compilation' {
    & $clang -std=c11 -O2 -Wall -Wextra -Werror -Wno-unused-parameter -DSONIC_INTERNAL -fPIC -c `
        (Join-Path $source 'third_party/sonic/sonic.c') -o (Join-Path $native 'sonic.o')
}
Invoke-Native 'Audio service build' {
    & $clang -shared (Join-Path $native 'audio_service.o') (Join-Path $native 'sonic.o') `
        -o (Join-Path $native 'libmadeinheaven_audio-67.so') -ldl -llog -lm
}

Write-Host '== payload =='
$pack = @('--kernel', (LinuxPath $kernel), '--ui', (LinuxPath $ui), '--native', (LinuxPath $native),
          '--headers', (LinuxPath $headers), '--out', (LinuxPath $out))
Invoke-Native 'Payload generation' {
    & wsl.exe --exec python3 "$linuxSource/scripts/pack_release.py" @pack
}

Write-Host '== single file =='
Invoke-Native 'Single-file ELF build' {
    & $clang -std=c11 -O2 -Wall -Wextra -Werror -fPIE -pie -I $out `
        (Join-Path $source 'src/loader/release_loader.c') -o (Join-Path $out 'MadeInHeaven.sh') -lz
}
Invoke-Native 'Embedded ELF validation' {
    & wsl.exe --exec python3 "$linuxSource/scripts/pack_release.py" @pack --elf (LinuxPath (Join-Path $out 'MadeInHeaven.sh'))
}
Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $out 'MadeInHeaven.sh')
Write-Host "Built: $(Join-Path $out 'MadeInHeaven.sh')"
