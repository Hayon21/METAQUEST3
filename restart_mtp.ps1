# Restart the active MTP (WPD) device node to clear a stuck "connecting device" state.
$ErrorActionPreference = 'Continue'

$dev = Get-PnpDevice -PresentOnly | Where-Object { $_.Class -eq 'WPD' -and $_.Status -eq 'OK' } | Select-Object -First 1
if (-not $dev) {
    Write-Output 'NO_ACTIVE_MTP'
    exit 0
}

Write-Output ("Restarting: " + $dev.FriendlyName + " [" + $dev.InstanceId + "]")

Disable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3
Enable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false -ErrorAction SilentlyContinue

Start-Sleep -Seconds 3
$after = Get-PnpDevice -PresentOnly | Where-Object { $_.Class -eq 'WPD' } | Select-Object Status, FriendlyName
Write-Output 'AFTER_RESTART'
$after | Format-Table -AutoSize
