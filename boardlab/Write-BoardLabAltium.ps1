[CmdletBinding()]
param(
  [Parameter(Mandatory)][string]$Run,
  [Parameter(Mandatory)][string]$Out,
  [string]$Board,
  [string]$Schematic,
  [string]$KiCadPython='C:/Program Files/KiCad/9.0/bin/python.exe'
)
$ErrorActionPreference='Stop'
$arguments=@((Join-Path $PSScriptRoot 'altium_project.py'),'--run',$Run,'--out',$Out)
if ($Board) {$arguments+=@('--pcb',$Board)}
if ($Schematic) {$arguments+=@('--schematic',$Schematic)}
& $KiCadPython @arguments
exit $LASTEXITCODE
