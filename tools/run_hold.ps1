param(
    [ValidateRange(1,600)][int]$Seconds = 60,
    [ValidateRange(1,100)][int]$Rate = 100,
    [ValidateRange(1,64)][int]$Denominator = 1,
    [ValidateRange(0,60)][int]$TailSeconds = 15,
    [switch]$DeviceCheck,
    [switch]$MeasureMedia,
    [switch]$LockScreen,
    [switch]$AnyScreen,
    [string]$ProbePath = '/data/local/tmp/madeinheaven-hold-83-64',
    [string]$OutputDirectory,
    [string]$Label = '24'
)
$ErrorActionPreference = 'Stop'
$adb = 'D:/Android/Sdk/platform-tools/adb.exe'
$serial = '7DFM85OBMBAQKBBU'
$directory = if ($OutputDirectory) { [IO.Path]::GetFullPath($OutputDirectory) } else { Join-Path (Get-Location) 'work/device' }
if (-not (Test-Path -LiteralPath $directory -PathType Container)) { throw "Output directory does not exist: $directory" }
$prefix = 'clock-hold-' + $Label
$streams = [Collections.Generic.List[object]]::new()
$mediaNeedsResume = $false
$tailValidationError = $null

function New-AdbProcess([string[]]$Arguments) {
    $info = [Diagnostics.ProcessStartInfo]::new($adb)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($value in (@('-s',$serial) + $Arguments)) { $info.ArgumentList.Add($value) }
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $info
    $null = $process.Start()
    return $process
}

function Save-Text([string]$Name,[string]$Text) {
    $path = Join-Path $directory ($prefix + '-' + $Name + '.log')
    $file = [IO.File]::Open($path,[IO.FileMode]::CreateNew)
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Text)
        $file.Write($bytes,0,$bytes.Length)
    } finally { $file.Dispose() }
}

function Root([string]$Name,[string]$Script,[int]$Timeout=5000) {
    $process = New-AdbProcess @('shell',("su -c '" + $Script + "'"))
    $output = $process.StandardOutput.ReadToEndAsync()
    $errorOutput = $process.StandardError.ReadToEndAsync()
    $timedOut = -not $process.WaitForExit($Timeout)
    if ($timedOut) { $process.Kill(); $process.WaitForExit() }
    $text = $output.GetAwaiter().GetResult() + $errorOutput.GetAwaiter().GetResult()
    $exit = $process.ExitCode
    Save-Text $Name ($text + "`nADB_EXIT=$exit TIMED_OUT=$timedOut`n")
    $process.Dispose()
    if ($timedOut -or $exit -ne 0) { throw "Device command failed: $Name" }
    return $text
}

function Image([string]$Name) {
    $path = Join-Path $directory ($prefix + '-' + $Name + '.png')
    $file = [IO.File]::Open($path,[IO.FileMode]::CreateNew)
    $process = New-AdbProcess @('exec-out',"su -c 'screencap -p'")
    $copy = $process.StandardOutput.BaseStream.CopyToAsync($file)
    $errorOutput = $process.StandardError.ReadToEndAsync()
    $timedOut = -not $process.WaitForExit(10000)
    if ($timedOut) { $process.Kill(); $process.WaitForExit() }
    try { $copy.GetAwaiter().GetResult() } finally { $file.Dispose() }
    $exit = $process.ExitCode
    $errors = $errorOutput.GetAwaiter().GetResult()
    $process.Dispose()
    if ($timedOut -or $exit -ne 0) { throw "Screen capture failed: $Name $errors" }
    $image = [IO.File]::OpenRead($path)
    try {
        $header = [byte[]]::new(8)
        $read = $image.Read($header,0,8)
        if ($read -ne 8 -or [BitConverter]::ToString($header) -ne '89-50-4E-47-0D-0A-1A-0A') {
            throw "Screen capture is not a PNG: $Name"
        }
    } finally { $image.Dispose() }
}

function State-Script {
    $wake = if ($LockScreen -or $AnyScreen) { 'input keyevent 224; ' } else { '' }
    return $wake + 'parents="1 $(pidof zygote zygote64)"; mainpid() { for p in $(pidof "$1"); do pp=$(sed -n "s/^PPid:[[:space:]]*//p" /proc/$p/status 2>/dev/null); [ -n "$pp" ] || continue; case " $parents " in *" $pp "*) echo "$p";; esac; done; }; echo BOOT=$(cat /proc/sys/kernel/random/boot_id); cat /proc/uptime; cat /dev/madeinheaven; echo SYSTEM_SERVER=$(mainpid system_server); echo SURFACE_FLINGER=$(mainpid surfaceflinger); echo SYSTEM_UI=$(mainpid com.android.systemui); echo SYSTEM_UI_ALL=$(pidof com.android.systemui); echo AUDIO_SERVER=$(mainpid audioserver); echo AUDIO_HAL=$(mainpid android.hardware.audio.service.mediatek); echo HW_SERVICE_MANAGER=$(mainpid hwservicemanager); echo HWC=$(mainpid android.hardware.graphics.composer@2.3-service); dumpsys power | grep mWakefulness=; dumpsys window policy | grep mIsShowing=; ps -A -o PID,UID,NAME | grep -E "phira|xiongdakuaipao|piliplus" || true'
}

