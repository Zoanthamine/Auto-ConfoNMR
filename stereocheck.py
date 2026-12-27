"""Single-candidate V5 NMR_fast diagnostics (StereoCheck v0.2 + optional JHH_fast linkage)."""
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
DEFAULT_MODEL = ROOT / "profiles" / "v5_orca7" / "stereocheck_v02_model.json"
VERSION = "0.2"
LOW, MID, HIGH, OOD = "残差较低", "证据不足", "优先复核", "超出适用域"

# Label-free white-box applicability domain thresholds (heavy-atom graph)
MAX_RING_LIMIT = 8
MAX_ROTORS_LIMIT = 4

# JHH_fast conflict thresholds grounded on Bally-Rablen 165-pair LOOCV (RMSD 0.60 Hz, max 2.47 Hz)
J_MODERATE_HZ = 2.0
J_SEVERE_HZ = 2.5
J_HIGH_HZ = 3.5


def csvrows(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def signatures(mol):
    scaffold = MurckoScaffold.MurckoScaffoldSmiles(mol=mol, includeChirality=False)
    graph = Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=False)
    return [hashlib.sha256(x.encode()).hexdigest() for x in (graph, scaffold) if x]


def readmol(path):
    data = Path(path).read_bytes()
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
    """Upper-tail survival probability from 101-point external quantile table."""
    qs = prior["quantiles"]
    n = prior["n"]
    idx = 0
    for q in qs:
        if q < abs_err:
            idx += 1
        else:
            break
    frac = max(0.0, (len(qs) - idx) / len(qs))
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
                    population_distances={p['signal']:w for w,p in nearby},
                    signals=[p["signal"] for _, p in nearby[:3]],
                )
            )
    local.sort(key=lambda k: -k["anomaly"])
    features["local"] = local[0]["anomaly"] if local else None

    if not local:
        warnings.append("无可分析的碳手性中心")
    if any(p["stereo"] == "?" for p in local):
        warnings.append("存在未指定立体中心")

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


def apply_j_evidence(result, j_rows):
    """Integrate optional JHH_fast comparison rows; missing J never penalizes."""
    if not j_rows:
        result["j_check"] = None
        return result

    assigned, hints = {}, {}
    for row in j_rows:
        auto = "max_abs_err_hz" in row or "matched_partners" in row
        details = json.loads(row["pair_details"]) if row.get("pair_details") else [row]
        for pair in details:
            raw = pair.get("error_hz")
            if raw in (None,""):
                raw = pair.get("max_abs_err_hz")
            if raw in (None,""):
                continue
            value = abs(float(raw))
            if not math.isfinite(value):
                continue
            sig = row.get("signal","")
            key = pair.get("pair_id") or tuple(sorted((sig,row.get("matched_partners",""))))
            explicit = str(row.get("explicit_order","True")).lower()=="true"
            eligible = not auto and str(pair.get("bond_count"))=="3" and explicit
            store = assigned if eligible else hints
            if key not in store or store[key][1]<value:
                store[key]=(sig,value)
    advisory = [v for k,(_,v) in hints.items() if k not in assigned]
    if advisory:
        result["warnings"].append(f"自动匹配、²J 或键数未确认的 {len(advisory)} 对仅提示，最大偏差 {max(advisory):.2f} Hz，不加罚")
    if not assigned:
        result["j_check"] = (dict(n_signals=len(advisory),mae_hz=st.mean(advisory),
            max_abs_err_hz=max(advisory),penalty=0.,advisory_only=True,
            severe_signals=[],moderate_signals=[]) if advisory else None)
        return result
    errs = [v for _,v in assigned.values()]
    mod_sigs = [f"{s}({v:.2f} Hz)" for s,v in assigned.values() if J_MODERATE_HZ<=v<J_SEVERE_HZ]
    sev_sigs = [f"{s}({v:.2f} Hz)" for s,v in assigned.values() if v>=J_SEVERE_HZ]
    max_err = max(errs)
    mae_err = st.mean(errs)
    penalty = 0.0
    if result["domain"]["in_domain"] and max_err >= J_SEVERE_HZ and result.get("anomaly") is not None:
        result["shift_anomaly"] = result["anomaly"]
        result["warnings"].append("明确 ³J 加罚为启发式规则，分档按冲突数与幅度调整，不按加罚分重新套阈值。")
        penalty = round(min(1.5, 0.35 * (max_err - J_MODERATE_HZ)), 3)
        result["anomaly"] = round(result["shift_anomaly"] + penalty, 4)
        if result["verdict"] == LOW:
            if max_err >= J_HIGH_HZ or len(sev_sigs) >= 2:
                result["verdict"] = HIGH
            else:
                result["verdict"] = MID
            result["challenge_centers"] = result["centers"][:2]
            top_txt = "、".join(f"C{p['atom']}" for p in result["challenge_centers"])
            result["action"] = (
                f"化学位移原属较低残差，但实验 J 耦合存在显著冲突（最大 |ΔJ| = {max_err:.2f} Hz，"
                f"达到或超过复核阈值 {J_SEVERE_HZ:.1f} Hz）。"
                f"请优先复核对应二面角与可疑中心（{top_txt}）。"
            )
        elif result["verdict"] == MID and (max_err >= J_HIGH_HZ or len(sev_sigs) >= 2):
            result["verdict"] = HIGH
            result["action"] = "明确 ³J 冲突，请检查对应氢对和二面角。"

    if sev_sigs:
        result["warnings"].append(
            f"J 耦合显著冲突（≥{J_SEVERE_HZ:.1f} Hz）：{', '.join(sev_sigs[:4])}（加罚 {penalty:.3f}）"
        )
    elif mod_sigs:
        result["warnings"].append(
            f"J 耦合中度偏差（≥{J_MODERATE_HZ:.1f} Hz）：{', '.join(mod_sigs[:4])}，建议复核局部二面角"
        )

    result["j_check"] = dict(
        n_signals=len(errs),
        mae_hz=round(mae_err, 3),
        max_abs_err_hz=round(max_err, 3),
        moderate_signals=mod_sigs,
        severe_signals=sev_sigs,
        penalty=penalty,
    )
    return result


