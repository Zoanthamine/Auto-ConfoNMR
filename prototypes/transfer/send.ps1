# PowerShell 7 prototype. The caller selects a regular local synthetic archive.
param(
    [Parameter(Mandatory=$true)][string]$Archive,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{64}$')][string]$ExpectedSha256,
    [ValidateRange(0,8589934592)][long]$CancelAfter = 0,
    [ValidateRange(1,8589934592)][long]$SpaceLimit = 8589934592
)
$ErrorActionPreference = 'Stop'
$inputFile = Get-Item -LiteralPath $Archive
if (($inputFile.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -or
    $inputFile.PSIsContainer -or $inputFile.Length -le 0 -or $inputFile.Length -gt 8589934592 -or
    $inputFile.FullName -notmatch '^[A-Za-z]:\\') { throw 'Expected a regular local file' }
$tool = Join-Path $PSScriptRoot 'receive.sh'
if ($tool -notmatch '^[A-Za-z]:\\') { throw 'A mounted drive is required' }
$receiver = '/mnt/' + $tool.Substring(0,1).ToLowerInvariant() + $tool.Substring(2).Replace('\','/')
$start = [System.Diagnostics.ProcessStartInfo]::new()
$start.FileName = Join-Path ([Environment]::SystemDirectory) 'wsl.exe'
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.RedirectStandardInput = $true
$start.RedirectStandardOutput = $true
foreach ($arg in @('-d','Ubuntu','--cd','/tmp','--exec','/usr/bin/env','-i','/bin/bash',
                    '--noprofile','--norc',$receiver,$inputFile.Length,$ExpectedSha256,$SpaceLimit)) {
    $start.ArgumentList.Add([string]$arg)
}
$stream = [IO.File]::Open($inputFile.FullName,'Open','Read','Read')
$proc = [Diagnostics.Process]::new()
try {
    $proc.StartInfo = $start
    if (-not $proc.Start()) { throw 'No receiver' }
    $firstLine = $proc.StandardOutput.ReadLine()
    $sent = 0L
    if ($firstLine -match '^ready [0-9]+$') {
        $remaining = $stream.Length
        if ($CancelAfter -gt 0) { $remaining = [Math]::Min($remaining, $CancelAfter) }
        $buffer = [byte[]]::new(1048576)
        while ($remaining -gt 0) {
            $n = $stream.Read($buffer,0,[int][Math]::Min($remaining,[long]$buffer.Length))
            if ($n -le 0) { throw 'Unexpected source EOF' }
            $proc.StandardInput.BaseStream.Write($buffer,0,$n)
            $remaining -= $n
            $sent += $n
        }
        $proc.StandardInput.Close()
        $line = $proc.StandardOutput.ReadLine()
    } else {
        $line = $firstLine
    }
    if (-not $proc.WaitForExit(30000)) { throw 'Receipt unconfirmed' }
    if ($line -notmatch '^(space|rejected|verified) ([0-9]+) ([0-9]+) ([01]) (-|[a-f0-9]{64})$') {
        throw 'Unsupported receipt'
    }
    $result = [ordered]@{ state=$Matches[1]; available=[long]$Matches[2]; received=[long]$Matches[3];
        activated=[int]$Matches[4]; digest=$Matches[5]; sent=$sent; receiver_exit=$proc.ExitCode }
    if ($result.received -ne $sent -or
       ($result.state -eq 'verified' -and ($proc.ExitCode -ne 0 -or $result.digest -cne $ExpectedSha256 -or
        $result.activated -ne 1 -or $sent -ne $stream.Length)) -or
       ($result.state -ne 'verified' -and ($proc.ExitCode -eq 0 -or $result.activated -ne 0))) {
        throw 'Inconsistent receipt'
    }
    $result | ConvertTo-Json -Compress
    exit $proc.ExitCode
} finally {
    $stream.Dispose()
    $proc.Dispose()
}
