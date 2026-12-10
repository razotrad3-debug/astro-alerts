' Lance lancer.cmd sans fenetre
Set sh = CreateObject("WScript.Shell")
dossier = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.Run """" & dossier & "\lancer.cmd""", 0, False
