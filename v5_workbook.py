import orca7
from science_runtime import digest
from science_formats import write_csv

def workbook_exports(cfg,assembled,exports,statistics, *, audits=None, polyol=None):
    """One workbook per method, independent probabilities and atom-level provenance."""
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill,Font
    from openpyxl.utils import get_column_letter
    params=orca7.parameters(cfg)
    summary=[]
    allrows=[]
    for method,candidates in assembled.items():
        book=Workbook()
        overview=book.active
        overview.title='候选比较'
        signals=book.create_sheet('逐信号')
        sources=book.create_sheet('标定来源')
        sources.append(['method','solvent','profile','sha256'])
        profile_names=[orca7.SHIELD[method]['dp4plus_profile'],orca7.SHIELD[method]['sts_profile'],'tms_6solv.json','v5_registry.json']
        hx=orca7.SHIELD[method].get('sts_heavy_profile')
        if hx and (orca7.ROOT/hx).is_file():
            profile_names.append(hx)
        for name in profile_names:
            sources.append([method,cfg['solvent'],name,digest(orca7.ROOT/name)])
        dp=statistics.get('dp4plus_'+method,{})
        st=statistics.get('sts_'+method,{})
        p=dp.get('result',{}).get('probabilities_percent',{})
        model=params['dp4'][method]
        for cid,rows in candidates.items():
            detail=st.get('result',{}).get(cid,{})
            entry=dict(method=method,candidate=cid,solvent=cfg['solvent'],**orca7.provenance(cfg["solvent"],method),DP4_status=dp.get('status'),
                       DP4_C_pct=p.get('C_combined',{}).get(cid),DP4_H_pct=p.get('H_combined',{}).get(cid),
                       DP4_CH_pct=p.get('all_combined',{}).get(cid),STS_status=st.get('status','solvent_not_calibrated'),
                       STS_review=' | '.join(s for s in st.get('differences',[]) if 'heavy-atom' in str(s)) or st.get('note',''),
                       STS_Pmean=detail.get('Pmean'),STS_Prel_pct=detail.get('Prel_percent'),
                       STS_MAE=detail.get('MAE'),STS_RMSD=detail.get('RMSE'),
                       DP4_scope='STX150' if cfg['solvent']=='chloroform' else 'exploratory solvent transfer')
            if overview.max_row==1 and overview['A1'].value is None:
                for col,key in enumerate(entry,1):overview.cell(1,col,key)
            overview.append(list(entry.values()))
            summary.append(entry)
            sts_by_id={r['signal']:r for r in detail.get('calibrated_residuals',[])}
            fits=dp.get('result',{}).get('details',{}).get(cid,{}).get('fits',{})
            for row in rows:
                e=row['nucleus']
                u=model['TMS'][e]-row['shielding']
                fit=model['linear_fit'][e]
                global_delta=(u-fit['intercept'])/fit['slope_delta_u_vs_exp']
                fitted=(u-fits[e]['intercept'])/fits[e]['slope'] if e in fits else None
                obs=row['experimental_ppm']
                x=sts_by_id.get(row['signal'],{})
                tag=row.get('heavy_atom') or 'None'
                key=str(row.get('carbon_type'))+'|'+tag
                hx_fit=params['sts'].get(method,{}).get('heavy',{}).get(key) if x else None
                r=dict(method=method,candidate=cid,**orca7.provenance(cfg['solvent'],method),signal=row['signal'],atoms=row['atoms'],nucleus=e,
                       hybridization=row['hybridization'],bucket=row['carbon_type'],experimental_ppm=obs,
                       sigma_ppm=row['shielding'],TMS=model['TMS'][e],delta_u=u,STX150_ppm=global_delta,
                       STX150_error=global_delta-obs,DP4_scaled=fitted,DP4_error=fitted-obs if fitted is not None else None,
                       STS_ppm=x.get('fitted_ppm'),STS_error=x.get('residual_ppm'),STS_p=x.get('p_two_sided'),
                       STS_error_pool=x.get('source_pool'),STS_heavy_atom=tag,
                       STS_HX_sigma_ppm=hx_fit[0]*row['shielding']+hx_fit[1] if hx_fit else None)
                if signals['A1'].value is None:
                    for col,key in enumerate(r,1):signals.cell(1,col,key)
                signals.append(list(r.values()))
                allrows.append(r)
        if audits:
            sheet = book.create_sheet('V6.2 审计')
            sheet.append(['候选', 'CREST', 'B2', 'GFN2', 'D 起点', 'A 去重', '频率', '有效', 'K',
                          '覆盖率', 'ΔG_proxy,N (kcal/mol)', '氢键 0', '氢键 1', '氢键 2+', '警告'])
            times = book.create_sheet('V6.2 用时')
            times.append(['候选', '阶段', '墙钟秒', '分配核时'])
            review = (polyol or {}).get('weight_robustness', {})
            for cid, audit in audits.items():
                flags = list(audit['flags']) + [key for key in ('weight_sensitive', 'scaled_combined_conflict')
                                                if review.get(key)]
                sheet.append([cid, *[audit[k] for k in ('ensemble_total', 'B2', 'GFN2', 'D', 'A', 'freq',
                                                         'valid', 'K', 'coverage')],
                              audit['deltaG_proxy_N'] if not audit['gap_unavailable'] else audit['gap_unavailable'],
                              *[audit['HB_populations'][k] for k in ('0', '1', '2+')], ', '.join(flags)])
                if flags:
                    sheet.cell(sheet.max_row, 15).font = Font(bold=True, color='B42318')
                for name, stage in audit['stages'].items():
                    times.append([cid, name, stage['wall_s'], stage['allocated_core_h']])
        for sheet in book:
            sheet.freeze_panes='C2'
            sheet.auto_filter.ref=sheet.dimensions
            for cell in sheet[1]:
                cell.fill=PatternFill('solid',fgColor='12475B')
                cell.font=Font(bold=True,color='FFFFFF')
            for i,col in enumerate(sheet.columns,1):
                sheet.column_dimensions[get_column_letter(i)].width=min(72,max(14,max(len(str(c.value)) for c in col)+3))
                for cell in col[1:]:
                    if cell.data_type=='f':cell.data_type='s'
                    if isinstance(cell.value,float):cell.number_format='0.000000'
        book.save(exports/(method+'_comparison.xlsx'))
    for file,rows in [('v5_candidates.csv',summary),('v5_signals.csv',allrows)]:
        if rows:write_csv(exports/file,list(rows[0]),rows)
