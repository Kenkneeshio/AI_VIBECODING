"""Run LTspice against a KiCad schematic or a SPICE deck and validate the RAW data."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import worker_process
import tempfile


def _program(explicit, env_key, filename, defaults):
    requested = explicit or os.environ.get(env_key)
    options = [requested] if requested else [shutil.which(filename), *defaults]
    return next((Path(p).resolve() for p in options if p and Path(p).is_file()), None)


def _encoding(path):
    with path.open("rb") as stream:
        sample = stream.read(100)
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    return "utf-16-le" if sample[1:2] == b"\0" else "utf-8-sig"


def _batch(args, workdir, timeout):
    options = {}
    if os.name == "nt":
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = 0
        options["startupinfo"] = info
    result = worker_process.run(list(map(str, args)), cwd=workdir, capture_output=True,
                            timeout=timeout, **options)
    if result.returncode:
        message = (result.stderr or result.stdout).decode(errors="replace").strip()
        raise RuntimeError(f"{Path(args[0]).name} exited {result.returncode}. {message[-1500:]}")


def _resolve_includes(text, source_dir, model_dir):
    """Relocating the top-level deck must not change project-local model references."""
    pattern = r"""(?im)^(\s*\.(?:include|inc|lib)\s+)(?:"([^"\n]+)"|'([^'\n]+)'|([^\s;]+))"""

    def resolve(match):
        target = Path(next(value for value in match.groups()[1:] if value is not None))
        if not target.is_absolute():
            for directory in (source_dir, model_dir):
                candidate = directory / target
                if candidate.is_file():
                    return f'{match[1]}"{candidate.resolve()}"'
        return match[0]

    return re.sub(pattern, resolve, text)


def _waveforms(path, expected_plot):
    """Stream ASCII RAW. Require a complete finite dataset matching the requested analysis."""
    with path.open(encoding=_encoding(path)) as stream:
        header = {}
        for line in stream:
            if line.strip() == "Variables:":
                break
            key, _, value = line.partition(":")
            header[key.lower()] = value.strip()
        plot = header.get("plotname", "")
        if expected_plot.lower() not in plot.lower():
            raise ValueError(f"Unexpected RAW plot {plot!r} (expected {expected_plot})")
        points = int(header["no. points"])
        count = int(header["no. variables"])
        if points < 1 or count < 1:
            raise ValueError("Empty waveform file")
        vectors = {}
        order = []
        for i in range(count):
            number, name, unit = next(stream).strip().split(None, 2)
            if int(number) != i or name.lower() in vectors:
                raise ValueError("Invalid variable table")
            name = name.lower()
            vectors[name] = {"type": unit, "min": math.inf, "max": -math.inf}
            order.append(name)
        if next(stream).strip() != "Values:":
            raise ValueError("Expected an ASCII RAW values section")
        samples = {n: [] for n in order}
        stride = max(1, math.ceil(points / 150))
        for point in range(points):
            for i, name in enumerate(order):
                line = next(stream).strip()
                if i == 0:
                    idx, line = line.split(None, 1)
                    if int(idx) != point:
                        raise ValueError("RAW point index mismatch")
                parts = line.split(",")
                if len(parts) == 2:
                    value = math.hypot(float(parts[0]), float(parts[1]))
                elif len(parts) == 1:
                    value = float(line)
                else:
                    raise ValueError(f"Bad RAW value for {name}")
                if not math.isfinite(value):
                    raise ValueError(f"Non-finite RAW value for {name}")
                stats = vectors[name]
                stats["min"] = min(stats["min"], value)
                stats["max"] = max(stats["max"], value)
                if point % stride == 0 or point == points - 1:
                    samples[name].append(value)
        if any(line.strip() for line in stream):
            raise ValueError("Additional RAW datasets are unsupported")
    return plot, points, vectors, samples


