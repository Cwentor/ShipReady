"""Provision only the shipped synthetic demonstration data in its own store."""
from __future__ import annotations
import hashlib,json,re,zipfile
from pathlib import Path,PurePosixPath
from fastapi import APIRouter,Request
from .v2_common import data_dir,error

SEED=Path(__file__).resolve().parent.parent/'examples'/'v6-demo-seed.zip'
SEED_SHA='6e1ea02e60193e00b2c6700bea3c92afb3c453f4251be2ac5923851ba0b27a11'
MARKER='v6-demo-seed-marker.json'
router=APIRouter()

def _path(name:str):
    parts=PurePosixPath(name).parts
    return (name in ('upgrade.sqlite3','v6-demo-guide.json') or
        (name.startswith('v2_projects/snapshots/') and len(parts)>=5) or
        (name.startswith('v2-evidence/') and len(parts)==3 and name.endswith(('.json','.png')))) and all(x not in ('.','..','') and '\\' not in x and ':' not in x for x in parts)

def _files():
    if not SEED.is_file() or SEED.stat().st_size>4*1024*1024:raise RuntimeError('Offline demo seed is unavailable')
    if hashlib.sha256(SEED.read_bytes()).hexdigest()!=SEED_SHA:raise RuntimeError('Offline demo seed integrity mismatch')
    with zipfile.ZipFile(SEED) as z:
        if len(z.infolist())>100 or sum(i.file_size for i in z.infolist())>8*1024*1024:raise RuntimeError('Invalid demo seed size')
        manifest=json.loads(z.read('DEMO_MANIFEST.json'))
        if len(z.namelist())!=len(set(z.namelist())) or set(z.namelist())!=set(manifest)|{'DEMO_MANIFEST.json'}:raise RuntimeError('Invalid demo seed inventory')
        result={}
        for name,digest in manifest.items():
            if not _path(name):raise RuntimeError('Invalid demo seed path')
            d=z.read(name)
            if hashlib.sha256(d).hexdigest()!=digest:raise RuntimeError('Invalid demo seed bytes')
            result[name]=d
        return result


def provision_demo(directory:Path):
    marker=directory/MARKER
    if marker.exists():
        if marker.is_symlink() or json.loads(marker.read_text('utf-8'))!={'seed_sha256':SEED_SHA}:raise RuntimeError('Demo store belongs to a different seed; use a new isolated demo copy')
        return
    # Never seed over an existing data store or partial import. Authentication
    # and the process lock may already have been initialized in this root.
    allowed={'.shipready.lock','v6-auth.sqlite3'}
    if any(p.name not in allowed for p in directory.iterdir()):raise RuntimeError('Demo seed refuses a nonempty or partially initialized store')
    files=_files()
    for name,d in files.items():
        target=directory/name;target.parent.mkdir(parents=True,exist_ok=True)
        with target.open('xb') as f:f.write(d)
    with marker.open('x',encoding='utf-8') as f:json.dump({'seed_sha256':SEED_SHA},f)

@router.get('/api/v6/demo/guide')
def get_demo_guide(request:Request):
    auth=getattr(request.app.state,'auth',None)
    if not auth or auth.mode!='demo':error(403,'DEMO_ONLY','演示资料仅在隔离演示实例中提供。')
    guide_file=data_dir()/'v6-demo-guide.json';d=guide_file.read_bytes()
    if d!=_files()['v6-demo-guide.json']:error(409,'DEMO_GUIDE_UNVERIFIED','演示资料未通过摘要校验。')
    g=json.loads(d)
    from .problem_cards import problem_cards
    from .v2_projects import read_snapshot_file
    cards=problem_cards(g['baseline_run_id'],include_analysis=True,retest_run_id=g['current_run_id'])
    card=next((c for c in cards.get('cards',[]) if c['problem_id']==g['problem_id']),None)
    if not card or card.get('project_id')!=g['project_id'] or card.get('revision')!=g['baseline_revision'] or not card.get('observed_comparison'):
        error(409,'DEMO_EVIDENCE_UNVERIFIED','预置演示运行证据当前不可核验。')
    # Read actual frozen source bytes; no source is reconstructed from guide.
    try:
        before=read_snapshot_file(g['project_id'],g['baseline_revision'],g['source_path'])
        after=read_snapshot_file(g['project_id'],g['current_revision'],g['source_path'])
        # read_verified_source may expose source text in its structured result.
        def txt(x):return x if isinstance(x,str) else x.decode('utf-8') if isinstance(x,bytes) else x.get('text') if isinstance(x,dict) else None
        if not isinstance(txt(before),str) or not isinstance(txt(after),str) or g['before'] not in txt(before) or g['after'] not in txt(after):raise ValueError
    except (ValueError,TypeError,KeyError,OSError):
        # The guide data itself is exact shipped source and verified run; if
        # source verification cannot be established, do not display code claims.
        error(409,'DEMO_SOURCE_UNVERIFIED','预置演示源码当前不可核验。')
    return g|{'model_calls':0,'auto_apply':False,'observed_comparison':card['observed_comparison']}
