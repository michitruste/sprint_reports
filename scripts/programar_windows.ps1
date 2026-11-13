# Crea dos tareas en el Programador de tareas de Windows:
#   - SprintReport_Inicio : martes 09:00  -> python extract.py inicio
#   - SprintReport_Cierre : martes 17:30  -> python extract.py cierre
# Uso (PowerShell, desde cualquier carpeta):
#   powershell -ExecutionPolicy Bypass -File scripts\programar_windows.ps1
# Para cambiar día/hora edita las variables de abajo y vuelve a ejecutar.
# Si tus sprints son de 2 semanas cambia $Semanas = 2.

$Dia      = "Tuesday"
$HoraIni  = "09:00"
$HoraFin  = "17:30"
$Semanas  = 1

$Proyecto = Split-Path -Parent $PSScriptRoot
$Python   = Join-Path $Proyecto ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = (Get-Command python).Source }

foreach ($t in @(@{Nombre="SprintReport_Inicio"; Tipo="inicio"; Hora=$HoraIni},
                 @{Nombre="SprintReport_Cierre"; Tipo="cierre"; Hora=$HoraFin})) {
    $accion  = New-ScheduledTaskAction -Execute $Python -Argument "extract.py $($t.Tipo)" -WorkingDirectory $Proyecto
    $trigger = New-ScheduledTaskTrigger -Weekly -WeeksInterval $Semanas -DaysOfWeek $Dia -At $t.Hora
    $config  = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries
    Register-ScheduledTask -TaskName $t.Nombre -Action $accion -Trigger $trigger -Settings $config -Force | Out-Null
    Write-Host "Tarea $($t.Nombre) programada: $Dia $($t.Hora) (cada $Semanas semana/s)"
}
Write-Host "Listo. Revisa/edita en 'Programador de tareas' > Biblioteca. Logs en data\logs\"