def run_ltspice(source, output_dir, config=None):
    """config keys: exe, kicad_cli, timeout_s, model_dir, limits (waveform -> min/max)."""
    cfg = config or {}
    row = {"name": "ltspice", "source": str(source)}

    def done(status, detail):
        return {**row, "status": status, "detail": detail}

    try:
        if not isinstance(cfg, dict) or not isinstance(cfg.get("limits", {}), dict):
            raise ValueError("LTspice options and limits must be JSON objects")
        source = Path(source).resolve(strict=True)
        if not source.is_file():
            raise ValueError("Source must be a file")
        local_image = Path(__file__).resolve().parent / "tool-data/vendor/ltspice/runtime/LTspice.exe"
        programs = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        exe = _program(cfg.get("exe"), "LTSPICE_EXE", "LTspice.exe",
                       [programs / "ADI/LTspice/LTspice.exe", local_image])
        if not exe:
            return done("skipped", "LTspice is unavailable. Set LTSPICE_EXE to its executable.")
        timeout = float(cfg.get("timeout_s", 300))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout_s must be finite and positive")
        model_dir = Path(cfg.get("model_dir", source.parent)).resolve(strict=True)
        if not model_dir.is_dir():
            raise ValueError("model_dir must be a directory")
        out = Path(output_dir).resolve()
        out.mkdir(exist_ok=True, parents=True)
        job = Path(tempfile.mkdtemp(dir=out, prefix="ltspice-"))
        deck = job / "circuit.cir"
        log = deck.with_suffix(".log")
        raw = deck.with_suffix(".raw")
        row.update(executable=str(exe), deck=str(deck), job_dir=str(job))
        if source.suffix.lower() == ".kicad_sch":
            defaults = sorted(programs.glob("KiCad/*/bin/kicad-cli.exe"), reverse=True)
            cli = _program(cfg.get("kicad_cli"), "KICAD_CLI", "kicad-cli", defaults)
            if not cli:
                return done("skipped", "KiCad CLI is unavailable for schematic netlist export.")
            _batch([cli, "sch", "export", "netlist", "--format", "spice", "-o", deck, source],
                   source.parent, timeout)
        else:
            shutil.copyfile(source, deck)
        text = deck.read_text(encoding=_encoding(deck), errors="replace")
        resolved = _resolve_includes(text, source.parent, model_dir)
        if resolved != text:
            deck.write_text(resolved, encoding=_encoding(deck))
        directives = [ln.split()[0].lower() for ln in text.splitlines() if ln.lstrip().startswith(".")]
        plots = {".ac": "AC Analysis", ".tran": "Transient Analysis", ".op": "Operating Point",
                 ".dc": "DC transfer"}
        choices = [d for d in directives if d in plots]
        unsupported = set(directives) & {".step", ".noise", ".tf", ".control", ".four", ".fra"}
        if len(choices) != 1 or unsupported:
            return done("skipped", "Use one .ac, .tran, .dc or .op analysis with no stepped sweep "
                        f"or other analysis controls (found {choices + sorted(unsupported)}).")
        analysis = choices[0]
        if analysis == ".dc" and any(len(ln.split(";")[0].split()) > 5 for ln in text.splitlines()
                                    if re.match(r"^\s*\.dc\s", ln, re.I)):
            return done("skipped", "Nested DC sweeps are unsupported.")
        row.update(analysis=analysis, log=str(log), raw=str(raw))
        # Preserve original include lookup while keeping all new outputs in the job directory.
        try:
            _batch([exe, "-ascii", "-b", deck, f"-I{model_dir}"], source.parent, timeout)
        except RuntimeError as exc:
            if log.is_file():
                diagnostic = log.read_text(encoding=_encoding(log), errors="replace")[-1400:]
                raise RuntimeError(f"{exc} {diagnostic.strip()}") from exc
            raise
        if not log.is_file() or not raw.is_file():
            diagnostic = log.read_text(encoding=_encoding(log), errors="replace")[-1400:] if log.is_file() else ""
            raise RuntimeError("LTspice did not produce both a log and waveform file. " + diagnostic)
        solve_log = log.read_text(encoding=_encoding(log), errors="replace")
        if re.search(r"(?im)^\s*(?:fatal error|error[: ]|analysis aborted|simulation aborted)", solve_log):
            raise RuntimeError("LTspice reported an error. See the simulation log.")
        plot, points, vectors, samples = _waveforms(raw, plots[analysis])
        curves = job / "curves.json"
        curves.write_text(json.dumps({"plot": plot, "axis": None if analysis == ".op" else next(iter(vectors)),
                                     "points": points, "samples": samples}, indent=2), encoding="utf-8")
        row.update(plot=plot, points=points, vectors=vectors, curves=str(curves))
        problems = []
        if re.search(r"(?im)^.*\b(?:measurement|measure)\b.*(?:fail(?:ed|'ed)?|error)", solve_log):
            problems.append("A requested LTspice measurement failed.")
        for requested, limits in cfg.get("limits", {}).items():
            if not isinstance(requested, str):
                raise ValueError("Waveform names in limits must be strings")
            name = requested.lower()
            if name not in vectors and f"v({name})" in vectors:
                name = f"v({name})"
            if not isinstance(limits, dict) or not limits or set(limits) - {"min", "max"}:
                raise ValueError(f"Use min and/or max for the limit on {requested}")
            bounds = {k: float(v) for k, v in limits.items()}
            if not all(math.isfinite(v) for v in bounds.values()) or bounds.get("min", -math.inf) > bounds.get("max", math.inf):
                raise ValueError(f"Invalid numeric bounds for {requested}")
            actual = vectors.get(name)
            if not actual or actual["min"] < bounds.get("min", -math.inf) or actual["max"] > bounds.get("max", math.inf):
                problems.append(f"{requested}: observed {actual}, required {bounds}")
        return done("fail" if problems else "pass", " / ".join(problems) or
                    f"LTspice completed {analysis} with {points} finite waveform points.")
    except (OSError, ValueError, RuntimeError, KeyError, StopIteration, TypeError, subprocess.SubprocessError) as exc:
        return done("error", f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--schematic")
    sources.add_argument("--netlist")
    parser.add_argument("--out", required=True)
    parser.add_argument("--config", help="LTspice adapter configuration as a JSON file")
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8-sig")) if args.config else {}
    result = run_ltspice(args.schematic or args.netlist, args.out, cfg)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "pass" else 1)
