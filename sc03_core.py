"""Single-candidate V5 NMR_fast diagnostics (v0.2: rigid/semi-rigid small-ring domain)."""
import argparse
import csv
import hashlib
import html
import json
import math
import statistics as st
from collections import defaultdict
from pathlib import Path
from rdkit import Chem
from rdkit.Chem import rdMolDescriptors
from rdkit.Chem.Scaffolds import MurckoScaffold

ROOT = Path(__file__).resolve().parent
VERSION = "0.2"
LOW, MID, HIGH, OOD = "残差较低", "证据不足", "优先复核", "超出适用域"

# Label-free white-box applicability domain thresholds (on heavy-atom graph)
MAX_RING_LIMIT = 8
MAX_ROTORS_LIMIT = 4


def csvrows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def signatures(mol):
    scaffold = MurckoScaffold.MurckoScaffoldSmiles(mol=mol, includeChirality=False)
    graph = Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=False)
    return [hashlib.sha256(x.encode()).hexdigest() for x in (graph, scaffold) if x]


def readmol(path):
    data = path.read_bytes()
    check(data.count(b"$$$$") <= 1 and not data.partition(b"$$$$")[2].strip(), "需要单分子 SDF")
    mol = Chem.MolFromMolBlock(data.decode("utf-8-sig"), removeHs=False)
    check(mol is not None and len(Chem.GetMolFrags(mol)) == 1, "SDF 无效或有多个组分")
    return mol


def domain_check(mol):
    """White-box applicability domain check using only single-molecule topology."""
    heavy = Chem.RemoveHs(mol)
    rotors = int(rdMolDescriptors.CalcNumRotatableBonds(heavy))
    rings = heavy.GetRingInfo().AtomRings()
    largest_ring = max((len(r) for r in rings), default=0)
    reasons = []
    if largest_ring > MAX_RING_LIMIT:
        reasons.append(f"最大环为 {largest_ring} 元环（>{MAX_RING_LIMIT}）")
    if rotors > MAX_ROTORS_LIMIT:
        reasons.append(f"可旋转键数 {rotors}（>{MAX_ROTORS_LIMIT}）")
    in_domain = not reasons
    return dict(
        in_domain=in_domain,
        rotors=rotors,
        largest_ring=largest_ring,
        ring_count=len(rings),
        label="主力适用域（刚性/半刚性小环系）" if in_domain else "超出适用域（柔性/大环）",
        reason="符合刚性/半刚性小环系白盒规则" if in_domain else "；".join(reasons),
    )


def number(x):
    v = float(x)
    check(math.isfinite(v), "非有限数值")
    return v


def empirical_p(abs_err, prior):
    """Upper-tail survival probability estimated from 101-point external quantile table."""
    qs = prior["quantiles"]
    n = prior["n"]
    # Find fraction of quantile grid points >= abs_err
    idx = 0
    for q in qs:
        if q < abs_err:
            idx += 1
        else:
            break
    frac = max(0.0, (len(qs) - idx) / len(qs))
    # Laplace smoothing scaled by external sample size
    return max(1.0 / (n + 1.0), min(1.0, (frac * n + 1.0) / (n + 1.0)))


def pearson_r2(xs, ys):
    mx, my = st.mean(xs), st.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    denx = sum((x - mx) ** 2 for x in xs)
    deny = sum((y - my) ** 2 for y in ys)
    if denx <= 0 or deny <= 0:
        return 0.0
    r = num / math.sqrt(denx * deny)
    return max(0.0, min(1.0, r * r))