def evaluate(path, sdf, candidate=None, model_path=None, j_rows=None):
    mpath = Path(model_path) if model_path else DEFAULT_MODEL
    db = json.loads(mpath.read_text(encoding="utf-8"))
    check(db["version"] == VERSION, "模型版本不匹配")
    rows = [
        r
        for r in csvrows(path)
        if r["method"] == "NMR_fast" and (candidate is None or r["candidate"] == candidate)
    ]
    check(len({r["candidate"] for r in rows}) == 1, "请用 --candidate 指定唯一 NMR_fast 候选")
    check(len({r.get("id", "") for r in rows}) == 1, "输入含多份实验谱")
    solvents = {r.get("cpcm", "") for r in rows}
    check(len(solvents) == 1, "混合溶剂记录")
    solvent = next(iter(solvents), "")

    mol = readmol(sdf) if not isinstance(sdf, Chem.Mol) else sdf
    cid = rows[0]["candidate"]
    if not isinstance(sdf, Chem.Mol):
        check(
            cid and (Path(sdf).stem == cid or mol.GetProp("_Name").strip() == cid),
            "SDF 文件名或标题必须与候选 ID 一致",
        )
    check(all(r.get("STS_scheme", "C") in ("C", "") for r in rows), "仅支持 STS C")

    domain = domain_check(mol)
    result = extract(rows, mol, db["scales"], db.get("priors"))

    if not result["centers"]:
        raise ValueError("无可分析的碳手性中心，超出适用范围")
    if any(r.get("STS_transfer") == "True" or r.get("DP4_transfer") == "True" for r in rows):
        result["warnings"].append("存在溶剂参数迁移")
    if "methanol" in solvent.lower() and any(
        p["nucleus"] == "C" and abs(p["err"]) >= 8.0 for p in result["signals"]
    ):
        result["warnings"].append("甲醇体系易受氢键与溶剂效应影响，优先核查溶剂与归属")

    if not domain["in_domain"]:
        result["warnings"].insert(
            0, f"超出主力适用域：{domain['reason']}。单候选纯位移区分度有限，仅提供探索分，不套用域内阈值。"
        )
        action = (
            f"当前分子属于柔性或大环体系（{domain['reason']}），"
            "纯化学位移单候选区分度有限，不建议直接据此翻转手性中心；"
            "建议补测 ³J_HH / NOE 约束或开展多候选构象对比。"
        )
        matched = {db["groups"][k] for k in signatures(mol) if k in db["groups"]}
        check(len(matched)<=1,"骨架分组冲突")
        fold = next(iter(matched),"full")
        result.update(
            exploratory=True, candidate=cid,
            method="NMR_fast",
            version=VERSION,
            solvent=solvent,
            domain=domain,
            fold=fold,
            anomaly=score(result["features"],db["models"][fold]),
            lower=None,
            upper=None,
            verdict="域外探索（仅参考）",
            challenge_centers=[],
            action=action,
            sdf_sha256=None if isinstance(sdf, Chem.Mol) else hashlib.sha256(Path(sdf).read_bytes()).hexdigest(),
            input_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        )
        return apply_j_evidence(result, j_rows)

    groups = {db["groups"][k] for k in signatures(mol) if k in db["groups"]}
    check(len(groups) <= 1, "骨架分组冲突")
    fold = next(iter(groups), "full")
    model = db["models"][fold]
    s = score(result["features"], model)
    verdict = classify(s, model)

    if verdict == LOW:
        challenge_centers = []
        action = "当前单候选未触发明显异常。低残差不能单独证明绝对构型，若仍有疑点可结合 ³J_HH / NOE 复核。"
    elif verdict == MID:
        challenge_centers = result["centers"][:2]
        top_txt = "、".join(f"C{p['atom']}" for p in challenge_centers)
        action = (
            f"处于证据灰区，建议先核查归属与溶剂；若确认归属无误，"
            f"请优先核查可疑位点（{top_txt}）的局部构型或连接关系，必要时补算对照候选。"
        )
    else:
        challenge_centers = result["centers"][:2]
        top_txt = "、".join(f"C{p['atom']}" for p in challenge_centers)
        action = (
            f"触发异常警报。请先核查极端偏差峰归属与溶剂（若有告警）；"
            f"确认无误后，请优先核查可疑位点（{top_txt}）的局部构型或连接关系，再决定是否针对性补算对照候选。"
        )

    result.update(
        candidate=cid,
        method="NMR_fast",
        version=VERSION,
        solvent=solvent,
        domain=domain,
        fold=fold,
        anomaly=s,
        lower=model["lower"],
        upper=model["upper"],
        verdict=verdict,
        challenge_centers=challenge_centers,
        action=action,
        sdf_sha256=None if isinstance(sdf, Chem.Mol) else hashlib.sha256(Path(sdf).read_bytes()).hexdigest(),
        input_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
    )
    return apply_j_evidence(result, j_rows)


