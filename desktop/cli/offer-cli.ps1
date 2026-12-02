# Native Windows client for the service embedded in the desktop application.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$temporary = $null
$client = $null
try {
    $arguments = @($args | ForEach-Object { [string]$_ })
    if (!$arguments.Count) { $arguments = @('status') }
    if ($arguments -contains '--help' -or $arguments[0] -eq 'help') {
        @{ok=$true;data=@{name='offer-cli';embedded=$true;requires_running_app=$true;commands='capabilities | status | platforms | media | boss | candidates | people';options='--pretty --dry-run --apply';settings='Settings > Local AI access';mutations='Preview by default; --apply requires task control'}} | ConvertTo-Json -Depth 6 -Compress
        exit 0
    }
    $root = if ($env:OFFER_DESKTOP_DATA) { $env:OFFER_DESKTOP_DATA } else { Join-Path $env:LOCALAPPDATA 'OfferDesktop' }
    $file = Join-Path $root 'ai-cli.json'
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw 'Local AI access is off. Keep the application signed in and enable it in Settings > Local AI access.' }
    if ((Get-Item -LiteralPath $file).Length -gt 16384) { throw 'Invalid local CLI discovery file.' }
    $connection = Get-Content -LiteralPath $file -Encoding UTF8 -Raw | ConvertFrom-Json
    $endpoint = [Uri]$connection.endpoint
    if ($connection.version -ne 1 -or $connection.protection -ne 'windows-dpapi-current-user' -or
        $endpoint.Scheme -ne 'http' -or $endpoint.Host -ne '127.0.0.1' -or $endpoint.Port -lt 1 -or
        $endpoint.UserInfo -or $endpoint.AbsolutePath -ne '/api/desktop/local-cli' -or $endpoint.Query -or $endpoint.Fragment) { throw 'Invalid local CLI endpoint.' }
    Add-Type -AssemblyName System.Security
    Add-Type -AssemblyName System.Net.Http
    $secret = [Text.Encoding]::ASCII.GetString([Security.Cryptography.ProtectedData]::Unprotect(
        [Convert]::FromBase64String($connection.credential), [Text.Encoding]::ASCII.GetBytes('offer-desktop-cli-v1'),
        [Security.Cryptography.DataProtectionScope]::CurrentUser))
    if ($secret -notmatch '^[a-f0-9]{64}$') { throw 'Invalid local CLI credential.' }
    $output = $null
    for ($i=0; $i -lt $arguments.Count; $i++) {
        if ($arguments[$i] -eq '--output' -and $i+1 -lt $arguments.Count) { $output=$arguments[++$i] }
        elseif ($arguments[$i].StartsWith('--output=')) { $output=$arguments[$i].Substring(9) }
    }
    if ($output) {
        $output = [IO.Path]::GetFullPath($output)
        if ([IO.File]::Exists($output) -or [IO.Directory]::Exists($output)) { throw 'Output file already exists.' }
        if (![IO.Directory]::Exists([IO.Path]::GetDirectoryName($output))) { throw 'Output directory does not exist.' }
    }
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.UseProxy = $false
    $handler.AllowAutoRedirect = $false
    $client = [Net.Http.HttpClient]::new($handler)
    $client.Timeout = [TimeSpan]::FromSeconds(75)
    $client.MaxResponseContentBufferSize = 33554432
    $client.DefaultRequestHeaders.Authorization = [Net.Http.Headers.AuthenticationHeaderValue]::new('Bearer', $secret)
    $body = @{argv=@($arguments)} | ConvertTo-Json -Compress -Depth 5
    $content = [Net.Http.StringContent]::new($body, [Text.Encoding]::UTF8, 'application/json')
    $response = $client.PostAsync($endpoint.AbsoluteUri+'/execute', $content).GetAwaiter().GetResult()
    $bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
    if ($bytes.Length -gt 33554432) { throw 'Response limit exceeded.' }
    $code = if ($response.Headers.Contains('X-Offer-Exit-Code')) { [int](@($response.Headers.GetValues('X-Offer-Exit-Code'))[0]) } elseif ($response.IsSuccessStatusCode) { 0 } else { 5 }
    if ($response.Content.Headers.ContentType.MediaType -eq 'text/csv' -and $response.IsSuccessStatusCode) {
        if (!$output) { throw 'CSV export requires --output.' }
        $temporary = Join-Path ([IO.Path]::GetDirectoryName($output)) ('.offer-cli-'+[Guid]::NewGuid().ToString('N')+'.tmp')
        [IO.File]::WriteAllBytes($temporary, $bytes)
        [IO.File]::Move($temporary, $output)
        $temporary = $null
        @{ok=$true;data=@{path=$output;bytes=$bytes.Length}} | ConvertTo-Json -Compress
    } else {
        $text = [Text.Encoding]::UTF8.GetString($bytes)
        $null = $text | ConvertFrom-Json
        [Console]::Out.WriteLine($text)
    }
    exit $code
} catch {
    @{ok=$false;error=@{code='local_cli_unavailable';message='Local AI command failed. Check application login, AI access switches and output path. A submitted operation may already have completed; query tasks before retrying.'}} | ConvertTo-Json -Compress
    exit 3
} finally {
    if ($client) { $client.Dispose() }
    if ($temporary -and [IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
}
