# Controlled-impedance coupon

Use [profile.json](profile.json) with the project's actual [two-layer KiCad characterization coupon](../precompliance/characterization.kicad_pcb). TX has two separate pads. DP and DN each connect a distinct pad on J1 to its counterpart on J2. Their spacing changes through equal-length 45-degree transitions at the launches. The field calculation covers 19.8 mm of uniform copper and excludes both launch regions.

| Signal | Target | Saved copper | Refined atlc result | Mesh and boundary sensitivity |
|---|---|---|---|---|
| TX | 50 Ω ±3 Ω | 0.380 mm trace | 49.393 Ω | 0.086 Ω |
| DP/DN | 100 Ω differential ±5 Ω | Two 0.300 mm traces, 0.280 mm edge clearance | 99.973 Ω | 1.405 Ω |

Each differential conductor measured 24.182254 mm from pad center to pad center. The saved board passed KiCad DRC with zero geometry findings and zero opens. These are predictions from an ideal-conductor, quasi-static two-dimensional model. A VNA or TDR measurement of the fabricated coupon would supply measured impedance.

## Geometry and method

The adapter reads F.Cu copper thickness, dielectric thickness and permittivity, and the adjacent reference layer from the saved KiCad stackup. The supplied coupon specifies 35 µm copper and 200 µm FR-4 with relative permittivity 4.2. It omits solder mask from the stackup. If F.Mask is present, thickness and permittivity must be explicit and the solver uses a rectangular conformal coating. Record the manufacturer's actual material properties, frequency, mask, etch tolerance and copper profile when interpreting a real design.

The adapter handles isolated two-pad microstrips at any in-plane angle over a physically grounded filled zone. The centers of each pair of launch pads must align perpendicular to the common direction of travel. The two conductors must have matched path lengths and a uniform parallel section. The geometry checks and fan-in construction use local axes derived from the pad centers. Only the selected signal traces are rewritten. The adapter subtracts the actual filled ground polygon, including voids, from the entire modeled reference region and checks physical overlap with a connected ground pad on the same island. Unsupported branches, vias, nearby copper or mask artwork, or a missing ground reference produce a failed or unsupported run. Tuning preserves the original input and rejects locked traces.

atlc solves a cross-section with a positive conductor and ground for TX. The differential solve has separate positive, negative and ground conductors. Its reported `Zdiff` includes coupling between the two rails. The sweep starts at 12 pixels per dielectric height and selects up to eight candidates for reevaluation. Qualification compares the returned impedances at 24 and 36 pixels per dielectric height, with grounded side and top numerical boundaries at 9 and 10 dielectric heights. Both the final target tolerance and the allowed refinement change must pass. The solver reports the actual rasterized dimensions alongside the copper dimensions. A regression using an analytical vacuum coaxial cross-section calculated 65.266 Ω versus 65.871 Ω analytically (0.92% difference). [atlc method and line modes](https://atlc.sourceforge.net/) · [atlc manual](https://manpages.debian.org/trixie/atlc/atlc.1.en.html)

## Running

The suite looks for `BOARDLAB_ATLC`, an `atlc` executable on PATH, or the locally installed Windows binary at `%LOCALAPPDATA%\KiCadCircuitSuite\tools\atlc\atlc.exe`. The [Windows build helper](build_atlc.py) accepts a verified source archive, Git Bash and MinGW-w64 GCC. Run it with Python 3.12+ or a Python with the `tarfile` data-extraction filter. The main suite itself uses the Python bundled with KiCad.

From the repository root, run the acceptance tests on Windows.

```powershell
& 'C:/Program Files/KiCad/9.0/bin/python.exe' -m unittest discover -s tests -p 'test_impedance.py' -v
```

`tune_impedance(input_board, output_board, output_dir, config, cli=None, on_progress=None)` solves candidate cross-sections, edits the selected nets on a copy, refills zones, runs native DRC, and reloads the new copper to measure it. Only a passing candidate is published. The output PCB must be a new path. `measure_impedance(board, output_dir, config, on_progress=None)` reads the specified existing traces. Both return a structured result and write `impedance.json`. Pass a callback taking `(stage, detail)` to receive progress from the calling thread. Successful measurements also write the native atlc output and refined cross-section artwork, and successful tuning writes `impedance-drc.json`.
