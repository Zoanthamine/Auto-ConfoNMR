"""Synthetic Studio v1 bundles for assignment round trips in a browser."""

from rdkit import Chem

import web_studio as studio
from test_portable_project import portable_payload


def _renumber_b(payload):
    # One-based old indices in new order. B's CH2 moves to C3, with H15 and H14.
    order = (5, 3, 2, 4, 1, 13, 14, 15, 11, 12, 6, 7, 8, 10, 9)
    new = {str(old): str(i) for i, old in enumerate(order, 1)}
    b = payload["candidates"][1]
    mol = Chem.MolFromMolBlock(b["sdf_text"], removeHs=False)
    mol = Chem.RenumberAtoms(mol, [i - 1 for i in order])
    b.update(pdb_text=Chem.MolToPDBBlock(mol), sdf_text=Chem.MolToMolBlock(mol) + "$$$$\n")
    for row in payload["assignment_rows"]:
        if row["candidate"] == "B":
            row["atoms"] = ";".join(new[i] for i in row["atoms"].split(";"))


def case_zip(case):
    """Return an in-memory ZIP from the same exporter used by Studio."""
    payload = portable_payload()
    peaks, rows = payload["experiment_rows"], payload["assignment_rows"]
    if case in ("reverse", "unmatched"):
        # H12 belongs to OH. The v1 reader accepts this group but the CH2 editor cannot.
        for row in rows:
            if row["signal"] == "H2":
                row["atoms"] = "10;9" if case == "reverse" else "9;12"
    elif case in ("renumbered", "split"):
        if case == "split":
            # Retain more decimal digits than a browser Number can represent.
            i = next(i for i, peak in enumerate(peaks) if peak["signal"] == "H2")
            peaks[i:i + 1] = [
                dict(signal="Ha", nucleus="H", ppm=float("1.400000000000000123"),
                     ppm_text="1.400000000000000123", j_hz="9.5 4.2"),
                dict(signal="Hb", nucleus="H", ppm=1.6, ppm_text="1.600", j_hz="6.5"),
            ]
            split = []
            for row in rows:
                if row["signal"] == "H2":
                    for signal, atom in zip(("Ha", "Hb"), row["atoms"].split(";")):
                        split.append(dict(row, signal=signal, atoms=atom, ch2_lock=row["candidate"] == "A"))
                else:
                    split.append(row)
            payload["assignment_rows"] = split
        _renumber_b(payload)
    elif case == "four":
        payload["experiment_rows"] = [peak for peak in peaks if peak["nucleus"] == "C"]
        payload["assignment_rows"] = [row for row in rows if row["signal"].startswith("C")]
    elif case in ("pending", "zero"):
        rows.clear()
        if case == "zero":
            peaks.clear()
    elif case != "merged":
        raise ValueError(f"Unknown Studio case: {case}")
    return studio.api_export_zip(payload)["bytes"]