def extract(rows, mol, scales, priors=None):
    seen, labels, by, pairs = set(), set(), defaultdict(list), defaultdict(list)
    for r in rows:
        n, label = r["nucleus"], r["signal"]
        atoms = [int(i) for i in r["atoms"].split(";")]
        check(n in ("C", "H") and label and label not in labels, "重复或无效信号 " + label)
        labels.add(label)
        for i in atoms:
            check(1 <= i <= mol.GetNumAtoms() and i not in seen, f"原子越界或重复 {i}")
            seen.add(i)
            check(mol.GetAtomWithIdx(i - 1).GetSymbol() == n, "核种与 SDF 不一致 " + label)
        sts = r.get("STS_ppm", r.get("sts_ppm"))
        point = dict(
            signal=label,
            atoms=atoms,
            nucleus=n,
            bucket=r["bucket"],
            exp=number(r.get("experimental_ppm", r.get("ppm"))),
            sigma=number(r.get("sigma_ppm", r.get("sigma"))),
            sts=number(sts) if sts else None,
        )
        by[n].append(point)
        if n == "H" and len(atoms) == 1:
            atom = mol.GetAtomWithIdx(atoms[0] - 1)
            if atom.GetDegree() == 1:
                parent = atom.GetNeighbors()[0]
                if parent.GetSymbol() == "C" and parent.GetTotalNumHs(includeNeighbors=True) == 2:
                    pairs[parent.GetIdx() + 1].append(point)

    features, warnings, diagnostics = {}, [], {}
    for n, minimum in [("C", 6), ("H", 5)]:
        sub = by[n]
        check(len(sub) >= minimum, f"{n} 独立信号不足 {minimum}，停止打分")
        x, y = [p["sigma"] for p in sub], [p["exp"] for p in sub]
        slope, intercept = st.linear_regression(x, y)
        check(slope < 0, f"{n} 屏蔽与实验位移方向异常")
        if not -1.3 < slope < -0.7:
            warnings.append(n + " 拟合斜率异常，检查归属与参照")
        r2 = pearson_r2(x, y)
        nlls = []
        for p in sub:
            p["pred"] = slope * p["sigma"] + intercept
            p["err"] = p["pred"] - p["exp"]
            ae = abs(p["err"])
            p["abs_scaled"] = ae / scales[n]
            if priors and n in priors:
                ep = empirical_p(ae, priors[n])
                p["emp_p"] = ep
                p["surprisal"] = -math.log(ep)
                nlls.append(p["surprisal"])
            if n == "C" and p["sts"] is not None:
                se = abs(p["sts"] - p["exp"])
                p["sts_scaled"] = se / scales.get(p["bucket"], scales["C"])
                if priors:
                    sp = priors.get(p["bucket"], priors.get("STS_ALL"))
                    if sp:
                        p["sts_emp_p"] = empirical_p(se, sp)
                        p["sts_surprisal"] = -math.log(p["sts_emp_p"])
        errs = sorted(abs(p["err"]) for p in sub)
        mae = st.mean(errs)
        rmse = math.sqrt(st.mean(e * e for e in errs))
        mx = errs[-1]
        features[n + "_mae"] = mae
        features[n + "_top2"] = st.mean(errs[-2:])
        diagnostics[n + "_r2"] = round(r2, 4)
        diagnostics[n + "_rmse"] = round(rmse, 4)
        diagnostics[n + "_max"] = round(mx, 4)
        diagnostics[n + "_slope"] = round(slope, 4)
        diagnostics[n + "_max_ratio"] = round(mx / max(mae, 1e-6), 2)
        if nlls:
            diagnostics[f"dp5_{n}_nll"] = round(st.mean(nlls), 3)

    sts = [p["sts_scaled"] for p in by["C"] if "sts_scaled" in p]
    if len(sts) != len(by["C"]):
        warnings.append("STS 缺项，环境项使用训练中位数")
    features["sts_mean"] = st.mean(sts) if len(sts) == len(by["C"]) else None
    sts_nlls = [p["sts_surprisal"] for p in by["C"] if "sts_surprisal" in p]
    if len(sts_nlls) == len(by["C"]):
        diagnostics["dp5_sts_nll"] = round(st.mean(sts_nlls), 3)

    # CH2 diagnostics kept for human inspection only (not used in the 6-feature model)
    ch2 = []
    for i, pair in pairs.items():
        if len(pair) == 2:
            a, b = pair
            obs, pred = [abs(a[k] - b[k]) for k in ("exp", "pred")]
            ch2.append(
                dict(
                    carbon=i,
                    signals=[a["signal"], b["signal"]],
                    exp_gap=obs,
                    pred_gap=pred,
                    gap_error=abs(obs - pred),
                )
            )

    points = by["C"] + by["H"]
    dist = Chem.GetDistanceMatrix(mol)
    local = []
    for idx, tag in Chem.FindMolChiralCenters(mol, includeUnassigned=True):
        if mol.GetAtomWithIdx(idx).GetSymbol() != "C":
            continue
        nearby = []
        for p in points:
            d = min(dist[idx, i - 1] for i in p["atoms"])
            if d <= 3:
                weight = [1, 1, 0.75, 0.5][int(d)]
                nearby.append((weight, p))
        if len(nearby) >= 3:
            local_score = sum(w * p["abs_scaled"] for w, p in nearby) / sum(w for w, _ in nearby)
            nearby.sort(key=lambda t: -t[1]["abs_scaled"])
            local.append(
                dict(
                    atom=idx + 1,
                    stereo=tag,
                    anomaly=local_score,
                    count=len(nearby),
                    signals=[p["signal"] for _, p in nearby[:3]],
                )
            )
    local.sort(key=lambda k: -k["anomaly"])
    features["local"] = local[0]["anomaly"] if local else None

    if not local:
        warnings.append("无可分析的碳手性中心")
    if any(p["stereo"] == "?" for p in local):
        warnings.append("存在未指定立体中心")

    # Extreme single-peak and methanol warnings
    extreme_c = [p for p in by["C"] if abs(p["err"]) >= 10.0]
    extreme_h = [p for p in by["H"] if abs(p["err"]) >= 1.0]
    if extreme_c or extreme_h:
        names = [p["signal"] for p in extreme_c + extreme_h][:4]
        warnings.append(
            f"存在极端单峰偏差（{', '.join(names)}），请先排查实验归属、互变异构或局部电子效应，再考虑翻转中心"
        )

    tail95 = [p["signal"] for p in points if p.get("emp_p", 1.0) < 0.05]
    diagnostics["tail95_count"] = len(tail95)
    diagnostics["tail95_frac"] = round(len(tail95) / max(len(points), 1), 3)
    diagnostics["tail95_signals"] = tail95

    return dict(
        features=features,
        diagnostics=diagnostics,
        centers=local,
        ch2=ch2,
        warnings=warnings,
        signals=sorted(points, key=lambda p: -p["abs_scaled"]),
    )


def score(features, model):
    return sum(
        w * ((features[k] if features[k] is not None else med) - med) / scale
        for k, (med, scale, w) in model["terms"].items()
    )


def classify(s, model):
    return HIGH if s > model["upper"] else LOW if s < model["lower"] else MID

