# Install the Marketplace Watcher app: start at logon, replace the old scheduled task, allow Tailscale.
# Run in PowerShell from the scraper folder. The firewall rule needs an elevated (admin) PowerShell.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = (Get-Command pythonw.exe).Source

Unregister-ScheduledTask -TaskName "Marketplace 4-door alerts" -Confirm:$false -ErrorAction SilentlyContinue

$action  = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$dir\run_app.pyw`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# restart within a minute if the app crashes (any non-zero exit), so alerts don't silently stop
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 `
  -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "Marketplace app" -Description "Marketplace Watcher web app on port 8787 (Tailscale)" `
  -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Marketplace app"

try {
  New-NetFirewallRule -DisplayName "Marketplace app (Tailscale)" -Direction Inbound -Protocol TCP -LocalPort 8787 `
    -RemoteAddress 100.64.0.0/10 -Action Allow -ErrorAction Stop | Out-Null
  "Firewall rule added."
} catch { "Firewall rule not added (run this script as administrator to add it): $($_.Exception.Message)" }
"Installed. Open http://localhost:8787 on this PC, or http://<pc-name>:8787 on your phone over Tailscale."
