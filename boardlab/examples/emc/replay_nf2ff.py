"""Independently reconstruct the example's absolute field from native openEMS files."""
import argparse
import json
import math
from pathlib import Path

import h5py
import numpy as np


def field_per_amp(directory):
    time,current=np.loadtxt(directory/"port_it_1",comments="%",unpack=True)
    with h5py.File(directory/"nf2ff.h5") as hdf:
        frequencies=hdf["nf2ff"].attrs["Frequency"]
        radius=float(hdf["Mesh/r"][0])
        rows=[]
        for index,hz in enumerate(frequencies):
            # openEMS uses a single-sided transform for a Gaussian excitation pulse.
            port=abs(2*(time[1]-time[0])*np.sum(current*np.exp(-2j*np.pi*hz*time)))
            e_theta=hdf[f"nf2ff/E_theta/FD/f{index}"][:]
            e_phi=hdf[f"nf2ff/E_phi/FD/f{index}"][:]
            magnitude=np.hypot(abs(e_theta),abs(e_phi))
            ti,pi=np.unravel_index(np.argmax(magnitude),magnitude.shape)
            rows.append(dict(hz=float(hz),distance_m=radius,port_spectrum_abs=float(port),
                             transfer_v_per_m_per_a=float(magnitude[ti,pi])/port,
                             theta_deg=round(math.degrees(hdf["Mesh/theta"][ti]),4),
                             phi_deg=round(math.degrees(hdf["Mesh/phi"][pi]),4)))
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current-rms-a",type=float,default=.0001)
    parser.add_argument("--limit-dbuv-m",type=float,default=65)
    args=parser.parse_args()
    if not math.isfinite(args.current_rms_a) or args.current_rms_a<=0 or not math.isfinite(args.limit_dbuv_m):
        parser.error("Supply a positive finite RMS current and a finite design limit")
    folder=Path(__file__).resolve().parent/"verification"
    coarse,fine=[field_per_amp(folder/mesh) for mesh in ("coarse","fine")]
    for row,previous in zip(fine,coarse):
        row["current_rms_a"]=args.current_rms_a
        row["dbuv_m"]=20*math.log10(row["transfer_v_per_m_per_a"]*args.current_rms_a*1e6)
        row["coarse_dbuv_m"]=20*math.log10(previous["transfer_v_per_m_per_a"]*args.current_rms_a*1e6)
        row["limit_dbuv_m"]=args.limit_dbuv_m
        row["margin_db"]=args.limit_dbuv_m-row["dbuv_m"]
        row["worst_mesh_margin_db"]=args.limit_dbuv_m-max(row["dbuv_m"],row["coarse_dbuv_m"])
        row["mesh_delta_db"]=abs(20*math.log10(row["transfer_v_per_m_per_a"]/previous["transfer_v_per_m_per_a"]))
    passed=all(row["worst_mesh_margin_db"]>=0 for row in fine)
    print(json.dumps(dict(mask_status="pass" if passed else "fail",lines=fine),indent=2,allow_nan=False))
    return 0 if passed else 2


if __name__=="__main__":
    raise SystemExit(main())
