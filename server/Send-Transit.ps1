[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Folder,
    [Parameter(Mandatory)][ValidateSet('상태','정지','이동','준비','공급 선반에서 우유 가지고 우유 선반에 둬','초기화','서버 종료')][string]$Command,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Destination,
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$AfterOrder,
    [ValidatePattern('^[1-9][0-9]*$')][string]$Slot
)
$ErrorActionPreference='Stop'
if ($Command -eq '준비') {
    if (!$Destination -or !$Slot) {throw 'Use 준비 with -Destination and -Slot'}
} elseif ($Slot) {throw 'Use -Slot only with 준비'}
$cfg=Get-Content -LiteralPath (Join-Path $Folder 'session.json') -Raw -Encoding utf8 | ConvertFrom-Json
$base='http://127.0.0.1:'+([int]$cfg.editor_port)
if ($Command -eq '상태') {
    Invoke-RestMethod -Uri "$base/status" -TimeoutSec 3
    return
}
$headers=@{}
if ($Command -ne '정지') {
    $token=Get-Content -LiteralPath (Join-Path $Folder 'local.key') -Raw -Encoding ascii
    $headers['X-Transit-Key']=$token.Trim()
}
$message=$Command
if ($Command -eq '준비') {
    $message="준비 $Destination $Slot"
    if ($AfterOrder) {$message+=" $AfterOrder"}
} elseif ($Destination -or $AfterOrder) {
    if ($Command -ne '이동' -or !$Destination) {throw 'Use 이동 with a destination'}
    $message="이동 $Destination"
    if ($AfterOrder) {$message+=" $AfterOrder"}
}
$bytes=[Text.Encoding]::UTF8.GetBytes((@{command=$message}|ConvertTo-Json -Compress))
Invoke-RestMethod -Uri "$base/command" -Method Post -ContentType 'application/json' -Headers $headers -Body $bytes -TimeoutSec 4
