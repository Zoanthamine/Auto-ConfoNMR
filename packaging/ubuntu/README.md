# Ubuntu 22.04 x86-64 内测安装

安装前先读 deb 旁的 `.install.txt`，无需启动应用。[中英文说明原文 / Before installation](install.txt) 涵盖慢速或受限下载、系统软件源、离线依赖和校验异常。此包的目标为 Ubuntu 22.04 x86-64，原生净机安装尚待验证。

使用桌面软件安装器打开已核对来源和摘要的内部 deb，按系统提示检查依赖和安装位置。系统图形安装器和相应权限由测试环境提供。安装源位于 `/opt/confonmr-internal`，没有安装后脚本。普通用户从应用菜单选择「Auto-ConfoNMR 安装与维护」，查看大小和目标，确认后创建个人应用和快捷方式。工作台默认仅建模。缺库时在软件管理器中修复 `confonmr-internal` 的依赖，重新打开核验过的安装包。请勿替换系统库。

再次打开菜单，选择「否」可预览个人副本的卸载。个人数据和其他版本保留。随后可从软件管理器移除安装源和菜单。更新、修复和回退见[维护说明](../README.md)。系统包的移除不会自动清除个人副本。

## 构建与隔离复验

在同一份干净源码根目录，使用 Linux 普通账号、Python 3.12 和 Ubuntu 的 dpkg-deb。输入为 [build_candidate.py](../../tests/build_candidate.py) 生成的完整 Ubuntu 包和单独核对的 SHA-256。每版选定递增的内部修订号，同版本复建使用同一修订号。输出文件、证据目录须为新路径。

~~~sh
python3.12 -IB -X utf8 packaging/ubuntu/build.py "$KIT" "$KIT_SHA256" "$OUT.deb" --revision 19
/usr/bin/python3 -IB -X utf8 packaging/ubuntu/smoke.py "$OUT.deb" "$DEB_SHA256" "$SAMPLES" "$EVIDENCE"
~~~

第一条在同一目录输出 `<主名>.deb` 和 `<主名>.<Debian 版本>.install.txt`。说明包含包版本、deb 摘要和从本次包元数据提取的直接系统依赖。任一目标已存在时停止。请使用独立的构建输出目录，构建失败或中断时不要分发残留文件。成功后将回执中的 `version`、`sha256`、`install_guide` 和 `install_guide_sha256` 记入独立可信记录，将 deb 与对应说明一同交付。

第二条只用于隔离测试，另备 X11 图形会话、python3-gi、gir1.2-gtk-3.0、x11-utils 和两个不同的合成结构 `A.sdf`、`B.sdf`。检查包元数据、安装归属和依赖，再向临时系统根解包。模拟缺库只改动临时测试脚本。读取菜单指令，用独立 HOME 和空 PATH 启动，向本次 GTK 窗口发送确认。安装后由私有解释器运行 [两轮建模检查](../../tests/check_desktop.py)，再从安装入口移除个人副本并清理临时根。此路径未向真实系统安装或卸载，原生净机、系统图形安装器、提权、正式签名和再分发仍需另验。
