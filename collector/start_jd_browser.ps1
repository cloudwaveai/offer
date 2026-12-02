$ErrorActionPreference = 'Stop'

# Fixed jobseeker session. Never use the recruiter's profile or port 9222.
$JdPort = 9223
$JdProfile = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'OfferJd\browser'))
$JdHome = 'https://www.zhipin.com/'

function Test-JdProfile($BrowserProcess) {
    if ($BrowserProcess.Name -ne 'chrome.exe') { return $false }
    $profilePattern = '--user-data-dir="?' + [regex]::Escape($JdProfile) + '(?=["\s]|$)'
    return [bool]($BrowserProcess.CommandLine -match $profilePattern)
}

function Get-JdListener {
    return @(Get-NetTCPConnection -LocalPort $JdPort -State Listen -ErrorAction SilentlyContinue)
}

function Assert-JdOwner($Listeners) {
    foreach ($listener in $Listeners) {
        if ($listener.LocalAddress -notin @('127.0.0.1', '::1')) {
            throw "Port $JdPort is not restricted to loopback. No browser was changed."
        }
        $browserProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
        if (!(Test-JdProfile $browserProcess) -or
            $browserProcess.CommandLine -notmatch '--remote-debugging-port[= ]9223(?=["\s]|$)') {
            throw "Port $JdPort belongs to another browser/profile. No browser was changed."
        }
    }
}

function Test-JdEndpoint {
    # Probe only the local debugger metadata. Never attach or send page commands.
    $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$JdPort/json/version")
    $request.Proxy = $null
    $request.Timeout = 1500
    $response = $null
    $reader = $null
    try {
        $response = $request.GetResponse()
        $reader = New-Object IO.StreamReader($response.GetResponseStream())
        $version = $reader.ReadToEnd() | ConvertFrom-Json
        $debugger = [Uri]$version.webSocketDebuggerUrl
        return ($debugger.Scheme -eq 'ws' -and $debugger.Host -eq '127.0.0.1' -and
            $debugger.Port -eq $JdPort -and $debugger.AbsolutePath.StartsWith('/devtools/browser/'))
    } catch { return $false }
    finally {
        if ($reader) { $reader.Dispose() }
        if ($response) { $response.Dispose() }
    }
}

try {
    $listeners = @(Get-JdListener)
    if ($listeners.Count -gt 0) {
        Assert-JdOwner $listeners
        if (!(Test-JdEndpoint)) { throw 'The existing browser is not ready. Try this script again later.' }
        Write-Host "Reusing jobseeker Chrome on port $JdPort. No page was opened or refreshed."
        Write-Host "Profile: $JdProfile"
        exit 0
    }

    # Do not restart, kill, or open a second copy of an active profile.
    $existing = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" |
        Where-Object { Test-JdProfile $_ })
    if ($existing.Count -gt 0) {
        throw 'The JD profile is already open but port 9223 is unavailable. Leave it unchanged and report this message.'
    }

    $candidates = @(
        (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'),
        (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe')
    )
    $chrome = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (!$chrome) { throw 'Google Chrome is not installed in a standard location.' }

    New-Item -ItemType Directory -Force -Path $JdProfile | Out-Null
    $browserArguments = @(
        "--remote-debugging-port=$JdPort",
        '--remote-debugging-address=127.0.0.1',
        ('--user-data-dir="' + $JdProfile + '"'),
        '--start-maximized',
        $JdHome
    )
    # The user runs this launcher to open a visible, persistent login window.
    Start-Process -FilePath $chrome -ArgumentList $browserArguments

    $ready = $false
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    while ([DateTime]::UtcNow -lt $deadline) {
        $listeners = @(Get-JdListener)
        if ($listeners.Count -gt 0) {
            Assert-JdOwner $listeners
            if (Test-JdEndpoint) { $ready = $true; break }
        }
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) { throw 'Chrome was launched, but port 9223 did not become ready. Do not repeatedly restart it.' }

    Write-Host "Jobseeker Chrome is ready: http://127.0.0.1:$JdPort"
    Write-Host "Profile: $JdProfile"
    Write-Host 'Select the jobseeker role and sign in manually. Keep the browser open.'
    Write-Host 'This script does not search, collect, refresh pages, or control the account.'
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
