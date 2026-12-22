# Sign Windows files with a code-signing certificate, and check the result.
#
#   pwsh tools/sign_windows.ps1 dist\bacpro.exe
#
# The certificate comes from two environment variables, never from a file in
# the repository:
#   BACPRO_SIGN_PFX_BASE64   the .pfx file, base64
#   BACPRO_SIGN_PASSWORD     its password
#
# Neither set: nothing is signed, and the script says so and succeeds, so a
# build without a certificate still works.  Only one set, or anything wrong
# with the signature: it fails.
#
# -Untrusted is for the CI proof with a throwaway certificate: it skips the
# timestamp and accepts a certificate Windows does not trust.  Do not use it
# for a file you ship.
param(
  [Parameter(Mandatory = $true, Position = 0)][string[]]$Path,
  [string]$TimestampServer = "http://timestamp.digicert.com",
  [switch]$Untrusted
)
$ErrorActionPreference = "Stop"

$pfx = $env:BACPRO_SIGN_PFX_BASE64
$password = $env:BACPRO_SIGN_PASSWORD
if (-not $pfx -and -not $password) {
  Write-Host "::warning title=Not signed::No code-signing certificate is set, so $($Path -join ', ') is not signed. Windows SmartScreen will warn about it."
  exit 0
}
if (-not $pfx -or -not $password) {
  throw "Only one of BACPRO_SIGN_PFX_BASE64 and BACPRO_SIGN_PASSWORD is set."
}

$cert = [Security.Cryptography.X509Certificates.X509Certificate2]::new(
  [Convert]::FromBase64String($pfx), $password)
try {
  if (-not $cert.HasPrivateKey) { throw "The certificate has no private key." }
  if ($cert.NotAfter -lt (Get-Date)) { throw "The certificate expired on $($cert.NotAfter)." }
  foreach ($file in $Path) {
    if (-not (Test-Path $file)) { throw "$file does not exist." }
    $options = @{ FilePath = $file; Certificate = $cert; HashAlgorithm = "SHA256"; IncludeChain = "All" }
    # The timestamp keeps the signature valid after the certificate expires.
    if (-not $Untrusted) { $options.TimestampServer = $TimestampServer }
    Set-AuthenticodeSignature @options | Out-Null
    $signed = Get-AuthenticodeSignature -FilePath $file
    if (-not $signed.SignerCertificate -or
        $signed.SignerCertificate.Thumbprint -ne $cert.Thumbprint) {
      throw "$file does not carry this certificate's signature: $($signed.Status) $($signed.StatusMessage)"
    }
    if ($signed.Status -eq "HashMismatch") { throw "$file changed after it was signed." }
    if (-not $Untrusted) {
      if ($signed.Status -ne "Valid") { throw "${file}: $($signed.Status) $($signed.StatusMessage)" }
      if (-not $signed.TimeStamperCertificate) { throw "$file has no timestamp." }
    }
    Write-Host "Signed $file as $($cert.Subject)."
  }
} finally {
  $cert.Dispose()
}
