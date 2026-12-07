# Steady-state current and temperature example

The 28 × 8 mm test board connects TP1.1 to TP2.1 with three front-copper segments. The outer segments are 0.80 mm wide; an 8 mm section in the middle narrows to 0.25 mm. The fixture is an electrical/thermal coupon. It contains no schematic or device models.

From the BoardLab directory, run:

```powershell
python thermal_suite.py examples/thermal/neck.kicad_pcb --config examples/thermal/thermal.json --out runs/thermal-neck
```

The configuration sets the steady load to 1 A and the maximum rise to 20 °C. It specifies 35 µm copper on both sides of a 1.6 mm board, FR4, 25 °C ambient, and still air. For an existing board with a complete KiCad stackup, omit the two-layer stackup override. The solver uses the filled copper, pad and via geometry of the saved board. Refill copper zones before running.

The electrical solve uses triangular copper finite elements and plated barrel resistances. Joule heating feeds a separate thermal grid on each copper layer with lateral and through-board heat conduction. Copper resistivity depends on local temperature. KiPI models loss to ambient on each external face with a combined natural-convection/radiation coefficient of 10 W/(m² K), plus 3.8 W/(m² K) per m/s of airflow. It uses adiabatic board edges here. Only the selected rail carries a specified load; other copper acts as a heat spreader.

`thermal.json` in the output includes the operating hotspot, current density, voltage drop, Joule heat, rejected heat, material properties, convergence history endpoint, and current threshold bracket. `temperature-map.npz` contains the fine-grid temperature field on each layer with millimeter coordinates. `hotspot.png` presents the hottest layer.

The operating current passes when both thermal grids predict a peak rise at or below the configured limit. The second grid has 1.5 times the configured cell pitch and uses the same electrical mesh. When the grids disagree, the check fails, the report shows both rises, and `operating_mesh_agreement` is false. Reduce `grid_mm` and rerun to check convergence. For example, the 1 A neck coupon gives about 7.99 °C and 8.08 °C on the 0.125 mm and 0.1875 mm grids. A limit of 8.04 °C triggers this diagnostic.

The current-capacity search uses the fine thermal grid. A null upper bound means the fine grid met the rise limit through the tested ceiling. The report also evaluates the available bracket endpoints on the coarse grid. Each entry in `capacity_endpoint_mesh_comparison` lists the rises and whether both classify that current the same way, or records the coarse solve error. These endpoint comparisons are advisory. An independent coarse-grid capacity bracket would require its own search. Fabrication, airflow and load uncertainty require separate assessment.

The fixture measured approximately 8.0 °C peak rise at 1 A with a 20 °C threshold bracket near 1.54–1.56 A. Changing the board geometry or heat-transfer assumptions changes those results. A fuse, connector, package, trace damage, transient current or other hot components may impose a lower system limit. The prediction needs validation with a measured board for design signoff.

Run `python -m unittest discover -s tests -p test_thermal_suite.py -v` to exercise the actual solver. The tests compare a uniform strip with the analytic DC resistance and convection mean temperature, locate the hottest area in the narrow neck, bound the target current with solved passing/failing endpoints, and reject missing terminals or an excessively coarse grid.
