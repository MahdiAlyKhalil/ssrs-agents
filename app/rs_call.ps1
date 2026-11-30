# Fixed helper: POST one SOAP envelope to an SSRS endpoint with THIS Windows account (NTLM, no stored password).
# Called only by app\ssrs.py. Body and response go through files to keep bytes exact (no PowerShell re-encoding).
param([string]$Url, [string]$Action, [string]$In, [string]$Out)
$ErrorActionPreference = 'Stop'
try {
  $r = Invoke-WebRequest -UseBasicParsing -UseDefaultCredentials -Method Post -Uri $Url -InFile $In `
       -ContentType 'text/xml; charset=utf-8' -Headers @{ SOAPAction = "`"$Action`"" } -TimeoutSec 120
  [IO.File]::WriteAllBytes($Out, $r.RawContentStream.ToArray())
  Write-Output $r.StatusCode
} catch {
  $resp = $_.Exception.Response
  if ($resp -ne $null) {
    # PS 5.1 has usually consumed the error body already; it is then in ErrorDetails.Message
    $bytes = @()
    try { $ms = New-Object IO.MemoryStream; $resp.GetResponseStream().CopyTo($ms); $bytes = $ms.ToArray() } catch {}
    if ($bytes.Length -eq 0 -and $_.ErrorDetails -and $_.ErrorDetails.Message) {
      $bytes = [Text.Encoding]::UTF8.GetBytes($_.ErrorDetails.Message)
    }
    [IO.File]::WriteAllBytes($Out, [byte[]]$bytes)
    Write-Output ([int]$resp.StatusCode)
  } else {
    [IO.File]::WriteAllText($Out, $_.Exception.Message)
    Write-Output 0
  }
}
