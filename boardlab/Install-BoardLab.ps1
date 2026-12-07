[CmdletBinding()]
param(
  [string]$Plugins = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'KiCad/9.0/scripting/plugins'),
  [string]$GpuPython,
  [switch]$InstallSkill
)
$ErrorActionPreference = 'Stop'
$dest = Join-Path $Plugins 'boardlab_suite'
$files = @(
  'boardlab.py', 'timeline.py', 'viewer.html', 'route_board.py', 'synthesize.py',
  'sim_suite.py', 'field_suite.py', 'em_suite.py', 'em_nf2ff.py', 'emissions_masks.py',
  'ltspice_suite.py', 'emi_suite.py', 'immunity_suite.py', 'impedance_suite.py', 'thermal_suite.py',
  'ground_loop_suite.py', 'ground_bond_scan.py', 'ground_noise_suite.py', 'crosstalk_suite.py',
  'optimizer_suite.py', 'schematic_stage.py', 'placement_suite.py', 'via_suite.py', 'coupled_gap.py',
  'manufacturing_common.py', 'dfm_suite.py', 'dft_suite.py', 'worker_process.py', 'headless_runtime.py',
  'altium_project.py', 'altium_schematic.py', 'altium_pcb.py', 'altium_writeback.py', 'altium_ole.py', 'altium_cfb.py',
  'altium_links.py', 'Write-BoardLabAltium.ps1',
  'plugin/__init__.py', 'plugin/action.py'
)
foreach ($file in $files) {
  if (!(Test-Path -LiteralPath (Join-Path $PSScriptRoot $file) -PathType Leaf)) {
    throw "Required BoardLab file missing: $file"
  }
}
$vendorSource=Join-Path $PSScriptRoot 'vendor/altium'
$vendorFiles=@('olefile-0.47-py2.py3-none-any.whl','schdoc-reader-8be18f0.zip','SCHEMATIC-READER.md','PCB-READER-WRITER.md')
foreach ($file in $vendorFiles) {
  if (!(Test-Path -LiteralPath (Join-Path $vendorSource $file) -PathType Leaf)) {
    throw "Required Altium dependency missing: $file"
  }
}
if ($GpuPython) {
  $gpu = (Resolve-Path -LiteralPath $GpuPython).Path
}
New-Item -ItemType Directory -Force $dest | Out-Null
foreach ($file in $files) {
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $dest -Force
}
$vendorDest=Join-Path $dest 'vendor/altium'
New-Item -ItemType Directory -Force $vendorDest | Out-Null
foreach ($file in $vendorFiles) {
  Copy-Item -LiteralPath (Join-Path $vendorSource $file) -Destination $vendorDest -Force
}
if ($GpuPython) {
  [IO.File]::WriteAllText((Join-Path $dest 'gpu-python.txt'), $gpu)
}
[IO.File]::WriteAllText((Join-Path $dest 'suite-root.txt'), $PSScriptRoot)
Write-Output "Installed BoardLab in $dest"
if ($InstallSkill) {
  $skillsRoot = if ($env:CODEX_HOME) { Join-Path $env:CODEX_HOME 'skills' } else { Join-Path $env:USERPROFILE '.codex/skills' }
  $skillPath = Join-Path $skillsRoot 'kicad-boardlab'
  New-Item -ItemType Directory -Force (Join-Path $skillPath 'agents') | Out-Null
  foreach ($resource in 'SKILL.md','agents/openai.yaml') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "skills/kicad-boardlab/$resource") -Destination (Join-Path $skillPath $resource) -Force
  }
  Write-Output "Installed Codex skill in $skillPath"
}
