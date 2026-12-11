' Home Fleet Monitor — silent agent launcher for Windows secondary nodes.
'
' Starts a headless agent (collectors + /api/v2/telemetry only) with no console
' window, appending output to %LOCALAPPDATA%\HomeFleetMonitor\agent.log.
' Extra arguments are passed through, e.g.:
'   wscript start_windows_silent.vbs --name "Windows Rig" --port 5000
Option Explicit

Dim shell, fso, baseDir, pythonExe, logDir, logFile, commandLine, extra
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonExe = baseDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pythonExe) Then
    pythonExe = baseDir & "\.venv\Scripts\python.exe"
End If
If Not fso.FileExists(pythonExe) Then
    MsgBox "Home Fleet Monitor: no virtual environment found." & vbCrLf & _
           "Run setup_windows.bat first.", 16, "Home Fleet Monitor"
    WScript.Quit 1
End If

extra = ""
Dim i
For i = 0 To WScript.Arguments.Count - 1
    extra = extra & " " & WScript.Arguments(i)
Next

logDir = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\HomeFleetMonitor"
If Not fso.FolderExists(logDir) Then
    fso.CreateFolder logDir
End If
logFile = logDir & "\agent.log"

shell.CurrentDirectory = baseDir
commandLine = "cmd /c """"" & pythonExe & """ -m home_fleet_monitor.main --agent --no-browser" & extra & " >> """ & logFile & """ 2>&1"""
shell.Run commandLine, 0, False
