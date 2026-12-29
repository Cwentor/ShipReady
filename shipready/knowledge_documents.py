"""Project-local immutable document bytes, source citations and draft-only suggestions."""
from __future__ import annotations
import base64
import binascii
import hashlib
import json
import re
import time
from contextlib import contextmanager
from pathlib import PurePath
from .v2_common import connect,error,new_id,utc_now
from .knowledge_document_parser import parse_document,DocumentError,MAX_FILES,MAX_BATCH_BYTES,MAX_FILE_BYTES

_ID=re.compile(r'doc_[0-9a-f]{32}\Z')
_HASH=re.compile(r'[0-9a-f]{64}\Z')
_SEG=re.compile(r's[0-9]{4}\Z')
_MAX_DOCS=80;_MAX_VERSIONS=20;_MAX_PROJECT_BYTES=25*1024*1024

def sha(raw):return hashlib.sha256(raw).hexdigest()
def canon(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def fail(c,m,status=422):error(status,c,m)
def _validate(cond,msg):
    if not cond:fail('INVALID_DOCUMENT',msg)
def _project(project_id,revision):
    from .v2_projects import get_revision
    _validate(isinstance(revision,str) and 0<len(revision)<=128,'请选择固定项目版本。')
    get_revision(project_id,revision)

def ensure_schema(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS v2_knowledge_documents(
        project_id TEXT NOT NULL, document_id TEXT NOT NULL, version INTEGER NOT NULL, revision TEXT NOT NULL,
        filename TEXT NOT NULL, content_sha256 TEXT NOT NULL, original BLOB NOT NULL, metadata TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY(project_id,document_id,version))''')
    conn.execute('''CREATE TABLE IF NOT EXISTS v2_knowledge_segments(
        project_id TEXT NOT NULL,document_id TEXT NOT NULL,version INTEGER NOT NULL,segment_id TEXT NOT NULL,
        locator TEXT NOT NULL,format TEXT NOT NULL,text TEXT NOT NULL,text_sha256 TEXT NOT NULL,
        PRIMARY KEY(project_id,document_id,version,segment_id),
        FOREIGN KEY(project_id,document_id,version) REFERENCES v2_knowledge_documents(project_id,document_id,version))''')

@contextmanager
def db(init=False):
    conn=connect()
    try:
        if init:ensure_schema(conn);conn.commit()
        yield conn
    finally:conn.close()

def exists(conn):return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_knowledge_documents'").fetchone())
def _filename(name):
    _validate(isinstance(name,str) and 1<=len(name)<=160 and all(c.isprintable() for c in name) and not re.search(r'[/\\:\x00-\x1f]',name) and name not in ('.','..'),'文档名必须是安全的文件名。')
    return name

def _id(value):return isinstance(value,str) and bool(_ID.fullmatch(value))
def _version(value):return type(value) is int and 1<=value<=_MAX_VERSIONS

def _row(conn,project_id,doc_id,version=None):
    if not exists(conn) or not _id(doc_id):return None
    q='SELECT * FROM v2_knowledge_documents WHERE project_id=? AND document_id=?'
    args=(project_id,doc_id)
    if version is not None:q+=' AND version=?';args+=version,
    return conn.execute(q+' ORDER BY version DESC LIMIT 1',args).fetchone()

def _metadata(row, latest_version=None):
    return {'project_id':row['project_id'],'revision':row['revision'],'document_id':row['document_id'],'version':row['version'],
            'filename':row['filename'],'sha256':row['content_sha256'],'bytes':len(row['original']),'created_at':row['created_at'],
            'latest_version':latest_version or row['version'],'is_latest':(latest_version or row['version'])==row['version'],**{k:v for k,v in json.loads(row['metadata']).items() if k!='segment_manifest'}}

def source_ref(row,seg):
    return {'document_id':row['document_id'],'version':row['version'],'segment_id':seg['segment_id'],
            'document_sha256':row['content_sha256'],'text_sha256':seg['text_sha256']}

def normalize_reference(ref):
    _validate(isinstance(ref,dict) and set(ref)=={'document_id','version','segment_id','document_sha256','text_sha256'} and _id(ref['document_id']) and _version(ref['version']) and isinstance(ref['segment_id'],str) and bool(_SEG.fullmatch(ref['segment_id'])) and all(isinstance(ref[k],str) and bool(_HASH.fullmatch(ref[k])) for k in ('document_sha256','text_sha256')),'原文引用必须包含固定文档版本、段落和摘要。')
    return dict(ref)

def locator_label(loc):
    if loc['kind']=='docx_paragraph':
        label=f"段落 {loc['paragraph']}"
        if 'table' in loc:label+=f" · 表 {loc['table']} 行 {loc['row']} 列 {loc['cell']}"
        return label
    page=f"第 {loc['page']} 页 · " if 'page' in loc else ''
    return page+f"L{loc['start_line']}-L{loc['end_line']}"

def _source(row,seg):
    loc=json.loads(seg['locator']);out={'document':row['filename'],'paragraph':locator_label(loc),'text':seg['text'],
       'format':seg['format'],'document_ref':source_ref(row,seg)}
    if 'start_line' in loc:out.update(start_line=loc['start_line'],end_line=loc['end_line'])
    return out

def _segment_manifest_digest(seg):
    return sha(canon({"segment_id":seg["segment_id"],"locator":json.loads(seg["locator"]),
                      "format":seg["format"],"text_sha256":seg["text_sha256"]}).encode("utf-8"))

def _verified_segment(doc,seg):
    if seg is None:return False
    try:
        meta=json.loads(doc["metadata"]);sealed=meta.get("segment_manifest",{})
        return (meta.get("extraction_sha256")==sha(canon(sealed).encode("utf-8")) and sealed.get(seg["segment_id"])==_segment_manifest_digest(seg) and
                sha(seg["text"].encode("utf-8"))==seg["text_sha256"])
    except (ValueError,KeyError,TypeError,AttributeError,UnicodeError):
        return False

def resolved_source(conn,project_id,revision,ref,*,current=True):
    ref=normalize_reference(ref)
    doc=_row(conn,project_id,ref['document_id'],ref['version'])
    latest=_row(conn,project_id,ref['document_id'])
    if doc is None or latest is None or doc['revision']!=revision:
        fail('DOCUMENT_REFERENCE_INVALID','文档引用不属于指定项目版本。',409)
    if current and latest['version']!=doc['version']:
        fail('DOCUMENT_VERSION_STALE','文档已有新版本；旧规则只能用于历史展示。请重新核对。',409)
    seg=conn.execute('SELECT * FROM v2_knowledge_segments WHERE project_id=? AND document_id=? AND version=? AND segment_id=?',
                     (project_id,ref['document_id'],ref['version'],ref['segment_id'])).fetchone()
    if (not _verified_segment(doc,seg) or doc['content_sha256']!=ref['document_sha256'] or sha(doc['original'])!=ref['document_sha256'] or
        seg['text_sha256']!=ref['text_sha256'] or sha(seg['text'].encode('utf-8'))!=ref['text_sha256']):
        fail('DOCUMENT_REFERENCE_INVALID','原文或段落摘要不匹配。',409)
    return _source(doc,seg)

def require_source(conn,project_id,revision,source,*,current=True):
    if 'document_ref' in source:
        if resolved_source(conn,project_id,revision,source['document_ref'],current=current)!=source:
            fail('DOCUMENT_REFERENCE_INVALID','原文和固定引用不一致；不能改写原文。',409)

def current_source_status(conn,project_id,revision,source):
    if 'document_ref' not in source:return 'MANUAL'
    from fastapi import HTTPException
    try:require_source(conn,project_id,revision,source);return 'CURRENT'
    except HTTPException as exc:
        return 'STALE' if isinstance(exc.detail,dict) and exc.detail.get('code')=='DOCUMENT_VERSION_STALE' else 'UNVERIFIED'

def rule_source_status(conn,rule):
    status=current_source_status(conn,rule["project_id"],rule["revision"],rule["source"])
    if status=="CURRENT" and conflict_hints(conn,rule["project_id"],rule["revision"],rule["source"]) and not (rule.get("document_review") or {}).get("conflict_resolution"):
        return "CONFLICT"
    return status

def document_case_rule_ids(conn,case):
    """Only exact locally stored document-backed rule IDs, no body exported."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_knowledge_requirements'").fetchone():return set()
    from .v2_knowledge import parse_requirement_ref
    result=set()
    for raw in case.get("requirement_refs",[]):
        ref=parse_requirement_ref(raw)
        if ref is None:continue
        row=conn.execute("SELECT definition FROM v2_knowledge_requirements WHERE project_id=? AND requirement_id=? AND requirement_version=?",(case["project_id"],*ref)).fetchone()
        if row is not None and json.loads(row["definition"]).get("source",{}).get("document_ref"):
            result.add(ref[0])
    return result

def _affected(conn,project_id,doc_id,latest_version):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_knowledge_requirements'").fetchone():return {'requirements':[],'cases':[]}
    from .v2_knowledge import requirement_reference,parse_requirement_ref
    affected=[];refs=set()
    for r in conn.execute('SELECT * FROM v2_knowledge_requirements WHERE project_id=?',(project_id,)):
        item=json.loads(r['definition']);dr=item.get('source',{}).get('document_ref',{})
        if dr.get('document_id')==doc_id and dr.get('version',latest_version)<latest_version:
            ref=requirement_reference(r['requirement_id'],r['requirement_version']);refs.add(parse_requirement_ref(ref));affected.append({'reference':ref,'revision':r['revision'],'title':item['title'],'review_state':r['review_state'],'document_version':dr['version']})
    cases=[]
    if refs and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_cases'").fetchone():
        for c in conn.execute('SELECT * FROM v2_cases WHERE project_id=?',(project_id,)):
            d=json.loads(c['definition'])
            if any(parse_requirement_ref(r) in refs for r in d.get('requirement_refs',[])):
                cases.append({'case_id':c['case_id'],'case_version':c['case_version'],'title':d['title'],'review_state':c['review_state']})
    return {'requirements':affected,'cases':cases}

def _public_doc(conn,row,with_segments=False):
    latest=_row(conn,row['project_id'],row['document_id'])['version']
    out=_metadata(row,latest)
    out['affected']=_affected(conn,row['project_id'],row['document_id'],latest)
    if with_segments:
        if sha(row['original'])!=row['content_sha256']:fail('DOCUMENT_REFERENCE_INVALID','原始文档摘要已失效。',409)
        segments=[]
        for s in conn.execute('SELECT * FROM v2_knowledge_segments WHERE project_id=? AND document_id=? AND version=? ORDER BY segment_id',(row['project_id'],row['document_id'],row['version'])):
            if not _verified_segment(row,s):fail('DOCUMENT_REFERENCE_INVALID','段落内容或位置摘要已失效。',409)
            segments.append({'reference':source_ref(row,s),'locator':json.loads(s['locator']),'source':_source(row,s),'suggestions':suggestions(s['text'])})
        out['segments']=segments
    return out

def import_documents(project_id,payload):
    _validate(isinstance(payload,dict) and set(payload)=={'revision','files'},'批量导入字段无效。')
    revision=payload['revision'];_project(project_id,revision);files=payload['files']
    _validate(isinstance(files,list) and 1<=len(files)<=MAX_FILES,'每批最多八个文档。')
    parsed=[];total=0;seen=set();deadline=time.monotonic()+30
    for item in files:
        _validate(isinstance(item,dict) and set(item) in ({'filename','content_base64'},{'filename','content_base64','document_id','base_version'}),'文档字段无效。')
        name=_filename(item['filename']);encoded=item['content_base64']
        _validate(isinstance(encoded,str) and len(encoded)<=((MAX_FILE_BYTES+2)//3)*4,'文档编码大小超过上限。')
        try:raw=base64.b64decode(encoded,validate=True)
        except (binascii.Error,ValueError):fail('DOCUMENT_INVALID','文档 Base64 无效。')
        total+=len(raw)
        if total>MAX_BATCH_BYTES:fail('DOCUMENT_LIMIT','批次总大小超过 1200 KiB。',413)
        did=item.get('document_id');base=item.get('base_version')
        if did is not None or base is not None:
            _validate(_id(did) and _version(base) and did not in seen,'修订须指定唯一文档及准确前一版本。');seen.add(did)
        if time.monotonic()>deadline:fail("DOCUMENT_BATCH_TIMEOUT","批量文档解析超时，请分批处理。",408)
        try:meta=parse_document(name,raw)
        except DocumentError as exc:fail(exc.code,str(exc),413 if exc.code=='DOCUMENT_LIMIT' else 422)
        if time.monotonic()>deadline:fail("DOCUMENT_BATCH_TIMEOUT","批量文档解析超时，请分批处理。",408)
        parsed.append((name,raw,did,base,meta))
    with db(init=True) as conn,conn:
        conn.execute('BEGIN IMMEDIATE')
        count,used=conn.execute('SELECT count(DISTINCT document_id),coalesce(sum(length(original)),0) FROM v2_knowledge_documents WHERE project_id=?',(project_id,)).fetchone()
        if count+sum(did is None for _,_,did,_,_ in parsed)>_MAX_DOCS or used+total>_MAX_PROJECT_BYTES:fail('DOCUMENT_LIMIT','项目知识库文档/原件总大小达到上限。',409)
        result=[]
        for name,raw,did,base,meta in parsed:
            if did is not None:
                old=_row(conn,project_id,did)
                if old is None or old['version']!=base or base==_MAX_VERSIONS:fail('DOCUMENT_VERSION_STALE','指定文档不存在、版本冲突或达到版本上限。',409)
                version=base+1
            else:did=new_id('doc');version=1
            segments=meta.pop('segments');meta['segment_count']=len(segments)
            stored=[{'segment_id':f's{i:04d}','locator':canon(seg['locator']),'format':seg['format'],
                     'text':seg['text'],'text_sha256':sha(seg['text'].encode('utf-8'))} for i,seg in enumerate(segments,1)]
            meta['segment_manifest']={s['segment_id']:_segment_manifest_digest(s) for s in stored}
            meta['extraction_sha256']=sha(canon(meta['segment_manifest']).encode('utf-8'))
            conn.execute('INSERT INTO v2_knowledge_documents VALUES (?,?,?,?,?,?,?,?,?)',(project_id,did,version,revision,name,sha(raw),raw,canon(meta),utc_now()))
            for seg in stored:
                conn.execute('INSERT INTO v2_knowledge_segments VALUES (?,?,?,?,?,?,?,?)',(project_id,did,version,seg['segment_id'],seg['locator'],seg['format'],seg['text'],seg['text_sha256']))
            result.append(_public_doc(conn,_row(conn,project_id,did,version)))
        return {'project_id':project_id,'revision':revision,'documents':result,'model_calls':0}

def list_documents(project_id,revision):
    _project(project_id,revision)
    with db() as conn:
        if not exists(conn):return []
        rows=conn.execute('SELECT * FROM v2_knowledge_documents WHERE project_id=? AND revision=? ORDER BY document_id,version DESC',(project_id,revision)).fetchall()
        groups={}
        for row in rows:groups.setdefault(row['document_id'],[]).append(row)
        return [{**_public_doc(conn,items[0]),'versions':[_metadata(r,_row(conn,project_id,r['document_id'])['version']) for r in items]} for items in groups.values()]

def get_document(project_id,doc_id,version=None):
    if version is not None:_validate(_version(version),'文档版本无效。')
    with db() as conn:
        row=_row(conn,project_id,doc_id,version)
        if row is None:fail('DOCUMENT_NOT_FOUND','文档不存在或不属于该项目。',404)
        return _public_doc(conn,row,True)

def search_documents(project_id,revision,q,limit=30):
    _project(project_id,revision)
    _validate(isinstance(q,str) and 1<=len(q.strip())<=120 and type(limit) is int and 1<=limit<=50,'请输入简短关键词（最多 120 字符）。')
    terms=q.strip().casefold().split();out=[]
    with db() as conn:
        if not exists(conn):return {'results':[],'project_id':project_id,'revision':revision}
        rows=conn.execute('''SELECT d.document_id,d.version,d.filename,d.content_sha256,s.segment_id,s.text,s.text_sha256,s.locator,s.format FROM v2_knowledge_segments s JOIN v2_knowledge_documents d USING(project_id,document_id,version)
            WHERE d.project_id=? AND d.revision=? AND NOT EXISTS (SELECT 1 FROM v2_knowledge_documents n WHERE n.project_id=d.project_id AND n.document_id=d.document_id AND n.version>d.version) ORDER BY d.document_id,s.segment_id''',(project_id,revision))
        for r in rows:
            raw=r['text'].casefold()
            if all(t in raw for t in terms):
                source=resolved_source(conn,project_id,revision,source_ref(r,r))
                out.append({'reference':source['document_ref'],'source':source,'locator':json.loads(r['locator']),'suggestions':suggestions(source['text'])})
                if len(out)>=limit:break
        return {'project_id':project_id,'revision':revision,'results':out}

# These are non-executable prompts for a human reviewer, not business truth.
# Integer boundaries are inputs to consider only; no inferred PASS/FAIL.
_BOUND=re.compile(r'(?:至少|至多|不超过|不少于|不低于|不高于|最大|最小|大于|小于|minimum\s+|maximum\s+|at least\s+|at most\s+|<=|>=|≤|≥)\s*(-?\d{1,9})(?!\d|[.,]\d)',re.I)
_ROLE=re.compile(r'权限|角色|只读|管理员|禁止|不得|只允许|role|permission|read.only|\b(?:can|cannot|may|must not|allowed|denied)\b',re.I)
_EXCEPTION=re.compile(r'例外|除外|除非|但[是]?|unless|except|however',re.I)
_RANGE=re.compile(r'(?<![\d.])(?:between\s+)?(-?\d{1,9})\s*(?:and|到|至|~|～|–|—|\.\.)\s*(-?\d{1,9})(?!\d|[.,]\d)',re.I)
def suggestions(text):
    out=[];bounds=[int(m.group(1)) for m in list(_BOUND.finditer(text))[:3]]
    for m in list(_RANGE.finditer(text))[:2]:
        lo,hi=map(int,m.groups())
        if lo<hi:bounds.extend((lo,hi))
    for n in list(dict.fromkeys(bounds))[:3]:
        for name,v in [('BELOW',n-1),('AT',n),('ABOVE',n+1)]:
            row={'kind':'BOUNDARY_'+name,'input':str(v),'expected':None,'note':'仅建议边界输入；须确认单位、范围、例外及独立预期。'}
            if row not in out:out.append(row)
    if _ROLE.search(text):out.append({'kind':'ROLE_CONTROL','input':'批准角色与未授权角色分别验证','expected':None,'note':'无服务端证据时 UI 可见性不能证明写入权限。'})
    if _EXCEPTION.search(text):out.append({'kind':'EXCEPTION','input':'例外条件成立 / 不成立分别验证','expected':None,'note':'需要核对例外条件，不能推定相反结果。'})
    if not out:out.append({'kind':'REVIEW','input':'正常与异常路径','expected':None,'note':'需要独立确认预期及实际可执行步骤。'})
    return out

# Finite permission grammar, not a business-rule evaluator. Matching opposite
# wording is a review hint only: roles, exceptional conditions and effective
# scope still require human confirmation. No verbs, objects or role names are
# enumerated; compound clauses use their own grammatical subject or inherit
# a subject only within the same sentence.
_EN_MODAL=re.compile(
    r"\b(?:(?P<negative>(?:must|shall|may|can)\s+(?:not|never)|cannot|"
    r"(?:is|are)\s+(?:not\s+(?:allowed|permitted)\s+to|"
    r"(?:prohibited|forbidden)\s+(?:from|to)))|"
    r"(?P<positive>(?:is|are)\s+(?:allowed|permitted)\s+to|must|shall|may|can))\b",
    re.I)
_COORDINATOR=re.compile(r"\b(?:and|but|yet|whereas|while|however)\b|[;；|]",re.I)
_SCOPE_WORD=re.compile(r"\b(?:for|during|when|unless|except|if|provided|under|within|"
                       r"before|after|in|on|at|with|without|only(?:\s+when|\s+if)?)\b",re.I)
_LEADING_SCOPE=re.compile(r"^\s*(?:for|during|when|unless|except|if|provided|under|within|before|after|in|on|at|with|without)\b",re.I)
_PRONOUNS={"it","they","he","she","this role","that role","these roles","those roles"}
_ARTICLES={"a","an","the"}


def _tokens(text):
    return re.findall(r"[^\W_]+(?:['’\-][^\W_]+)*",text.casefold())


def _singular(word):
    # Small morphology normalization only; preserve object adjectives/other
    # tokens. This permits obvious singular/plural references, not synonyms.
    if len(word)>4 and word.endswith("ies"):
        return word[:-3]+"y"
    if word.endswith(("ches","shes","xes","zes","sses")):
        return word[:-2]
    if len(word)>3 and word.endswith("s") and not word.endswith(("ss","us","is")):
        return word[:-1]
    return word


# Structural prefixes are recognized by punctuation/numbering syntax, not
# a list of assumed roles or business vocabulary. For bare uppercase IDs /
# titles, retain the removed text as identity context: the remainder is a
# candidate role, never a claim that the prefix cannot be part of a role.
_MD_LEAD=re.compile(r"^(?:#{1,6}\s+|>\s*|[-+*]\s+|\[[ xX]\]\s+)")
_NUM_LABEL=re.compile(r"^(?:(?:\d{1,5}\.){1,5}\d{1,5}[.)]?|\d{1,5}[.)]|\(\d{1,5}\)|\d{1,5}\s*[-–—])(?=\s|:|$)\s*:?\s*")
_ID_TOKEN=r"[A-Z][A-Z0-9]{0,15}[-_.]\d{1,8}(?:[-_.]\d{1,8})*"
_ID_LABEL=re.compile(rf"^(?:\[\s*{_ID_TOKEN}\s*\]|\(\s*{_ID_TOKEN}\s*\)|(?:\*\*|__|`)?{_ID_TOKEN}(?:\*\*|__|`)?)(?=\s|:|$)\s*:?\s*")
_NAMED_SECTION=re.compile(r"^(?:(?:section|clause|article|requirement|item|paragraph|rule)\s+|§\s*)\d{1,6}(?:[.-]\d{1,6})*(?:[):.\-–—]\s*|\s+|$)",re.I)

_BRACKET_CODE=re.compile(r"^(?:\[([A-Z0-9]{2,64})\]|\(([A-Z0-9]{2,64})\))(?=\s|:|$)\s*:?\s*")
_HIERARCHY_CODE=re.compile(r"^(?:L|LV|LVL|LEVEL|TIER|GRADE|RANK|CLASS|BAND|STAGE|GROUP)\d+$")


def _alnum_doc_code(token):
    return (isinstance(token,str) and bool(re.fullmatch(r"[A-Z0-9]{2,64}",token)) and
            any("A"<=ch<="Z" for ch in token) and any("0"<=ch<="9" for ch in token))


def _bare_actor_core(prefix):
    """An extra standalone uppercase letter+digit token might be a *document*
    label, but might also be part of a real role. Retain the full actor as
    the authoritative parsed subject; yield only a separate review candidate
    if the remainder is an explicit, exactly named role. Never infer a core
    from a single coded role, two codes, or a conventional role-level marker.
    """
    parts=prefix.strip().split(maxsplit=1)
    if len(parts)!=2:return None,None
    token=parts[0].strip("*_`");rest=parts[1].strip(" *_`")
    if (not _alnum_doc_code(token) or _HIERARCHY_CODE.fullmatch(token) or
            not re.search(r"\broles?\s*$",rest,re.I)):
        return None,None
    if _alnum_doc_code(rest.split(maxsplit=1)[0].strip("*_`")):return None,None
    words=_tokens(rest)
    if words and words[0] in _ARTICLES:words.pop(0)
    if words and words[-1] in {"role","roles"}:words.pop()
    if not 1<=len(words)<=11:return None,None
    return tuple(words),token



def _structural_actor_prefix(prefix):
    text=prefix.strip()
    labels=[]
    # Markdown table rows may put the actor in its own column. Only
    # the last populated cell immediately before the modal is a candidate
    # subject; earlier cells are context, not alternate roles.
    if "|" in text and (text.startswith("|") or text.endswith("|") or text.count("|")>=2):
        cells=[c.strip() for c in text.split("|") if c.strip()]
        if cells:
            labels.extend(cells[:-1]);text=cells[-1]
            if re.fullmatch(r"\d{1,6}",text):
                labels.append(text);text=""
        else:text=""
    # Strip a finite sequence of recognized markup/number IDs and a
    # colon-delimited label, leaving an actual explicit subject.
    for _ in range(12):
        text=text.strip()
        bracket=_BRACKET_CODE.match(text)
        if bracket:
            code=bracket.group(1) or bracket.group(2)
            if _alnum_doc_code(code):
                remaining=text[bracket.end():].strip()
                if re.fullmatch(r"roles?",remaining,re.I):
                    text=code+" "+remaining
                    break
                labels.append(bracket.group().strip());text=remaining;continue
        marker=next((m for pat in (_MD_LEAD,_NUM_LABEL,_ID_LABEL,_NAMED_SECTION)
                     if (m:=pat.match(text))),None)
        if marker:
            remaining=text[marker.end():].strip()
            if _ID_LABEL.match(text) and re.fullmatch(r"roles?",remaining,re.I):
                # A code directly naming a role is its identity, not a
                # clause number. Preserve it verbatim (e.g. code + role).
                break
            labels.append(marker.group().strip());text=remaining;continue
        if ":" in text:
            left,right=text.split(":",1)
            # "X role: may ..." explicitly gives the subject in its label.
            # Otherwise a label with no subject leaves the actor unknown.
            if left.strip() and len(left)<=180 and (right.strip() or not re.search(r"\broles?\s*$",left,re.I)):
                labels.append(left.strip());text=right;continue
        break
    # Common emphasis around an explicit subject is presentation syntax.
    text=text.strip(" \t,*_`")
    return text,tuple(x[:180] for x in labels[:12] if x)


def _actor_context(prefix,inherited):
    prefix,labels=_structural_actor_prefix(prefix)
    prefix=prefix.strip(" \t,:—–-")
    qualifiers=[]
    # A leading exception is not part of the role identity. Retain its
    # literal scope separately; a subordinate modal is not an assertion.
    if _LEADING_SCOPE.match(prefix):
        if "," in prefix:
            q,prefix=prefix.split(",",1);qualifiers.append(q.strip())
        else:
            qualifiers.append(prefix)
            return None,qualifiers,labels,"SUBORDINATE_NOT_ASSERTED",None
    if prefix:
        scope=_SCOPE_WORD.search(prefix)
        if scope and prefix[:scope.start()].strip(" ,"):
            qualifiers.append(prefix[scope.start():].strip(" ,"))
            prefix=prefix[:scope.start()].strip(" ,")
    if not prefix or prefix.casefold() in _PRONOUNS:
        if inherited is not None:
            actor,old_labels,state,core=inherited
            combined=tuple(dict.fromkeys(old_labels+labels))[:12]
            return actor,qualifiers,combined,"DECORATED_ROLE_REVIEW" if actor is not None and combined else state,core
        return None,qualifiers,labels,"UNKNOWN_ROLE",None
    # Composite/ambiguous subjects cannot be assigned to a guessed role.
    # Keep the explicit permission predicate as UNKNOWN_ROLE for potential
    # review if an opposite, same-action/object clause is found.
    if re.search(r"\b(?:and|or|nor)\b|[,/|:#\[\]]",prefix,re.I):
        return None,qualifiers,labels+((prefix[:180]),),"UNKNOWN_ROLE",None
    words=_tokens(prefix)
    if words and words[0] in _ARTICLES:words.pop(0)
    if words and words[-1] in {"role","roles"}:words.pop()
    if not 1<=len(words)<=12 or len(prefix)>180:
        return None,qualifiers,labels+((prefix[:180]),),"UNKNOWN_ROLE",None
    core,code=_bare_actor_core(prefix)
    if core is not None:
        # Do not strip this token from the actor. It may be a genuine
        # coded or qualified role name; metadata interpretation is unknown.
        labels=tuple(dict.fromkeys(labels+(code,)))[:12]
    return tuple(words),qualifiers,labels,"DECORATED_ROLE_REVIEW" if labels else "EXPLICIT_ROLE",core


def _action_context(tail):
    qualifiers=[]
    if "|" in tail:
        cell,*rest=tail.split("|")
        context=" | ".join(c.strip() for c in rest if c.strip())
        if context:qualifiers.append("table context: "+context[:180])
        tail=cell
    tail=tail.strip(" \t,:.!?。！？*_`")
    if not tail or len(tail)>600:return None
    if re.match(r"^only\b",tail,re.I):
        qualifiers.append("only");tail=tail[4:].lstrip()
    if re.match(r"^(?:necessarily|always|required\s+to|need\s+to|be\s+required\s+to)\b",tail,re.I):
        # Not required / not always permitted is not a categorical denial.
        return None
    scope=_SCOPE_WORD.search(tail)
    if scope and len(_tokens(tail[:scope.start()]))>=2:
        qualifiers.append(tail[scope.start():].strip(" ,"))
        tail=tail[:scope.start()].strip(" ,")
    words=_tokens(tail)
    if not words or len(words)>24:return None
    verb=words[0]
    obj=tuple(_singular(w) if i==len(words)-1 else w
              for i,w in enumerate(words[1:],1) if w not in _ARTICLES)
    return verb,obj,qualifiers


def _permission_clauses(text):
    clauses=[]
    # Never carry a role across sentences or paragraphs.
    for sentence in re.split(r"[\r\n]+|(?<=[.!?。！？])\s+",text):
        if not sentence.strip():continue
        matches=list(_EN_MODAL.finditer(sentence))
        if not matches or len(matches)>16:continue
        bounds=[];ambiguous=False
        for left,right in zip(matches,matches[1:]):
            gap=sentence[left.end():right.start()]
            separators=list(_COORDINATOR.finditer(gap))
            if separators:
                sep=separators[-1]
                bounds.append((left.end()+sep.start(),left.end()+sep.end()))
            elif "," in gap:
                sep=gap.rfind(",");bounds.append((left.end()+sep,left.end()+sep+1))
            else:
                # Nested modal without a coordinated clause is not safe to
                # assign e.g. "ensure that another role may ...".
                ambiguous=True;break
        if ambiguous:continue
        inherited=None
        for i,modal in enumerate(matches):
            prefix_start=bounds[i-1][1] if i else 0
            body_end=bounds[i][0] if i<len(bounds) else len(sentence)
            actor,actor_scope,actor_labels,actor_state,actor_core=_actor_context(sentence[prefix_start:modal.start()],inherited)
            if actor_state=="SUBORDINATE_NOT_ASSERTED":
                continue
            inherited=(actor,actor_labels,actor_state,actor_core)
            tail=sentence[modal.end():body_end]
            if modal.group("negative") and re.match(r"^\s*(?:only|necessarily|always)\b",tail,re.I):
                continue
            claim=_action_context(tail)
            if claim is None:continue
            verb,obj,scope=claim
            clauses.append({"actor":actor,"actor_core_candidate":actor_core,"actor_labels":actor_labels,"actor_state":actor_state,
                            "action":verb,"object":obj,"negative":modal.group("negative") is not None,
                            "conditions":tuple(actor_scope+scope)})
            if len(clauses)>=32:return clauses
    return clauses


def _same_action(a,b):
    if a==b:return True
    # Compare literal verb and straightforward gerund forms only; do not
    # conflate two different base verbs or use a semantic synonym mapping.
    for gerund,base in ((a,b),(b,a)):
        if gerund.endswith("ing") and len(gerund)>4:
            stem=gerund[:-3]
            if stem==base or stem+"e"==base or (len(stem)>2 and stem[-1]==stem[-2] and stem[:-1]==base):
                return True
    return False


def _matching_permission(left,right):
    for a in left:
        for b in right:
            if (a["actor"] is not None and b["actor"] is not None and a["actor"]==b["actor"] and a["object"]==b["object"] and
                    a["negative"]!=b["negative"] and _same_action(a["action"],b["action"])):
                return a,b
    return None


def _ambiguous_actor_permission(left,right):
    # Only one side's potential core may equal the other's *complete* actor.
    # Core-to-core comparison of two different complete coded identities
    # would silently merge distinct roles, and is explicitly prohibited.
    for a in left:
        for b in right:
            if (a["actor"] is None or b["actor"] is None or a["actor"]==b["actor"] or
                    a["object"]!=b["object"] or a["negative"]==b["negative"] or
                    not _same_action(a["action"],b["action"])):
                continue
            ca,cb=a.get("actor_core_candidate"),b.get("actor_core_candidate")
            if (ca is not None and cb is None and ca==b["actor"]) or (cb is not None and ca is None and cb==a["actor"]):
                return a,b
    return None


def _unknown_role_permission(left,right):
    # An unresolved subject is never equated with another role. Opposite
    # exact action/object wording may nevertheless require manual identity
    # and scope review before an approval is allowed. Distinct explicit
    # roles deliberately do not match or enter this fallback.
    for a in left:
        for b in right:
            if ((a["actor"] is None or b["actor"] is None) and a["object"]==b["object"] and
                    a["negative"]!=b["negative"] and _same_action(a["action"],b["action"])):
                return a,b
    return None


def _polarity(text):
    # Preserve the original exact-wording hint (including Chinese). A
    # compound English sentence belongs to the clause parser, not this
    # single-predicate fallback.
    if len(list(_EN_MODAL.finditer(text)))>1:return None
    words=re.compile(r'\b(?:must not|may not|cannot|can not|can|may|is allowed to|is prohibited from)\b|不允许|禁止|不得|不能|允许|可以',re.I)
    m=words.search(text)
    if not m:return None
    neg=m.group().casefold() in {'must not','may not','cannot','can not','is prohibited from','不允许','禁止','不得','不能'}
    if neg and re.match(r'^\s*(?:only|necessarily|always|required\s+to|need\s+to)\b',text[m.end():],re.I):return None
    key=re.sub(r'[^\w\u4e00-\u9fff]','',text[:m.start()]+text[m.end():]).casefold()
    return (key,neg) if len(key)>=4 else None


def _numeric_constraint(text):
    m=_BOUND.search(text)
    if not m:return None
    token=m.group(1);start,end=m.span(1)
    key=re.sub(r'[^\w\u4e00-\u9fff]','',text[:start]+text[end:]).casefold()
    return (key,int(token)) if len(key)>=4 else None

def conflict_hints(conn,project_id,revision,source):
    if 'document_ref' not in source:return []
    target=_permission_clauses(source['text']);literal=_polarity(source['text']);numeric=_numeric_constraint(source['text'])
    if not target and not literal and not numeric:return []
    refs=[]
    for row in conn.execute('''SELECT d.document_id,d.version,d.filename,d.content_sha256,s.segment_id,s.text,s.text_sha256,s.locator,s.format FROM v2_knowledge_segments s JOIN v2_knowledge_documents d USING(project_id,document_id,version)
            WHERE d.project_id=? AND d.revision=? AND NOT EXISTS (SELECT 1 FROM v2_knowledge_documents n WHERE n.project_id=d.project_id AND n.document_id=d.document_id AND n.version>d.version) ORDER BY d.document_id,s.segment_id''',(project_id,revision)):
        p=_polarity(row['text']);n=_numeric_constraint(row['text'])
        peer=_permission_clauses(row['text']) if target else []
        pair=_matching_permission(target,peer) if target else None
        identity=_ambiguous_actor_permission(target,peer) if target and not pair else None
        unknown=_unknown_role_permission(target,peer) if target and not pair and not identity else None
        permission=bool(pair or identity or unknown or (literal and p and p[0]==literal[0] and p[1]!=literal[1]))
        quantity=bool(numeric and n and n[0]==numeric[0] and n[1]!=numeric[1])
        if permission or quantity:
            ref=source_ref(row,row)
            # The cited peer must be a genuine current, sealed excerpt.
            verified=resolved_source(conn,project_id,revision,ref)
            hint={'reference':ref,'label':verified['document']+' · '+verified['paragraph'],
                  'candidate_kind':'ROLE_IDENTITY_REVIEW' if unknown or identity else 'PERMISSION_POLARITY' if permission else 'NUMERIC_CONSTRAINT',
                  'scope_status':'UNKNOWN_SCOPE',
                  'scope_note':'仅匹配相反措辞或不同数值；角色适用范围、条件、例外及优先级均须人工核对，不能自动裁决。'}
            if pair or identity or unknown:
                left,right=pair or identity or unknown
                hint.update(source_conditions=list(left['conditions']),
                            candidate_conditions=list(right['conditions']),
                            source_actor_status=left['actor_state'],
                            candidate_actor_status=right['actor_state'],
                            source_actor_context=list(left['actor_labels']),
                            candidate_actor_context=list(right['actor_labels']),
                            source_actor_identity=list(left['actor']) if left['actor'] else None,
                            candidate_actor_identity=list(right['actor']) if right['actor'] else None,
                            source_actor_core_candidate=list(left['actor_core_candidate']) if left['actor_core_candidate'] else None,
                            candidate_actor_core_candidate=list(right['actor_core_candidate']) if right['actor_core_candidate'] else None)
                if unknown or identity or left['actor_labels'] or right['actor_labels']:
                    hint['scope_note']+=' 文档编号/标题或未明确角色均需人工确认角色身份；不自动判定同一角色。'
            refs.append(hint)
            if len(refs)>=20:break
    return refs


def create_document_drafts(project_id,payload):
    _validate(isinstance(payload,dict) and set(payload)=={'revision','items'},'草稿选择字段无效。')
    revision=payload['revision'];_project(project_id,revision);items=payload['items']
    _validate(isinstance(items,list) and 1<=len(items)<=20,'每次最多确认 20 个段落草稿。')
    from . import v2_knowledge as know,v2_cases as cases
    with cases._db():pass
    with know._db() as conn,conn:
        conn.execute('BEGIN IMMEDIATE')
        _validate(exists(conn),'未导入文档。')
        count=conn.execute('SELECT count(DISTINCT requirement_id) FROM v2_knowledge_requirements WHERE project_id=?',(project_id,)).fetchone()[0]
        cc=conn.execute('SELECT count(DISTINCT case_id) FROM v2_cases WHERE project_id=?',(project_id,)).fetchone()[0]
        if count+len(items)>know._MAX_REQUIREMENTS:fail('REQUIREMENT_LIMIT','需求登记数量达到上限。',409)
        res=[];used=set()
        for item in items:
            _validate(isinstance(item,dict) and set(item)<={'reference','title','expected','scope','roles','conditions','limitations','exceptions','selected_suggestions'} and 'reference' in item,'草稿字段无效。')
            ref=normalize_reference(item['reference']);key=canon(ref)
            _validate(key not in used,'重复选择同一段落。');used.add(key)
            source=resolved_source(conn,project_id,revision,ref)
            title=item.get('title') or source['text'].strip().splitlines()[0][:160]
            hints=conflict_hints(conn,project_id,revision,source)
            definition=know._definition({'revision':revision,'title':title,'source':source,'expected':item.get('expected'),'scope':item.get('scope'),
                'document_review':{k:item.get(k,[]) for k in ('roles','conditions','limitations','exceptions')},
                'conflicts':['可能与 '+h['label']+' 的明确许可或数值约束冲突；适用条件、例外及范围未知，须人工解决。' for h in hints],
                'unknowns':([] if item.get('expected') and item.get('scope') else ['待人工确认独立预期及适用范围。'])})
            rule=know._insert(conn,project_id,new_id('req'),1,definition)
            choices=suggestions(source['text']);idxs=item.get('selected_suggestions',[])
            _validate(isinstance(idxs,list) and len(idxs)<=len(choices) and all(type(i) is int and 0<=i<len(choices) for i in idxs) and len(set(idxs))==len(idxs),'边界草稿只能选择本段落的有效建议。')
            drafts=[]
            if cc+len(idxs)>cases._MAX_CASES:fail('CASE_LIMIT','用例登记数量达到上限。',409)
            for i in idxs:
                s=choices[i]
                d=cases.validate_draft({'project_id':project_id,'title':(title+' · '+s['kind'])[:160],'requirement_refs':[rule['reference']],
                    'preconditions':['探索草稿输入：'+s['input'],s['note']],'steps':[],'assertions':[],
                    'oracle_source':{'kind':'document_boundary_draft','reference':rule['reference'],'description':'仅原文引用与建议输入；预期待人工确认'},'cleanup':'仅授权隔离环境；未批准不运行。'})
                drafts.append(cases._insert(conn,d,new_id('case'),1));cc+=1
            res.append({'requirement':rule,'case_drafts':drafts,'conflict_hints':hints})
        return {'project_id':project_id,'revision':revision,'drafts':res,'model_calls':0}
