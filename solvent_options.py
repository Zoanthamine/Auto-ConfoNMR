"""Shared solvent selection for ORCA, CREST ALPB sampling and NMR methods 01–03."""
import re

# name: (Chinese label, Gaussian SCRF spelling, ORCA CPCM spelling, aliases)
SOLVENTS = {
    'chloroform': ('氯仿','Chloroform','chloroform',('chcl3','cdcl3','氯仿')),
    'dmso': ('DMSO','DiMethylSulfoxide','dmso',('dimethylsulfoxide','dmso-d6','二甲基亚砜')),
    'methanol': ('MeOH / 甲醇','Methanol','methanol',('meoh','meod','cd3od','methanol-d4','甲醇')),
    'acetone': ('丙酮','Acetone','acetone',('acetone-d6','丙酮')),
    'water': ('水','Water','water',('h2o','d2o','水')),
    'acetonitrile': ('乙腈','Acetonitrile','acetonitrile',('mecn','acn','cd3cn','乙腈')),
    'pyridine': ('吡啶','Pyridine','pyridine',('c5d5n','pyridine-d5','吡啶')),
    'dmf': ('DMF','n,n-DiMethylFormamide','dmf',('dimethylformamide','n,n-dimethylformamide','dmf-d7','二甲基甲酰胺')),
    'benzene': ('苯','Benzene','benzene',('c6d6','苯')),
    'thf': ('THF / 四氢呋喃','TetraHydroFuran','thf',('tetrahydrofuran','thf-d8','四氢呋喃')),
    'dichloromethane': ('二氯甲烷','DiChloroMethane','dichloromethane',('dcm','ch2cl2','cd2cl2','二氯甲烷')),
}
STS_SOLVENTS = {'chloroform': 'CDCl3', 'dmso': 'DMSO', 'methanol': 'CD3OD'}
POLAR_HBOND_SOLVENTS = frozenset({'acetone', 'dmso', 'methanol', 'water', 'pyridine', 'acetonitrile', 'dmf'})
CREST_ALPB_SOLVENTS = {
    'chloroform': 'chcl3',
    'dmso': 'dmso',
    'methanol': 'methanol',
    'acetone': 'acetone',
    'water': 'water',
    'acetonitrile': 'acetonitrile',
    'dmf': 'dmf',
    'benzene': 'benzene',
    'thf': 'thf',
    'dichloromethane': 'ch2cl2',
}


def sts_parameter_key(solvent='chloroform'):
    from orca7 import REG
    return REG['solvent_transfer'][canonical_solvent(solvent)]


def crest_alpb_solvent(cfg):
    name = canonical_solvent(cfg.get('solvent', 'chloroform'))
    if name not in CREST_ALPB_SOLVENTS:
        raise ValueError(f'CREST/xTB ALPB 不支持 {name}，请显式设置 sampling_solvation = none。')
    return CREST_ALPB_SOLVENTS[name]


def canonical_solvent(value='chloroform'):
    if not isinstance(value,str):
        raise ValueError('溶剂名称必须是字符串')
    text=value.strip().lower().replace('–','-').replace('₆','6').replace('₃','3').replace('₂','2')
    text={'benzene-d6':'benzene','chloroform-d':'chloroform','dichloromethane-d2':'dichloromethane',
          'acetonitrile-d3':'acetonitrile','(cd3)2co':'acetone','(cd3)2so':'dmso','dmsod6':'dmso',
          '氘代氯仿':'chloroform','重水':'water','氘代丙酮':'acetone','氘代甲醇':'methanol',
          '氘代苯':'benzene','氘代乙腈':'acetonitrile','氘代吡啶':'pyridine'}.get(text,text)
    if not text:
        return 'chloroform'
    for name,(_,_,_,aliases) in SOLVENTS.items():
        if text==name or text in aliases:
            return name
    raise ValueError('不支持的溶剂：'+value+'；可选 '+', '.join(SOLVENTS))


def gaussian_solvent(cfg):
    return SOLVENTS[canonical_solvent(cfg.get('solvent','chloroform'))][1]


def orca_model(cfg):
    """An absent marker preserves the gas-phase behavior of older job.json files."""
    setting=cfg.get('orca_solvation')
    if setting is None:
        return 'gas'
    if not isinstance(setting,dict) or setting!={'model':'CPCM'}:
        raise ValueError('orca_solvation 应为 {"model":"CPCM"}；历史气相项目不自动迁移')
    return 'CPCM'


def orca_text(text,cfg):
    """Render one solvation keyword without altering the electronic method/basis."""
    name=canonical_solvent(cfg.get('solvent','chloroform'))
    model=orca_model(cfg)
    if re.search(r'(?im)^\s*%cpcm\b|\bSMD\s*\(',text):
        raise ValueError('ORCA模板含另一套溶剂设置，请使用标准CPCM模板')
    pattern=r'(?i)[ \t]+CPCM\([^\n)]*\)'
    matches=re.findall(pattern,text)
    if len(matches)>1:
        raise ValueError('ORCA模板有重复CPCM设置')
    # The historical default route ended in one space; retain its exact bytes
    # when a legacy job is rendered against the new default template.
    from orca7 import REG
    keyword=' CPCM('+REG['cpcm_solvent_map'][name]+')' if model=='CPCM' else ' '
    if matches:
        return re.sub(pattern,lambda _:keyword,text)
    if model=='gas':
        return text
    routes=re.findall(r'(?m)^![^\n]*',text)
    if len(routes)!=1:
        raise ValueError('ORCA模板应包含一行简单输入')
    return text.replace(routes[0],routes[0].rstrip()+keyword,1)


def metadata(cfg):
    model=orca_model(cfg)
    return {'model':model,'solvent':canonical_solvent(cfg.get('solvent','chloroform')) if model!='gas' else None}
