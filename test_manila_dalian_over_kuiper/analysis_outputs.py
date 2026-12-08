"""Keep repeat analyses separate while retaining the selected experiment version."""
import json
from pathlib import Path
import os
import tempfile


def reserve_analysis_outputs(run_name):
    number = 0
    while True:
        name = run_name if number == 0 else f"{run_name}_analysis_{number}"
        data, pdf = Path("temp/data") / name, Path("temp/pdf") / name
        if data.exists() or pdf.exists() or data.is_symlink() or pdf.is_symlink():
            number += 1
            continue
        data.parent.mkdir(parents=True, exist_ok=True)
        pdf.parent.mkdir(parents=True, exist_ok=True)
        try:
            data.mkdir(exist_ok=False)
        except FileExistsError:
            number += 1
            continue
        try:
            pdf.mkdir(exist_ok=False)
        except FileExistsError:
            data.rmdir()  # Only the empty directory reserved by this call.
            number += 1
            continue
        return data, pdf


def select_analysis(run_name, data, pdf):
    path = Path("temp/selected_analyses.json")
    saved = json.loads(path.read_text()) if path.exists() else {}
    saved[run_name] = {"data": Path(data).name, "pdf": Path(pdf).name}
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump(saved, output, indent=2)
        temporary = output.name
    os.replace(temporary, path)


def selected_analysis(run_name):
    path = Path("temp/selected_analyses.json")
    entry = json.loads(path.read_text()).get(run_name) if path.exists() else None
    if entry is None:
        return Path("temp/data") / run_name, Path("temp/pdf") / run_name
    for name in entry.values():
        if Path(name).name != name or not (name == run_name or name.startswith(run_name + "_analysis_")):
            raise ValueError("Invalid analysis output selection")
    return Path("temp/data") / entry["data"], Path("temp/pdf") / entry["pdf"]
