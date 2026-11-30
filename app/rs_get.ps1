# Fixed helper: GET one report-server URL (URL access = running a report) with THIS Windows account (NTLM).
# Called only by app\ssrs.py render(). Read-only: it only executes/renders a report.
param([string]$Url, [string]$Out)
$ErrorActionPreference = 'Stop'
try {
  $r = Invoke-WebRequest -UseBasicParsing -UseDefaultCredentials -Method Get -Uri $Url -TimeoutSec 600
  [IO.File]::WriteAllBytes($Out, $r.RawContentStream.ToArray())
  Write-Output $r.StatusCode
} catch {
  $resp = $_.Exception.Response
  $bytes = @()
  if ($resp -ne $null) {
    try { $ms = New-Object IO.MemoryStream; $resp.GetResponseStream().CopyTo($ms); $bytes = $ms.ToArray() } catch {}
  }
  if ($bytes.Length -eq 0) {
    $msg = if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $_.ErrorDetails.Message } else { $_.Exception.Message }
    $bytes = [Text.Encoding]::UTF8.GetBytes($msg)
  }
  [IO.File]::WriteAllBytes($Out, [byte[]]$bytes)
  if ($resp -ne $null) { Write-Output ([int]$resp.StatusCode) } else { Write-Output 0 }
}
