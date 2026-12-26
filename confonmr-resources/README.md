# V5 Linux x86-64 辅助资源 · Runtime resources

在 [集群配置](../config/cluster.example.json) 中将 resource_bundle 指向此目录，software.shermo 指向 bin/Shermo，software.crest 指向独立安装的 CREST 3。保留目录层级和执行权限。站点应另行核实动态库兼容性。

Set resource_bundle to this directory. Use bin/Shermo for thermochemistry and configure an external CREST 3 installation. Preserve executable permissions. Check shared libraries on the compute nodes.

|文件 · Files|用途 · Purpose|
|---|---|
|bin/xtb, share/xtb/|xTB 6.6.1 和参数 · executable and parameters|
|bin/Shermo|Shermo 2.4.1 热校正 · thermal corrections|
|isostat|Molclus 独立聚类工具 · standalone clustering tool|
|licenses/, notices/, sources/|上游许可、引用和源码 · notices and source archives|
|[SOURCES.json](SOURCES.json), [SHA256SUMS.txt](SHA256SUMS.txt)|来源与校验 · provenance and checksums|

~~~bash
cd confonmr-resources
sha256sum -c SHA256SUMS.txt
bin/xtb --version
~~~

[许可 / Licenses](../LICENSE_NOTICE.md) · [中文](../README.md) · [English](../README.en.md)
