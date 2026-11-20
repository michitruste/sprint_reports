# Creates two tasks in Windows Task Scheduler:
#   - SprintReport_Start : Tuesday 09:00  -> python extract.py start
#   - SprintReport_Close : Tuesday 17:30  -> python extract.py close
#   Each run extracts every team in config.yaml that has a filter or JQL (extract.py --team limits it).
# Usage (PowerShell, from any folder):
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_windows.ps1
# To change day/time, edit the variables below and run it again.
# If your sprints last 2 weeks, set $Weeks = 2.

$Day       = "Tuesday"
$StartTime = "09:00"
$CloseTime = "17:30"
$Weeks     = 1

$Project = Split-Path -Parent $PSScriptRoot
$Python  = Join-Path $Project ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = (Get-Command python).Source }

# Remove the tasks created by older versions of this script (Spanish names) to avoid duplicates
foreach ($old in @("SprintReport_Inicio", "SprintReport_Cierre")) {
    if (Get-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $old -Confirm:$false
        Write-Host "Removed old task $old"
    }
}

foreach ($t in @(@{Name="SprintReport_Start"; Type="start"; Time=$StartTime},
                 @{Name="SprintReport_Close"; Type="close"; Time=$CloseTime})) {
    $action   = New-ScheduledTaskAction -Execute $Python -Argument "extract.py $($t.Type)" -WorkingDirectory $Project
    $trigger  = New-ScheduledTaskTrigger -Weekly -WeeksInterval $Weeks -DaysOfWeek $Day -At $t.Time
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "Task $($t.Name) scheduled: $Day $($t.Time) (every $Weeks week/s)"
}
Write-Host "Done. Review/edit in 'Task Scheduler' > Library. Logs in data\logs\"
