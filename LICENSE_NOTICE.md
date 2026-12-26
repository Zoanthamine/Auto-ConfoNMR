# V5 许可与第三方资源 · Licensing and third-party resources

AutoConfoNMR 自编代码、文档和输入模板采用 [MIT License](LICENSE)，Copyright (c) 2026 Zoanthamine。再分发时请保留版权和许可文本。第三方软件和数据各自适用上游许可。

The MIT license covers original AutoConfoNMR code, documentation and templates. Preserve the copyright and license notices. Third-party components and data retain their own terms.

|随附资源 · Bundled resource|用途 · Purpose|上游说明 · Notices|
|---|---|---|
|xTB 6.6.1|构象预筛 · Conformer screening|[许可](confonmr-resources/licenses/xtb-6.6.1/) · [对应源码](confonmr-resources/sources/)|
|Shermo 2.4.1|热力学校正 · Thermochemistry|[Shermo](confonmr-resources/notices/Shermo_LICENSE.txt)|
|isostat（Molclus 工具）|聚类去重 · Clustering|[Molclus](confonmr-resources/notices/Molclus_LICENSE.txt)|

ORCA 7、匹配的 OpenMPI、CREST 3、Open Babel 和 PBS 由站点另行安装。Python 依赖按各自许可使用。计算使用 [V5 参数](profiles/v5_orca7/)，不需要旧版 Excel 工作簿。引用数据和方法请参阅[参考文献](docs/REFERENCES.md)。

Install ORCA 7, compatible OpenMPI, CREST 3, Open Babel and PBS separately. Python packages are subject to their own licenses. V5 reads its calibration profiles directly. See the [resource inventory](confonmr-resources/README.md) for source and checksum records.
