# Register ONE self-healing Windows scheduled task for invest-agent.
#
# InvestAgent-AutoRun fires at logon (+2 min), on wake from sleep (+2 min), and at 08:30 daily.
# Each trigger runs `invest_agent autorun`, which only does what is due:
#   - With DAILY_DIGEST_ENABLED=false, it generates and emails the full weekly AI report
#     once per week as soon as the PC is turned on (and exits immediately on other days).
# Output is logged to data/autorun.log.

$ErrorActionPreference = "Stop"

$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonW = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$TaskName = "InvestAgent-AutoRun"
$UserId = "$env:USERDOMAIN\$env:USERNAME"

if (-not (Test-Path $PythonW)) {
    throw "Virtual environment pythonw not found at $PythonW. Run setup first."
}

# Remove the old separate tasks (and any previous AutoRun) before registering
foreach ($old in @("InvestAgent-DailyAlerts", "InvestAgent-MonthlyReport", "InvestAgent-WeeklyReport", $TaskName)) {
    Unregister-ScheduledTask -TaskName $old -Confirm:$false -ErrorAction SilentlyContinue
}

$StartBoundary = (Get-Date).Date.AddHours(8).AddMinutes(30).ToString("s")

# Wake-from-sleep event (System log, Power-Troubleshooter, event 1)
$WakeQuery = "<QueryList><Query Id=`"0`" Path=`"System`"><Select Path=`"System`">*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select></Query></QueryList>"
$WakeQueryXml = [System.Security.SecurityElement]::Escape($WakeQuery)

$Xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Weekly full AI investment report (runs once per week when PC is on).</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>$StartBoundary</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>$UserId</UserId>
      <Delay>PT2M</Delay>
    </LogonTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>$WakeQueryXml</Subscription>
      <Delay>PT2M</Delay>
    </EventTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$UserId</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <WakeToRun>true</WakeToRun>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
    <RestartOnFailure>
      <Interval>PT15M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$PythonW</Command>
      <Arguments>-m invest_agent autorun</Arguments>
      <WorkingDirectory>$ProjectDir</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

Register-ScheduledTask -TaskName $TaskName -Xml $Xml -Force | Out-Null

Write-Host "Registered scheduled task: $TaskName"
Write-Host "  Triggers: at logon (+2 min), on wake from sleep (+2 min), daily 08:30"
Write-Host "  Behavior: runs full AI report once per week whenever PC is on; exits immediately otherwise"
Write-Host "  Log:      $ProjectDir\data\autorun.log"
