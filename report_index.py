"""Read-only release manifests, content checks and registered report links."""
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote

from evidence_files import _checked, _read_member
from report_origin import fingerprint


def inventory(root):
    """Use relative names only. Do not follow child links or ignore unreadable files."""
    pending = [root]
    files = {}
    while pending:
        folder = pending.pop()
        _checked(folder, directory=True)
        for path in folder.iterdir():
            if stat.S_ISDIR(path.lstat().st_mode):
                pending.append(path)
                continue
            meta = _checked(path, directory=False)
            if meta.st_nlink != 1:
                raise ValueError("Linked report dependency")
            with path.open("rb") as stream:
                if not os.path.samestat(meta, os.fstat(stream.fileno())):
                    raise ValueError("Dependency replaced while opening")
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
            if (after.st_size != meta.st_size or after.st_mtime_ns != meta.st_mtime_ns
                    or not os.path.samestat(meta, path.lstat())):
                raise ValueError("Dependency changed during digest")
            files[path.relative_to(root).as_posix()] = dict(size=meta.st_size, sha256=digest)
    return files


class _Downloads(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.starts = [0, *(m.end() for m in re.finditer("\n", page))]
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        hrefs = [value for name, value in attrs if name == "href"]
        if len(hrefs) > 1 or "data-file-key" in dict(attrs):
            raise ValueError("Ambiguous report link")
        if hrefs and hrefs[0] and not hrefs[0].startswith("#"):
            line, column = self.getpos()
            start = self.starts[line - 1] + column
            self.links.append((start, start + len(self.get_starttag_text()), unquote(hrefs[0])))


def download_links(page):
    """Use the same anchor spans and decoded relative names for publication and preview."""
    parser = _Downloads(page)
    parser.feed(page)
    parser.close()
    return parser.links


def _attachments(root, samples, files, candidates):
    public = {"model_shift_results.csv", "model_experiment.csv", "model_assignments.csv",
              "ch2_experimental_peaks.csv", "comparison_evidence.json", "reproducibility_manifest.json",
              "module_exports/conformers/summary.json", "module_exports/spectra/spectrum_peaks.csv",
              "module_exports/ann_pra/annpra_summary.csv", "dp5_single.json"}
    for cid in candidates:
        public.add(f"dp5_single_{cid}.json")
        for filename in ("populations.csv", "top_conformers.xyz"):
            public.add(f"module_exports/conformers/{cid}/{filename}")
    result = {}
    for sample in samples:
        page = _read_member(root, sample["report"]).decode("utf-8")
        for name in sorted({link[2] for link in download_links(page)}):
            key = sample["folder"] + "/" + name
            plot = re.fullmatch(r"report_plots/(?:nmr|ecd)-[1-9][0-9]*\.svg", name)
            if (name not in public and not plot) or not files.get(key, {}).get("size"):
                raise ValueError("Missing or non-public report attachment: " + name)
            result[f"attachment-{len(result)+1}"] = key
    return result


def verified(results, pointer):
    """Re-read a committed version before reuse or transfer. Never trust a path from a client."""
    version = pointer["version"]
    if not isinstance(version, str) or not re.fullmatch(r"release_[0-9a-f]{32}", version):
        raise ValueError("Invalid report version")
    _checked(results, directory=True)
    root = results / version
    raw = _read_member(root, "manifest.json")
    if hashlib.sha256(raw).hexdigest() != pointer["manifest_sha256"]:
        raise ValueError("Manifest changed")
    manifest = json.loads(raw)
    if (manifest["version"] != version or manifest["schema"] != 1
            or manifest["input_sha256"] != pointer["input_sha256"]
            or fingerprint(manifest["inputs"]) != pointer["input_sha256"]):
        raise ValueError("Inconsistent report manifest")
    files = inventory(root)
    del files["manifest.json"]
    if files != manifest["files"]:
        raise ValueError("Report file set or contents changed")
    samples = manifest["samples"]
    for item in samples:
        name = item["sample"]
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name)
                or item["folder"] != name or item["report"] != name + "/诊断报告.html"
                or item["result"] != f"results/{version}/{name}"
                or item["inputs"] != f"results/{version}/_inputs_{name}"
                or not files.get(item["report"], {}).get("size")):
            raise ValueError("Invalid report path")
    if (not samples or len({s["sample"].casefold() for s in samples}) != len(samples)
            or [s["sample"] for s in samples] != [s["sample"] for s in manifest["inputs"]["samples"]]
            or manifest["attachments"] != _attachments(root, samples, files, manifest["inputs"]["candidates"])):
        raise ValueError("Inconsistent sample or attachment index")
    return manifest


def latest(project):
    results = Path(project) / "results"
    pointer = json.loads(_read_member(results, "latest.json"))
    return verified(results, pointer)
