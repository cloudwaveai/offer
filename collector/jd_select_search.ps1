# Use only after the local session has focused the verified job-search input.
$ErrorActionPreference = 'Stop'
$jdListeners = @(Get-NetTCPConnection -LocalPort 9223 -State Listen -ErrorAction Stop)
if ($jdListeners.Count -ne 1 -or $jdListeners[0].LocalAddress -ne '127.0.0.1') { throw 'Unexpected debugger listener.' }
$jdBrowserProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$($jdListeners[0].OwningProcess)"
$jdProfile = Join-Path $env:LOCALAPPDATA 'OfferJd\browser'
if ($jdBrowserProcess.Name -ne 'chrome.exe' -or $jdBrowserProcess.CommandLine -notlike ('*' + $jdProfile + '*')) {
    throw 'Unexpected browser profile.'
}
Add-Type @'
using System;
using System.Runtime.InteropServices;
public class JdFocusSearch {
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr handle);
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr handle);
}
'@
$jdWindow = (Get-Process -Id $jdBrowserProcess.ProcessId).MainWindowHandle
if ([JdFocusSearch]::IsIconic($jdWindow)) { throw 'Browser is minimized; no keys sent.' }
[JdFocusSearch]::SetForegroundWindow($jdWindow) | Out-Null
Start-Sleep -Milliseconds 500
if ([JdFocusSearch]::GetForegroundWindow() -ne $jdWindow) { throw 'Browser is not foreground; no keys sent.' }
$jdKeys = New-Object -ComObject WScript.Shell
$jdKeys.SendKeys('^a')
