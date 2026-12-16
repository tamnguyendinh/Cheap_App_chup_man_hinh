Option Explicit

Dim fso, shell, scriptDir, repoRoot, pythonwPath, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoRoot = fso.GetParentFolderName(scriptDir)
pythonwPath = repoRoot & "\.venv\Scripts\pythonw.exe"

If Not fso.FileExists(pythonwPath) Then
    MsgBox "QuickCap .venv is not set up yet." & vbCrLf & _
           "Please run scripts\setup_env.ps1 first.", vbExclamation, "QuickCap"
    WScript.Quit 1
End If

shell.CurrentDirectory = repoRoot
cmd = """" & pythonwPath & """ -m quickcap"
shell.Run cmd, 0, False
WScript.Quit 0