def render(r):
    esc = lambda x: html.escape(str(x))

    def table(title, fields, rows):
        if not rows:
            return ""

        def fmt(x):
            return f"{x:.3f}" if isinstance(x, float) else esc(x)

        return (
            "<h2>"
            + title
            + "</h2><table><tr>"
            + "".join("<th>" + v + "</th>" for v in fields.values())
            + "</tr>"
            + "".join(
                "<tr>" + "".join("<td>" + fmt(p.get(k, "—")) + "</td>" for k in fields) + "</tr>"
                for p in rows
            )
            + "</table>"
        )

    d = r["domain"]
    if r.get("exploratory"):
        score_line = f"<p><strong>域外探索分 {r['anomaly']:.3f}</strong> · 无分档阈值，不能判定正误。</p>"
    elif r["anomaly"] is None:
        score_line = "<p><strong>超出适用域 · 未打分</strong>（纯位移在柔性/大环单候选上区分度有限）</p>"
    else:
        score_line = (
            f"<p>位移分 <strong>{r.get('shift_anomaly',r['anomaly']):.3f}</strong>　"
            f"低界 {r['lower']:.3f}　高界 {r['upper']:.3f}（越高越值得复查，模型 {esc(r['fold'])}）</p>"
        )

    jc = r.get("j_check")
    j_line = ""
    if jc:
        j_line = (
            f"<br><strong>JHH_fast 耦合核查：</strong>{jc['n_signals']} 对（{'仅提示' if jc.get('advisory_only') else '明确 ³J'}），"
            f"平均 |ΔJ| = {jc['mae_hz']:.2f} Hz，最大 |ΔJ| = {jc['max_abs_err_hz']:.2f} Hz"
            + (f"（启发式加罚 +{jc['penalty']:.3f}，综合分 {r['anomaly']:.3f}）" if jc.get("penalty") else "")
        )

    diag = r.get("diagnostics", {})
    tail_txt = "、".join(diag.get("tail95_signals", [])[:6]) or "无"
    diag_html = (
        "<div class='diag'><strong>线性回归拟合形态：</strong>"
        f"¹³C R²={diag.get('C_r2', 0):.4f}, RMSE={diag.get('C_rmse', 0):.3f} ppm, Max={diag.get('C_max', 0):.2f} ppm, 斜率={diag.get('C_slope', 0):.3f}"
        f"　｜　¹H R²={diag.get('H_r2', 0):.4f}, RMSE={diag.get('H_rmse', 0):.3f} ppm, Max={diag.get('H_max', 0):.2f} ppm, 斜率={diag.get('H_slope', 0):.3f}<br>"
        f"<strong>ORCA 经验先验（STX150/STS2020 分位表）：</strong>"
        f"¹³C 惊奇度={diag.get('dp5_C_nll', '—')}, ¹H 惊奇度={diag.get('dp5_H_nll', '—')}, STS 惊奇度={diag.get('dp5_sts_nll', '—')}"
        f"　｜　95% 尾外异常峰（{diag.get('tail95_count', 0)} 个）：{esc(tail_txt)}{j_line}</div>"
    )

    warn_html = (
        f"<aside><strong>提示与告警：</strong>{esc('；'.join(r['warnings']))}</aside>"
        if r["warnings"]
        else ""
    )

    challenge_html = table(
        "建议优先核查位点",
        dict(atom="碳原子号", stereo="当前构型", anomaly="局部异常", signals="优先核查信号"),
        r["challenge_centers"],
    )

    return (
        f"""<!doctype html><meta charset="utf-8"><title>StereoCheck {VERSION} · {esc(r['candidate'])}</title>
<style>body{{max-width:990px;margin:3rem auto;padding:0 2rem;font:16px/1.6 system-ui;color:#183746}}
h1,h2{{color:#086758}}h2{{margin-top:2rem}}table{{width:100%;border-collapse:collapse}}
td,th{{padding:6px;text-align:left;border-bottom:1px solid #c6ddd9}}th{{background:#e3f3ed}}
aside{{padding:14px 16px;background:#fff1d9;margin:1rem 0;border-left:4px solid #d9822b}}
.action{{padding:14px 16px;background:#e8f6f2;margin:1rem 0;border-left:4px solid #086758}}
.diag{{padding:12px 16px;background:#f2f6f9;margin:1rem 0;border-left:4px solid #2b6cb0;font-size:14px}}
.ood{{padding:14px 16px;background:#fdecec;margin:1rem 0;border-left:4px solid #c23030}}</style>
StereoCheck {VERSION}　/　ORCA 7 NMR_fast　/　{esc(d['label'])}（最大环 {d['largest_ring']} 元，可旋转键 {d['rotors']}）
<h1>{esc(r['candidate'])} · {esc(r['verdict'])}</h1>
{score_line}
<div class="{'ood' if not d['in_domain'] else 'action'}"><strong>下一步建议：</strong>{esc(r['action'])}</div>
{diag_html}
{warn_html}
<p>碳谱拟合 MAE {r['features']['C_mae']:.3f} ppm　氢谱拟合 MAE {r['features']['H_mae']:.3f} ppm。原子号按输入 SDF 从 1 起算。</p>"""
        + challenge_html
        + table(
            "局部复核顺序",
            dict(atom="碳原子号", stereo="构型", anomaly="局部异常", count="信号数", signals="优先看"),
            r["centers"],
        )
        + table(
            "CH₂ 位移差 · ppm（仅供参考，未入模）",
            dict(carbon="碳原子号", signals="信号", exp_gap="实验", pred_gap="拟合", gap_error="绝对偏差"),
            r["ch2"],
        )
        + table(
            "逐峰核查 · ppm（含 STX150/STS2020 经验先验尾部概率）",
            dict(
                signal="信号",
                atoms="原子",
                exp="实验",
                pred="拟合",
                err="拟合−实验",
                sts="STS",
                abs_scaled="标准化偏差",
                emp_p="先验 p",
                surprisal="−ln(p)",
            ),
            r["signals"],
        )
    )


