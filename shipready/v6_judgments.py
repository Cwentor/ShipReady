"""Local human judgments, independent of original immutable run/model evidence."""
from __future__ import annotations
import re
import sqlite3
from contextlib import closing
from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from typing import Literal
from .v2_common import data_dir, error, utc_now

router=APIRouter()
BASE='/api/v6/projects/{project_id}/revisions/{revision}/judgments/{problem_id}'
_ID=re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z')

class Judgment(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    run_id:str
    decision:Literal['PENDING','CONFIRMED','NEEDS_EVIDENCE','DEFERRED']
    note:str
    base_version:int


def _connect():
    path=data_dir()/'v6-judgments.sqlite3'
    if path.is_symlink():raise RuntimeError('Judgment store unavailable')
    c=sqlite3.connect(path,timeout=5);c.row_factory=sqlite3.Row
    c.execute('''CREATE TABLE IF NOT EXISTS judgment_history(project_id TEXT,revision TEXT,problem_id TEXT,run_id TEXT,version INTEGER NOT NULL,decision TEXT NOT NULL,note TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(project_id,revision,problem_id,run_id,version))''')
    return closing(c)


def _key(project_id,revision,problem_id,run_id):
    k=(project_id,revision,problem_id,run_id)
    if not all(isinstance(v,str) and _ID.fullmatch(v) for v in k):error(422,'INVALID_JUDGMENT_SCOPE','判断范围格式无效。')
    return k


def _exists(key,scope="all"):
    project_id,revision,problem_id,run_id=key
    if run_id=='static':
        try:from .v6_source_review import review_source
        except ImportError:return False
        result=review_source(project_id,revision,scope)
        return result.get('project_id')==project_id and result.get('revision')==revision and any(f.get('id')==problem_id for f in result.get('findings',[]))
    from .problem_cards import problem_cards
    result=problem_cards(run_id,include_analysis=False)
    return result.get('project_id')==project_id and result.get('revision')==revision and result.get('run_id')==run_id and any(f.get('problem_id')==problem_id for f in result.get('cards',[]))


def _row(db,key):
    return db.execute('SELECT version,decision,note,updated_at FROM judgment_history WHERE project_id=? AND revision=? AND problem_id=? AND run_id=? ORDER BY version DESC LIMIT 1',key).fetchone()


def _dto(row,key,available=True):
    result=dict(row) if row else {'version':0,'decision':'PENDING','note':'','updated_at':None}
    return result|dict(zip(('project_id','revision','problem_id','run_id'),key))|{'evidence_available':available,'record_kind':'HUMAN_JUDGMENT','alters_evidence':False}

@router.get(BASE)
def get_judgment(project_id:str,revision:str,problem_id:str,run_id:str,scope:str="all"):
    key=_key(project_id,revision,problem_id,run_id)
    available=_exists(key,scope)
    with _connect() as c:row=_row(c,key)
    if not available and not row:error(404,'JUDGMENT_TARGET_NOT_FOUND','本项目、版本和问题不匹配。')
    return _dto(row,key,available)

@router.put(BASE)
def put_judgment(project_id:str,revision:str,problem_id:str,payload:Judgment,run_id:str|None=None,scope:str="all"):
    key=_key(project_id,revision,problem_id,payload.run_id)
    if run_id is not None and run_id!=payload.run_id:error(409,'JUDGMENT_SCOPE_MISMATCH','运行范围不一致。')
    if len(payload.note)>2000 or '\0' in payload.note or payload.base_version<0:error(422,'INVALID_JUDGMENT','备注过长或版本无效。')
    if not _exists(key,scope):error(404,'JUDGMENT_TARGET_NOT_FOUND','问题证据或作用域未核验，不能写入判断。')
    with _connect() as c:
        c.execute('BEGIN IMMEDIATE'); row=_row(c,key);current=row['version'] if row else 0
        if current!=payload.base_version:error(409,'JUDGMENT_STALE','备注已有较新版本，请重新读取后再保存。')
        c.execute('INSERT INTO judgment_history VALUES(?,?,?,?,?,?,?,?)',(*key,current+1,payload.decision,payload.note,utc_now()));c.commit()
        return _dto(_row(c,key),key)

@router.get(BASE+'/history')
def judgment_history(project_id:str,revision:str,problem_id:str,run_id:str,scope:str="all"):
    key=_key(project_id,revision,problem_id,run_id);available=_exists(key,scope)
    with _connect() as c:
        rows=c.execute('SELECT version,decision,note,updated_at FROM judgment_history WHERE project_id=? AND revision=? AND problem_id=? AND run_id=? ORDER BY version DESC LIMIT 200',key).fetchall()
    if not available and not rows:error(404,'JUDGMENT_TARGET_NOT_FOUND','本项目、版本和问题不匹配。')
    return {'rows':[_dto(row,key,available) for row in rows],'evidence_available':available,'record_kind':'HUMAN_JUDGMENT','alters_evidence':False,'limit':200}

@router.post('/api/v6/demo/reset')
def reset_demo(request:Request):
    auth=getattr(request.app.state,'auth',None)
    if auth is None or auth.mode!='demo':error(403,'DEMO_RESET_DENIED','仅独立演示实例可重置。')
    with _connect() as c:c.execute('DELETE FROM judgment_history');c.commit()
    return {'ok':True}
