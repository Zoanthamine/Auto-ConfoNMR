"""Portable ANN-PRA fill-in tables and report workbook for the Python workflow."""
import csv
import json
from pathlib import Path

EXPERIMENT_HEADER = ['signal','nucleus','ppm']
ASSIGNMENT_HEADER = ['candidate','signal','atoms','hybridization','carbon_type','heavy_atom']


def write_bundle(folder, cfg, output, method, summary=(), shifts=(), descriptors=(), protocol=None):
    """Keep measured inputs empty; computed values are never substituted for them."""
    from spectrum import weighted_shielding
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    folder=Path(folder)
    atoms=weighted_shielding(cfg,Path(output),method)
    signals=set(); assignments=[]
    for cid, values in atoms.items():
        for atom,(element,_) in sorted(values.items()):
            if element!='C':continue
            signal='C'+str(atom);signals.add(signal)
            assignments.append(dict(zip(ASSIGNMENT_HEADER,[cid,signal,str(atom),'','',''])))
    experiments=[{'signal':signal,'nucleus':'C','ppm':''}
                 for signal in sorted(signals,key=lambda s:int(s[1:]))]
    for name,columns,rows in [('experiment_annpra.template.csv',EXPERIMENT_HEADER,experiments),
                               ('assignments_annpra.template.csv',ASSIGNMENT_HEADER,assignments)]:
        with (folder/name).open('w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader();writer.writerows(rows)
    wb=Workbook();wb.remove(wb.active)
    def sheet(name, columns, rows):
        ws=wb.create_sheet(name)
        ws.append(columns)
        for row in rows:
            ws.append([row.get(key) for key in columns])
            # User signal labels are literal text, never executable Excel formulas.
            for cell in ws[ws.max_row]:
                if isinstance(cell.value,str):cell.data_type='s'
        for cell in ws[1]:
            cell.font=Font(color='FFFFFF',bold=True);cell.fill=PatternFill('solid',fgColor='205A87')
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for col in ws.columns:
            letter=col[0].column_letter
            ws.column_dimensions[letter].width=min(42,max(16,max(len(str(c.value or '')) for c in col)+2))
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value,float):cell.number_format='0.000000'
        return ws
    summary=list(summary);shifts=list(shifts);descriptors=list(descriptors)
    sheet('结果',list(summary[0]) if summary else ['candidate','status'],summary)
    sheet('逐碳对照',list(shifts[0]) if shifts else ['candidate','signal','shielding_ppm','delta_exp_ppm'],shifts)
    sheet('描述符',list(descriptors[0]) if descriptors else ['candidate','status'],descriptors)
    sheet('填写实验',EXPERIMENT_HEADER,experiments)
    sheet('填写归属',ASSIGNMENT_HEADER,assignments)
    notes=[('用法','已有屏蔽后，填写CSV，运行03_compare.sh --annpra-only；只用碳谱即可。'),
           ('单候选','一个候选也可运行。输出correct/incorrect分类分数，不是结构正确概率。'),
           ('如何填表','填写实验和填写归属两页是空白模板；按实际归属修改原子号，hybridization填sp2或sp3。'),
           ('导出输入','将两页分别另存为UTF-8 CSV，保留表头。ppm留空不能作为正式实验文件。'),
           ('统计口径','网络描述符按作者排序配对；逐碳对照保留显式原子归属，二者不要混用。'),
           ('重新计算','本工作簿为结果快照，不含可编辑的网络公式。改实验数据后重新运行03，不要修改计算值。'),
           ('方法04','默认使用已算的气相mPW1PW91/6-31G(d)。没有第04套时停止，不自动提交。'),
           ('协议',json.dumps(protocol or {'status':'awaiting_experimental_data'},ensure_ascii=False))]
    ws=sheet('说明',['项目','内容'],[{'项目':a,'内容':b} for a,b in notes])
    ws.column_dimensions['B'].width=105
    for cell in ws['B']:
        cell.alignment=Alignment(wrap_text=True,vertical='top')
    for i in range(2,ws.max_row+1):ws.row_dimensions[i].height=45
    wb.save(folder/'annpra_report.xlsx')