def export_all(cfg, output, config_dir, folder, destination=None):
    """Run StereoCheck v0.2 on each NMR_fast candidate in a finished comparison folder."""
    folder = Path(folder)
    signals_csv = folder / "v5_signals.csv"
    if not signals_csv.is_file():
        return None
    dest = Path(destination) if destination is not None else folder / "module_exports" / "stereocheck"
    dest.mkdir(parents=True, exist_ok=True)

    j_by_cand = defaultdict(list)
    for jname in ("J_signal_comparison.csv", "J_comparison_bally.csv"):
        jpath = folder / "module_exports" / "coupling" / jname
        if jpath.is_file():
            for row in csvrows(jpath):
                j_by_cand[row.get("candidate", "")].append(row)

    results = {}
    summary_rows = []
    config_dir = Path(config_dir)
    output = Path(output)
    for cand in cfg["candidates"]:
        cid = cand["id"]
        sdf_path = None
        for option in (
            config_dir / cand["sdf"] if cand.get("sdf") else None,
            output / cid / "normalized.sdf",
            config_dir / "normalized" / f"{cid}.sdf",
        ):
            if option is not None and option.is_file():
                sdf_path = option
                break
        if sdf_path is None:
            source = config_dir / cand["input"] if cand.get("input") else None
            if source is not None and source.is_file():
                if source.suffix.lower() in (".sdf", ".mol"):
                    mol = Chem.MolFromMolFile(str(source), removeHs=False)
                else:
                    mol = Chem.MolFromPDBFile(str(source), removeHs=False)
                if mol is None:
                    summary_rows.append(dict(candidate=cid, status="skipped", reason="无法读取结构文件"))
                    continue
                target_sdf = mol
            else:
                summary_rows.append(dict(candidate=cid, status="skipped", reason="缺少显式氢 SDF"))
                continue
        else:
            target_sdf = sdf_path
        try:
            res = evaluate(signals_csv, target_sdf, candidate=cid, j_rows=j_by_cand.get(cid))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            results[cid] = {"candidate": cid, "status": "skipped", "reason": str(exc)}
            summary_rows.append(dict(candidate=cid, status="skipped", reason=str(exc)))
            continue
        res["status"] = "ok"
        results[cid] = res
        (dest / f"report_{cid}.html").write_text(render(res), encoding="utf-8")
        diag = res.get("diagnostics", {})
        jc = res.get("j_check")
        summary_rows.append(
            dict(
                candidate=cid,
                status="ok",
                domain=res["domain"]["label"],
                in_domain=res["domain"]["in_domain"],
                verdict=res["verdict"],
                anomaly="" if res["anomaly"] is None else round(res["anomaly"], 3),
                C_r2=diag.get("C_r2", ""),
                H_r2=diag.get("H_r2", ""),
                C_rmse=diag.get("C_rmse", ""),
                H_rmse=diag.get("H_rmse", ""),
                tail95_count=diag.get("tail95_count", 0),
                j_max_err_hz="" if not jc else jc["max_abs_err_hz"],
                j_penalty="" if not jc else jc["penalty"],
                j_advisory_only="" if not jc else jc.get("advisory_only",False),
                challenge_centers="、".join(f"C{p['atom']}" for p in res.get("challenge_centers", [])),
                action=res.get("action", ""),
            )
        )

    for row in summary_rows:
        if row["status"]=="skipped":
            results[row["candidate"]]=row
    (dest / "stereocheck_results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    if summary_rows:
        with (dest / "stereocheck_summary.csv").open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(dict.fromkeys(k for row in summary_rows for k in row)))
            writer.writeheader()
            writer.writerows(summary_rows)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("sdf", type=Path)
    parser.add_argument("--candidate")
    parser.add_argument("--out", type=Path, required=True, help="New report directory")
    args = parser.parse_args()
    try:
        data = evaluate(args.csv, args.sdf, args.candidate)
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "report.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
        )
        (args.out / "report.html").write_text(render(data), encoding="utf-8")
        print(
            data["candidate"],
            data["verdict"],
            "OOD" if data["anomaly"] is None else round(data["anomaly"], 3),
            args.out,
        )
    except (ValueError, KeyError, TypeError, OSError) as e:
        parser.error(str(e))
