using namespace System.Security.Cryptography
using namespace System.Security.Cryptography.X509Certificates
param([Parameter(Mandatory)][string]$OutputDir,
      [string]$BrokerIP='127.0.0.1', [int]$Port=28949, [int]$EditorPort=18766,
      [string]$ReceiverCsr, [DateTimeOffset]$DeviceTime=[DateTimeOffset]::UtcNow,
      [switch]$TeamServe, [string[]]$Stops, [ValidateSet('01','02')][string]$Slot='01')
$ErrorActionPreference='Stop'
if (!$TeamServe -and $PSBoundParameters.ContainsKey('Slot')) {throw 'Use -Slot with -TeamServe only'}
$robotId='physical-' + $Slot.Substring(1)
if (($BrokerIP -ne '127.0.0.1') -and !$ReceiverCsr) {throw 'Field sessions require the device CSR'}
if (Test-Path -LiteralPath $OutputDir) {throw 'Use a fresh folder'}
if ($PSBoundParameters.ContainsKey('Stops') -and (!$TeamServe -or $Stops.Count -lt 1 -or $Stops.Count -gt 2)) {
    throw 'Use -TeamServe with one destination or two ordered stops'
}
$session=[Convert]::ToHexString([RandomNumberGenerator]::GetBytes(8)).ToLowerInvariant()
$ip=[IPAddress]::Parse($BrokerIP)
$folder=(New-Item -ItemType Directory -Path $OutputDir).FullName
function Save-TransitFile([string]$Name,[string]$Value) {
    [IO.File]::WriteAllText((Join-Path $folder $Name),$Value+"`n")
}
function New-TransientRequest([string]$Name) {
    $key=[ECDsa]::Create([ECCurve+NamedCurves]::nistP256)
    if ($Name -ne 'ca') {Save-TransitFile "$Name.key" $key.ExportPkcs8PrivateKeyPem()}
    return [CertificateRequest]::new("CN=$Name",$key,[HashAlgorithmName]::SHA256)
}
$from=[DateTimeOffset]::UtcNow.AddMinutes(-5)
$deviceFrom=$DeviceTime.AddMinutes(-5)
if ($deviceFrom -gt $from) {$deviceFrom=$from}
$end=[DateTimeOffset]::UtcNow.AddHours(12)
$root=New-TransientRequest ca
$root.CertificateExtensions.Add([X509BasicConstraintsExtension]::new($true,$true,0,$true))
$root.CertificateExtensions.Add([X509KeyUsageExtension]::new([X509KeyUsageFlags]::KeyCertSign,$true))
$ca=$root.CreateSelfSigned($deviceFrom,$end)
Save-TransitFile ca.crt $ca.ExportCertificatePem()
foreach ($name in 'broker','server','receiver') {
    if ($name -eq 'receiver' -and $ReceiverCsr) {
        $req=[CertificateRequest]::LoadSigningRequestPem((Get-Content -Raw -LiteralPath $ReceiverCsr),[HashAlgorithmName]::SHA256)
        if ($req.SubjectName.Name -ne 'CN=receiver') {throw 'Unexpected device identity'}
    } else { $req=New-TransientRequest $name }
    $oids=[OidCollection]::new()
    $begin=$from
    if ($name -eq 'broker') {
        $begin=$deviceFrom
        $san=[SubjectAlternativeNameBuilder]::new()
        $san.AddIpAddress($ip)
        $req.CertificateExtensions.Add($san.Build())
        $null=$oids.Add([Oid]::new('1.3.6.1.5.5.7.3.1'))
    } else { $null=$oids.Add([Oid]::new('1.3.6.1.5.5.7.3.2')) }
    $req.CertificateExtensions.Add([X509EnhancedKeyUsageExtension]::new($oids,$false))
    $req.CertificateExtensions.Add([X509BasicConstraintsExtension]::new($false,$false,0,$true))
    $cert=$req.Create($ca,$begin,$end,[RandomNumberGenerator]::GetBytes(16))
    Save-TransitFile "$name.crt" $cert.ExportCertificatePem()
}
$ca.Dispose()
$settings=@{host=$ip.ToString();port=$Port;editor_port=$EditorPort;session=$session}
if ($TeamServe) { $settings.slot=$Slot; $settings.robot_id=$robotId }
if ($Stops) { $settings.stops=$Stops }
Save-TransitFile session.json ($settings|ConvertTo-Json -Compress)
Save-TransitFile mosquitto.conf @"
listener $Port $ip
allow_anonymous false
persistence false
cafile ca.crt
certfile broker.crt
keyfile broker.key
tls_version tlsv1.2
require_certificate true
use_identity_as_username true
acl_file transit.acl
"@
if ($TeamServe) {
    Save-TransitFile transit.acl @"
user server
topic read agv/$robotId/state
topic read agv/$robotId/event
topic read agv/$robotId/obs
topic read agv/$robotId/conn
topic write agv/$robotId/order
topic write agv/$robotId/hold
user receiver
topic write agv/$robotId/state
topic write agv/$robotId/event
topic write agv/$robotId/obs
topic write agv/$robotId/conn
topic read agv/$robotId/order
topic read agv/$robotId/hold
"@
    $relay=Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'tools/charge_tls.py')
    Save-TransitFile relay.py ($relay.Replace('__BROKER_IP__',$ip.ToString()).Replace('__BROKER_PORT__',[string]$Port))
    Compress-Archive -LiteralPath "$folder/ca.crt","$folder/receiver.crt","$folder/relay.py" -DestinationPath "$folder/tls.zip"
} else {
    Save-TransitFile transit.acl @"
user server
topic read transit/$session/progress
topic write transit/$session/order
topic write transit/$session/permit
topic write transit/$session/stop
user receiver
topic write transit/$session/progress
topic read transit/$session/order
topic read transit/$session/permit
topic read transit/$session/stop
"@
}
Write-Output $folder