function Core-Identity([string]$Text,[string]$Expected = '') {
    $values = [regex]::Matches($Text,'(?m)^(BOOT|SYSTEM_SERVER|SURFACE_FLINGER|SYSTEM_UI|AUDIO_SERVER|AUDIO_HAL|HW_SERVICE_MANAGER|HWC)=([^\r\n]+)\r?$')
    if ($values.Count -ne 8) { throw 'Missing boot or core process identity' }
    $identity = foreach ($value in $values) {
        $name = $value.Groups[1].Value
        $actual = $value.Groups[2].Value.Trim()
        if ($name -ne 'BOOT') {
            $expectedValue = [regex]::Match($Expected,'(?m)^' + $name + '=(\d+)$')
            if ($expectedValue.Success) {
                $original = $expectedValue.Groups[1].Value
                if (($actual -split '\s+') -notcontains $original) {
                    throw "The original core process disappeared: $name=$original; current=$actual"
                }
                $actual = $original
            } elseif ($actual -notmatch '^\d+$') {
                throw "Ambiguous initial core process: $name=$actual"
            }
        }
        "$name=$actual"
    }
    return ($identity -join "`n")
}

function Assert-Awake([string]$Text) {
    if ($Text -notmatch '(?m)^\s*mWakefulness=Awake\s*$') {
        throw 'The display is not awake; this run cannot pass visual validation'
    }
    if ($AnyScreen) { return }
    $expected = if ($LockScreen) { 'true' } else { 'false' }
    if ($Text -notmatch ('(?m)^\s*mIsShowing=' + $expected + '\s*$')) {
        throw "Unexpected keyguard state; expected showing=$expected"
    }
}

function Start-Stream([string]$Name,[string]$Script) {
    $process = New-AdbProcess @('exec-out',("su -c '" + $Script + "'"))
    $file = [IO.File]::Open((Join-Path $directory ($prefix + '-' + $Name + '.log')),[IO.FileMode]::CreateNew)
    $streams.Add(@{ Process=$process; File=$file; Copy=$process.StandardOutput.BaseStream.CopyToAsync($file); Error=$process.StandardError.ReadToEndAsync() })
}

function Media-Position([string]$Name,[string]$Key,[string]$Expected) {
    if ($Key -eq 'pause') { $script:mediaNeedsResume = $true }
    $null = Root ($Name + '-command') ('cmd media_session dispatch ' + $Key)
    for ($attempt = 0; $attempt -lt 15; $attempt++) {
        Start-Sleep -Milliseconds 200
        $value = Root ($Name + '-' + $attempt) 'echo PHYSICAL_UPTIME=$(cat /proc/uptime); dumpsys media_session'
        $match = [regex]::Match($value,'(?s)package=com\.example\.piliplus\b.*?state=PlaybackState \{state=([A-Z]+)\(\d+\), position=(\d+),.*?updated=(\d+)')
        if ($match.Success -and $match.Groups[1].Value -eq $Expected) {
            if ($Key -eq 'play') { $script:mediaNeedsResume = $false }
            return [pscustomobject]@{
                State=$match.Groups[1].Value
                PositionMs=[long]$match.Groups[2].Value
                UpdatedMs=[long]$match.Groups[3].Value
                PhysicalUptimeSeconds=[double]([regex]::Match($value,'PHYSICAL_UPTIME=([0-9.]+)').Groups[1].Value)
            }
        }
    }
    throw "The media session did not reach $Expected"
}

