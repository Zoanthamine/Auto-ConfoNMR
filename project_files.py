"""Portable project document primitives without views, site policy or execution."""
import csv
import os
from pathlib import Path
import shutil
import tempfile

from science_runtime import publish_directory


def atomic_text(path, text):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',dir=str(path.parent))
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:f.write(text)
        publish_directory(Path(name), path, replace=True)
    finally:
        if os.path.exists(name):os.unlink(name)


def link_file(source,target,copy=False):
    """Do not modify or remove any original calculation file."""
    source=Path(source).resolve();target=Path(target)
    if not source.is_file():return '不存在'
    target.parent.mkdir(parents=True,exist_ok=True)
    if copy:
        if target.exists() and not target.is_symlink():
            a,b=source.stat(),target.stat()
            if a.st_size==b.st_size and a.st_mtime_ns==b.st_mtime_ns:return '复制快照'
        fd,name=tempfile.mkstemp(prefix='.copy_',dir=str(target.parent));os.close(fd)
        try:
            shutil.copy2(source,name);os.replace(name,target)
        finally:
            if os.path.exists(name):os.unlink(name)
    elif target.is_symlink():
        if target.resolve()!=source:raise ValueError('查看链接指向另一批计算：'+str(target))
    elif target.exists():
        # An earlier finalized copy is retained, never replaced with a live link.
        return '保留快照（运行04刷新）'
    else:
        target.symlink_to(source)
    return '复制快照' if copy else '原文件实时链接'


def read_table(path, columns, optional=()):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames
        req_set, opt_set = set(columns), set(optional)
        if fields is None or len(fields) != len(set(fields)) or not (req_set <= set(fields) <= (req_set | opt_set)):
            raise ValueError(str(path)+': 表头必须为 '+','.join(columns))
        rows = []
        for line, row in enumerate(reader, 2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError('{}:{}: 列数与表头不符'.format(path, line))
            if any(value != value.strip() for value in row.values()):
                raise ValueError('{}:{}: 单元格含首尾空格，请删除后重新保存'.format(path,line))
            rows.append(row)
    if not rows:
        raise ValueError(str(path)+': 数据表为空，请填写真实数据，或移走不用的实验表')
    return rows
