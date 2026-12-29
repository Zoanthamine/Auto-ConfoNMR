# 从完整 GFN2 构象集派生精修工程

**默认关闭，实机精修待验。** 只有受信宿主可以登记来源。普通 Studio 继续从结构开始。新项目需要独立确认，建项不派发计算。

## 先判断能不能用

以 A、B 各 8 帧为例。即使报告导出的 Top-N 也有 8 帧，它仍可能按布居排过序、改过注释或丢弃能量。请从经过独立核验的完整采样归档取材。没有可靠的归档记录就保留新采样。

- 保留便携 ZIP 的候选次序、PDB 和同名、显式氢的 SDF。核对电荷、多重度、采样软件、溶剂与方法。精修方案从 ZIP 和显式编辑产生。示例峰表须先移除。
- 将采样回执中的输入和输出 SHA-256 分别与 SDF 和完整 gfn2.xyz 的原始字节核对。读取 sampling.json 的 gfn2_final_count，核对来源、原子表以及原始电子能清单。历史配置、执行许可、state.json 和完成标记均留在原处。
- 来源清单使用 UTF-8 JSON，最多 8 MiB，候选和帧按原顺序。另在受信位置登记审阅后的文件摘要。自报模型或随文件一起提供的新摘要不能证明来源。即使只改换行，旧建项确认也会失效。

## 制作 v1 清单

以下例子从已独立审核的本地归档投影白名单字段。假定每个候选的归档目录中集中保存下列五份原件。也可从原先的采样子目录读取对应文件。只在新的空目录写出清单。先按受信归档索引核对全部原件的摘要，再复核生成文件的内容和摘要。

```python
import hashlib
import json
from pathlib import Path
from site_probes import fingerprint

def candidate(folder, cid, charge, multiplicity):
    def read(name):
        return json.loads((folder / name).read_bytes())
    old = read("conformers.json")
    receipt = read("receipt.json")
    count = read("sampling.json")["gfn2_final_count"]
    if (old["candidate"] != cid or old["weight_model"] != "gfn2_electronic_energy"
            or old["config"]["charge"] != charge or old["config"]["multiplicity"] != multiplicity
            or old["ensemble_total"] != count or len(old["records"]) != count):
        raise ValueError(cid)
    return dict(id=cid, xyz=(folder / "gfn2.xyz").read_bytes().decode("utf-8"),
                sdf_sha256=receipt["source_sha256"], xyz_sha256=receipt["output_sha256"],
                atom_map=read("atom_map.json"), gfn2_final_count=count,
                records=[dict(id=r["id"], geometry_sha256=fingerprint(r["geometry"]),
                              electronic_energy_hartree=r["electronic_energy_hartree"])
                         for r in old["records"]])

payload = dict(version=1, kind="complete_gfn2", energy_model="gfn2", energy_unit="hartree",
               charge=0, multiplicity=1,
               candidates=[candidate(Path("archive") / cid, cid, 0, 1) for cid in ("A", "B")])
raw = (json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
with open("complete.json", "xb") as out:
    out.write(raw)
print(hashlib.sha256(raw).hexdigest())
```

每帧的有序几何为 `[[元素, x, y, z], …]`，坐标为浮点数，单位 Å。每项原子映射严格含 `input_serial`、`calculation_atom` 和 `element`，两个序号均从 1 起按原位对应。帧 ID 从 `c0001` 连续递增，注释如 `Energy = -17.0001 a.u. #Cluster: 1`。只接受明确的 a.u.、Eh 或 Hartree。核验每帧的序号、能量、几何、键连接与立体，包括之后可能在能窗外的帧。

即使某帧会被能窗排除，也拒绝 CREST 用来标记优化失败的 1.0 Eh 占位值。

## 在向导或命令行建项

在[受信桌面](studio-runs.md)站点目录的相应站点中增加以下可选字段，替换为本机绝对路径和独立批准的 64 位小写十六进制摘要。

```json
{
  "ensembles": {
    "reviewed": {
      "path": "/data/reviewed/complete.json",
      "sha256": "<approved digest>"
    }
  }
}
```

向导选择该站点、来源别名和精修 ZIP。核对来源摘要、帧数、有效能窗、上限、方法、溶剂和预算，再明确同意科学变更。WSL 使用现有固定通道，两个端点均须支持此格式。未登记、漂移、缺伴随 SDF、快速筛选或不完整的来源均拒绝。移除登记后禁止该来源的新提交和重试，仍可查看记录和取消已有任务。

也可在[本地建项命令](local-project.md)的 preview 和 create 两次都追加 `--ensemble complete.json --ensemble-sha256 "$APPROVED_SHA256"`。create 还需要当前计划 ID、`--accept-changes` 和此前不存在的工程目录。并发授权按原规则单独处理。check 只读核对冻结副本。

## 怎样看验收证据

- 来源替换后跳过 CREST 和 OpenConf。后续精修的去重仍需要 isostat。配置中的旧采样偏好不参与本次科学比较，也不会启动采样。
- 新工程保存原样的 inputs/ensemble.json、inputs/ID.xyz、同名 SDF 与计划、回执。保留完整输入后才根据能窗与上限选择。展示数量不决定入选分母。
- 离线回归在首次优化之前停止。实机另获授权后固定软件、模板、方法、输入与资源，核对采样调用为零，逐帧比较选帧、终止、频率、去重、归一化和加权结果，保存原始差值、版本与日志。历史数据重加权只能检验同一批输出。跨机偏差需要单独审查。无实测峰表时仅预测。