$hold = $null
try {
    Start-Stream 'kernel-live' 'dmesg -w'
    Start-Stream 'android-live' 'logcat -b all -v threadtime -T 1'
    $identity = Root 'before' (State-Script)
    $baseline = Core-Identity $identity
    Write-Output $identity
    Assert-Awake $identity
    if ($DeviceCheck) {
        $check = '/data/local/tmp/madeinheaven-device-probe64 ' + $Rate + ' ' + $Denominator +
                 ' && /data/local/tmp/madeinheaven-device-probe32 ' + $Rate + ' ' + $Denominator
        Write-Output (Root 'device-check' $check 20000)
    }
    $null = Root 'audio-before' 'dumpsys audio; dumpsys media.audio_flinger' 10000
    $null = Root 'media-before' 'dumpsys media_session; dumpsys media.player; dumpsys SurfaceFlinger --list' 10000
    Image 'before'
    $ready = Root 'ready' (State-Script)
    Assert-Awake $ready
    if ((Core-Identity $ready $baseline) -ne $baseline) { throw 'A core process changed before hold' }
    if ($MeasureMedia) {
        $null = Media-Position 'media-paused-before' 'pause' 'PAUSED'
        $mediaStart = Media-Position 'media-playing-before' 'play' 'PLAYING'
    }
    $hold = New-AdbProcess @('shell',("su -c '" + $ProbePath + ' ' + $Rate + ' ' + $Seconds + ' ' + $Denominator + "'"))
    $holdOutput = $hold.StandardOutput.ReadToEndAsync()
    $holdError = $hold.StandardError.ReadToEndAsync()
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $sample = 0
    $nextWake = 0
    while (-not $hold.HasExited -and $watch.Elapsed.TotalSeconds -lt ($Seconds + 10)) {
        if (($LockScreen -or $AnyScreen) -and $watch.Elapsed.TotalSeconds -ge $nextWake) {
            $null = Root ("wake-" + [int]$watch.Elapsed.TotalMilliseconds) 'input keyevent 224'
            $nextWake = $watch.Elapsed.TotalSeconds + 1
        }
        if ($watch.Elapsed.TotalSeconds -ge $sample * 5) {
            $stamp = [int]$watch.Elapsed.TotalMilliseconds
            $value = Root ("sample-$sample-$stamp") (State-Script) 5000
            Write-Output ("HOST_ELAPSED_MS=$stamp`n" + $value)
            if ((Core-Identity $value $baseline) -ne $baseline) {
                throw 'A core process changed or disappeared during hold'
            }
            Assert-Awake $value
            if ($sample -eq 1 -or $sample -eq 3 -or $sample -eq 6 -or $sample -eq 11) {
                Image ("sample-$sample-$stamp")
            }
            $sample++
        }
        $null = $hold.WaitForExit(200)
    }
    if (-not $hold.HasExited) { throw 'Host physical timeout expired' }
    $result = $holdOutput.GetAwaiter().GetResult() + $holdError.GetAwaiter().GetResult()
    Save-Text 'hold-probe' ($result + "`nADB_EXIT=$($hold.ExitCode)`n")
    Write-Output $result
    if ($hold.ExitCode -ne 0) { throw 'Device hold probe failed' }
    $hold.Dispose()
    $hold = $null
    Image 'after'
    if ($MeasureMedia) {
        $mediaEnd = Media-Position 'media-paused-after' 'pause' 'PAUSED'
        $null = Media-Position 'media-playing-after' 'play' 'PLAYING'
        $measurement = [ordered]@{
            Start=$mediaStart
            End=$mediaEnd
            MediaElapsedMs=$mediaEnd.PositionMs - $mediaStart.PositionMs
            VirtualElapsedMs=$mediaEnd.UpdatedMs - $mediaStart.UpdatedMs
            PhysicalElapsedMs=[math]::Round(($mediaEnd.PhysicalUptimeSeconds - $mediaStart.PhysicalUptimeSeconds) * 1000)
        }
        $encoded = $measurement | ConvertTo-Json -Depth 4
        Save-Text 'media-measurement' $encoded
        Write-Output ('MEDIA_MEASUREMENT=' + ($measurement | ConvertTo-Json -Depth 4 -Compress))
    }
    $null = Root 'audio-after' 'dumpsys audio; dumpsys media.audio_flinger' 10000
    $null = Root 'media-after' 'dumpsys media_session; dumpsys media.player; dumpsys SurfaceFlinger --list; dumpsys activity activities | grep -E "topResumedActivity|mResumedActivity" || true' 10000
    $after = Root 'after' (State-Script)
    Write-Output $after
    if ((Core-Identity $after $baseline) -ne $baseline) { throw 'A core process changed after hold' }
    Assert-Awake $after
} finally {
    if ($hold) {
        try { Write-Output (Root 'emergency-rate1' 'echo rate 1 1 > /dev/madeinheaven; cat /dev/madeinheaven' 5000) } catch { Write-Output $_ }
        if (-not $hold.HasExited) { $hold.Kill(); $hold.WaitForExit() }
        try { Save-Text 'interrupted-probe' ($holdOutput.GetAwaiter().GetResult() + $holdError.GetAwaiter().GetResult()) } catch { Write-Output $_ }
        $hold.Dispose()
        try { Image 'interrupted' } catch { Write-Output $_ }
    }
    if ($mediaNeedsResume) {
        try { $null = Media-Position 'media-resume-finally' 'play' 'PLAYING' } catch { Write-Output $_ }
    }
    # Retain independent logs after rate restoration, including failure paths.
    if ($streams.Count -and $TailSeconds) {
        $tail = [Diagnostics.Stopwatch]::StartNew()
        while ($tail.Elapsed.TotalSeconds -lt $TailSeconds) { Start-Sleep -Milliseconds 200 }
        try {
            $tailState = Root 'tail-state' (State-Script) 5000
            Write-Output $tailState
            if ($baseline -and (Core-Identity $tailState $baseline) -ne $baseline) {
                throw 'A core process changed during the tail observation'
            }
        } catch { $tailValidationError = $_; Write-Output $_ }
    }
    foreach ($stream in $streams) {
        if (-not $stream.Process.HasExited) { $stream.Process.Kill(); $stream.Process.WaitForExit() }
        try { $stream.Copy.GetAwaiter().GetResult(); $null = $stream.Error.GetAwaiter().GetResult() }
        finally { $stream.File.Dispose(); $stream.Process.Dispose() }
    }
    if ($tailValidationError) { throw $tailValidationError }
}
