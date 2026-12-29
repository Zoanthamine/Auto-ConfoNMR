# 公开摘要与原件的边界

B24 只生成待人工复核的本地副本，不提供发送功能。安装器、适配器、日志与支持工具的受信调用方选取机器生成的诊断 JSON，明确传入 `release_summary.export(source, destination, names, approved=...)`。只读输入须为所有者控制的平面暂存目录，输出为独立新目录。只考虑复核 `public/` 内的两份文件，不能发送上层目录。外发还需所有者另行确认。

| 字段 | 允许值 |
| --- | --- |
| version | 5.x.y 或 5.x.y-rcN，各段至多三位 ASCII 数字 |
| environment | simulation、windows、ubuntu、wsl、offline |
| stage | install、probe、query、transfer、schedule、report、support |
| counts | 限定名称与非负整数。无计量依据则不填该项 |
| exit_code、error_class | 0 至 255 和固定错误枚举。成功只能为 none |
| evidence_sha256 | 仅允许已从可信入口另行批准的证据 SHA-256。原始材料内的同名授权无效 |

输出完全重建。安装包、日志、HTML、表格、归档、路径、主机、账号、任务编号及诊断任意文本都不复制或解包。拒绝链接、超限输入、重名键、未知枚举、嵌套计数与无法解析的选中项。文件名固定为 summary.json 和 manifest.json。复核时用 `verify(public, approved=...)` 重查文件边界、字段和字节格式，另对照私有 internal.json 中记录顺序、输入摘要和输出摘要。摘要能检出变化，不能证明发布授权或来源真实性。只用可信计量值，不以样品编号代替计数。
