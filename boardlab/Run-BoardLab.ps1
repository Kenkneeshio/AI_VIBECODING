[CmdletBinding()]
param(
  [Parameter(Mandatory,Position=0)][string]$InputFile,
  [string]$Config,
  [ValidateSet('auto','schematic','placement','routing','verification')][string]$Stage,
  [string]$Out,
  [switch]$View,
  [string]$KiCadPython = 'C:/Program Files/KiCad/9.0/bin/python.exe',
  [string]$GpuPython
)
$ErrorActionPreference='Stop'
$source=(Resolve-Path -LiteralPath $InputFile).Path
if (!$Out) {
  $id=([DateTime]::Now.ToString('yyyyMMdd-HHmmss'))+'-'+([Guid]::NewGuid().ToString('N').Substring(0,6))
  $Out=Join-Path $PSScriptRoot "runs/$id"
}
if (!$Config) {
  $default=Join-Path (Split-Path $source) 'boardlab.json'
  if (Test-Path -LiteralPath $default) {$Config=$default}
}
$saved=Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'KiCad/9.0/scripting/plugins/boardlab_suite/gpu-python.txt'
if (!$GpuPython -and (Test-Path -LiteralPath $saved)) {$GpuPython=(Get-Content -LiteralPath $saved -Raw).Trim()}
$previous=$env:BOARDPILOT_GPU_PYTHON
try {
  if ($GpuPython) {$env:BOARDPILOT_GPU_PYTHON=$GpuPython}
  $arguments=@((Join-Path $PSScriptRoot 'boardlab.py'),$source,'--out',$Out)
  if ($Config) {$arguments+=@('--config',(Resolve-Path -LiteralPath $Config).Path)}
  if ($Stage) {$arguments+=@('--stage',$Stage)}
  if ($View) {$arguments+='--view'}
  & $KiCadPython @arguments
  $status=$LASTEXITCODE
} finally {
  $env:BOARDPILOT_GPU_PYTHON=$previous
}
exit $status
