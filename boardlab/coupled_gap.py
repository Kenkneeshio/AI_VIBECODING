"""Rebuild supported symmetric F.Cu pair launches at a requested edge gap."""
import math
from pathlib import Path


def apply_coupled_gap(board_path,crosstalk_config,gap_mm,cli=None):
    from via_suite import geometry_worker
    return geometry_worker("gap",board_path,crosstalk_config,cli=cli,gap=gap_mm)


def _apply_gap_native(board_path,crosstalk_config,gap_mm,cli):
    from crosstalk_suite import _parameters
    from impedance_suite import _lanes,_replace,_section,_segments,_stackup
    from via_suite import checked_edit

    try:
        gap=float(gap_mm)
        if not math.isfinite(gap) or gap<=0:
            raise ValueError("Pair edge gap must be a finite positive distance in mm")
        path=Path(board_path).resolve(strict=True)
        nets,parameters=_parameters(crosstalk_config)
        launch=parameters["launch_mm"]
        opt={"nets":nets}
        stack=_stackup(path,crosstalk_config)
        initial={}
        def edit(board):
            board.BuildConnectivity()
            before=_section(board,stack,opt,launch)
            axes,lanes=_lanes(board,opt)
            width=before["width_mm"]
            for lane in lanes:
                if any(abs(w-width)>1.1e-6 for _,_,w in _segments(board,axes,lane,True)):
                    raise ValueError("Pair launch and body widths must already be identical to preserve every width")
            initial.update(width_mm=width,gap_mm=before["gap_mm"])
            _replace(board,(axes,lanes),width,gap,launch)
            return dict(previous_gap_mm=before["gap_mm"],requested_gap_mm=gap,preserved_width_mm=width)
        def verify(board):
            board.BuildConnectivity()
            section=_section(board,stack,opt,launch)
            lengths=section["path_lengths_mm"]
            passed=(abs(section["width_mm"]-initial["width_mm"])<=1.1e-6 and abs(section["gap_mm"]-gap)<=4e-6
                    and max(lengths)-min(lengths)<=5e-6)
            return dict(name="coupled_gap",status="pass" if passed else "fail",section=section,
                        detail=f"Measured {section['gap_mm']:.6g} mm edge gap, {section['width_mm']:.6g} mm trace width and {max(lengths)-min(lengths):.4g} mm pair skew.")
        return checked_edit(path,edit,verify,cli)
    except Exception as exc:
        return dict(name="coupled_gap",status="error",saved=False,detail=str(exc))
