# Creates three tasks in Windows Task Scheduler:
#   - SprintReport_Start : Wednesday 09:00, every 2 weeks -> python extract.py start
#   - SprintReport_Close : Tuesday 17:30, every 2 weeks   -> python extract.py close
#   - SprintReport_Mid   : Monday and Friday 16:00 of the sprint's middle week -> python extract.py mid
#   Each run extracts every team in config.yaml that has a filter or JQL (extract.py --team limits it).
# Usage (PowerShell, from any folder):
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_windows.ps1
# To change days/times, edit the variables below and run it again (it replaces both tasks).
#
# $SprintStart is the date of ANY sprint start (any past or future one): it sets which weeks the
# tasks run on when $Weeks > 1. The close runs on the last $CloseDay of each sprint.
# The mid-sprint days are taken in the week that begins on the first Monday after the sprint start
# (the middle week of a 2-week sprint); $MidDays = @() removes the mid-sprint task.
# Every task wakes the PC (WakeToRun). The start and mid-sprint tasks run late if the PC was off at
# their time (StartWhenAvailable); the close does not: it would be taken after the sprint was closed.

$SprintStart = "2026-11-25"   # a Wednesday on which a sprint started
$StartDay    = "Wednesday"
$StartTime   = "09:00"
$CloseDay    = "Tuesday"
$CloseTime   = "17:30"
$MidDays     = @("Monday", "Friday")
$MidTime     = "16:00"
$Weeks       = 2

$Project = Split-Path -Parent $PSScriptRoot
$Python  = Join-Path $Project ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = (Get-Command python).Source }

# First run of a task: the first $Day at $Time from $Desde on, moved forward whole sprints until it
# is in the future (so every later run falls on the right weeks).
function Get-FirstRun([datetime]$Desde, [string]$Day, [string]$Time) {
    $t = $Desde.Date
    while ($t.DayOfWeek -ne [System.DayOfWeek]$Day) { $t = $t.AddDays(1) }
    $t = $t.Add([timespan]$Time)
    while ($t -le (Get-Date)) { $t = $t.AddDays(7 * $Weeks) }
    return $t
}

$inicio = [datetime]::ParseExact($SprintStart, "yyyy-MM-dd", $null)
# the close is the last $CloseDay of the sprint: the first one after the sprint's last week begins
$ultimaSemana = $inicio.AddDays(7 * ($Weeks - 1) + 1)

# Remove the tasks created by older versions of this script (Spanish names) to avoid duplicates
foreach ($old in @("SprintReport_Inicio", "SprintReport_Cierre")) {
    if (Get-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $old -Confirm:$false
        Write-Host "Removed old task $old"
    }
}

foreach ($t in @(@{Name = "SprintReport_Start"; Type = "start"; Day = $StartDay; Time = $StartTime; Desde = $inicio; Late = $true},
                 @{Name = "SprintReport_Close"; Type = "close"; Day = $CloseDay; Time = $CloseTime; Desde = $ultimaSemana; Late = $false})) {
    $first    = Get-FirstRun $t.Desde $t.Day $t.Time
    $action   = New-ScheduledTaskAction -Execute $Python -Argument "extract.py $($t.Type)" -WorkingDirectory $Project
    $trigger  = New-ScheduledTaskTrigger -Weekly -WeeksInterval $Weeks -DaysOfWeek $t.Day -At $first
    $settings = if ($t.Late) { New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries }
                else         { New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries }
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host ("Task {0} scheduled: {1} {2} every {3} week/s, first run {4:yyyy-MM-dd HH:mm}{5}" -f
                $t.Name, $t.Day, $t.Time, $Weeks, $first, $(if ($t.Late) { " (runs late if missed)" } else { "" }))
}

# mid-sprint: one task with a trigger per day, all in the sprint's middle week
if ($MidDays.Count -gt 0) {
    $semanaMedia = $inicio.AddDays(1)
    while ($semanaMedia.DayOfWeek -ne [System.DayOfWeek]::Monday) { $semanaMedia = $semanaMedia.AddDays(1) }
    $triggers = foreach ($d in $MidDays) {
        $first = Get-FirstRun $semanaMedia $d $MidTime
        Write-Host ("Task SprintReport_Mid: {0} {1} every {2} week/s, first run {3:yyyy-MM-dd HH:mm}" -f $d, $MidTime, $Weeks, $first)
        New-ScheduledTaskTrigger -Weekly -WeeksInterval $Weeks -DaysOfWeek $d -At $first
    }
    $action   = New-ScheduledTaskAction -Execute $Python -Argument "extract.py mid" -WorkingDirectory $Project
    $settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries
    Register-ScheduledTask -TaskName "SprintReport_Mid" -Action $action -Trigger $triggers -Settings $settings -Force | Out-Null
} elseif (Get-ScheduledTask -TaskName "SprintReport_Mid" -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName "SprintReport_Mid" -Confirm:$false
    Write-Host "Removed task SprintReport_Mid (no mid-sprint days)"
}
Write-Host "Done. Review/edit in 'Task Scheduler' > Library. Logs in data\logs\"
