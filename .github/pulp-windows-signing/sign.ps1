# Signs a copy of an executable through `pulp ship sign` with the real signtool
# and a certificate that exists only in this run.
$ErrorActionPreference = 'Stop'
$cli = Get-ChildItem build -Recurse -File -Include pulp.exe, pulp-cpp.exe | Select-Object -First 1
if (-not $cli) { throw 'no CLI was built' }
"CLI: $($cli.Name)"
# The file to sign is the small fixture program: this test build's CLI is itself
# refused by the release scan.
$plain = Get-ChildItem build -Recurse -File -Filter *fake*signtool*.exe | Select-Object -First 1
if (-not $plain) { $plain = Get-ChildItem build -Recurse -File -Filter signtool.exe | Select-Object -First 1 }
if (-not $plain) { throw 'no fixture program to sign' }
"signing copies of $($plain.Name)"
$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=Pulp throwaway signing' -CertStoreLocation Cert:\CurrentUser\My
Export-Certificate -Cert $cert -FilePath throwaway.cer | Out-Null
Import-Certificate -FilePath throwaway.cer -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
New-Item -ItemType Directory -Force signed | Out-Null

function Sign($name, [string[]]$extra) {
  $file = "signed\$name.exe"
  Copy-Item $plain.FullName $file
  & $cli.FullName ship sign --path $file @extra
  if ($LASTEXITCODE -ne 0) { throw "$name`: pulp ship sign exited $LASTEXITCODE" }
  $sig = Get-AuthenticodeSignature $file
  if ($sig.Status -ne 'Valid') { throw "$name`: signature is $($sig.Status)" }
  if (-not $sig.TimeStamperCertificate) { throw "$name`: no timestamp" }
  "$name`: valid and timestamped"
  & signtool verify /pa /v $file | Select-String -Pattern 'timestamped|Hash of file|Successfully'
}

Sign 'identity' @('--identity', 'Pulp throwaway signing')
Sign 'signtool-args' @('--signtool-arg', '/sha1', '--signtool-arg', $cert.Thumbprint)
Sign 'sign-command' @('--sign-command', "signtool sign /sha1 $($cert.Thumbprint) /fd sha256 /tr http://timestamp.digicert.com /td sha256 {file}")

# Nothing to sign with must fail and leave the file unsigned.
Copy-Item $plain.FullName signed\nothing.exe
& $cli.FullName ship sign --path signed\nothing.exe
if ($LASTEXITCODE -eq 0) { throw 'signing with no identity succeeded' }
"no identity: refused"
exit 0
