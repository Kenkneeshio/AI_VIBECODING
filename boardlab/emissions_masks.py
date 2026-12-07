"""Numeric engineering screens for resolved CW tones. Neither a receiver nor a compliance test."""
import copy
import math

ECFR="https://www.ecfr.gov/current/title-47/chapter-I/subchapter-A/part-15/subpart-B/"


def conducted_limit(hz, quasi_peak):
    if not 150_000<=hz<=30_000_000:
        raise ValueError("15.107(a) conducted mask covers 150 kHz through 30 MHz")
    if hz<500_000:
        average=56-10*math.log(hz/150_000)/math.log(500_000/150_000)
    else:
        average=46 if hz<=5_000_000 else 50
    return average+(10 if quasi_peak else 0)


def radiated_limit(hz):
    if not 30e6<=hz<=960e6:
        raise ValueError("This 15.109(a) 3 m screen covers 30 through 960 MHz")
    microvolts_per_m=100 if hz<=88e6 else 150 if hz<=216e6 else 200
    return 20*math.log10(microvolts_per_m)


def resolve_masks(config):
    """Populate limits in a private copy; reject ambiguous user and preset limits."""
    cfg=copy.deepcopy(config)
    references={}
    for section,key in (("conducted","limit_dbuv"),("radiated","limit_dbuv_m")):
        opts=cfg.get(section,{})
        name=opts.get("mask")
        if name is None:
            references[section]={"mask":"Project-supplied spot limits"}
            continue
        if section=="conducted":
            if name not in ("fcc_15_107a_average","fcc_15_107a_qp"):
                raise ValueError(f"Unknown conducted emissions mask: {name}")
            if opts.get("port_type")!="ac_mains" or not math.isclose(float(opts.get("lisn_l_h",0)),50e-6) or float(opts.get("receiver_ohm",0))!=50:
                raise ValueError("The 15.107(a) screen requires an AC mains port, a 50 µH LISN and a 50 Ω receiver")
            limit=lambda hz:conducted_limit(hz,name=="fcc_15_107a_qp")
            url=ECFR+"section-15.107"
        else:
            if name!="fcc_15_109a_3m" or float(opts.get("distance_m",0))!=3:
                raise ValueError("Select fcc_15_109a_3m at 3 m, or supply your own radiated limits")
            limit=radiated_limit
            url=ECFR+"section-15.109"
        for line in opts["lines"]:
            if key in line:
                raise ValueError(f"Choose a named {section} mask or explicit {key} values")
            line[key]=limit(float(line["hz"]))
        references[section]={"mask":name,"source":url,"coverage":"Sampled isolated continuous tones only; detector dynamics, measurement site and full frequency coverage require separate verification."}
    return cfg,references
