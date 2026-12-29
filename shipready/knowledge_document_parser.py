"""Bounded, offline text extraction. No macros, URL loading, model or OCR."""
from __future__ import annotations
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

MAX_FILE_BYTES = 1024 * 1024
MAX_BATCH_BYTES = 1200 * 1024
MAX_FILES = 8
MAX_TEXT_CHARS = 100_000
MAX_SEGMENTS = 300
MAX_SEGMENT_CHARS = 16_000
MAX_PAGES = 50
MAX_XML_BYTES = 4 * 1024 * 1024
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

class DocumentError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message); self.code = code

def reject(code, message):
    raise DocumentError(code, message)

def check_text(value: str) -> str:
    if '\x00' in value or any(ord(c)<32 and c not in '\r\n\t' for c in value):
        reject('INVALID_DOCUMENT_TEXT', '文字包含不支持的控制字符。')
    if len(value)>MAX_TEXT_CHARS:
        reject('DOCUMENT_LIMIT', '提取文字超过上限，请分拆文档。')
    return value

def _segment(text, locator, format_):
    if len(text)>MAX_SEGMENT_CHARS:
        reject('DOCUMENT_LIMIT', '单个段落过长，请分拆文档。')
    return {'text': text, 'locator': locator, 'format': format_}

def split_lines(text, format_, *, page=None):
    rows = text.splitlines(keepends=True)
    out=[]; start=None; fence=None
    def save(end):
        nonlocal start
        if start is None:return
        loc={'kind':'lines','start_line':start+1,'end_line':end}
        if page is not None:loc.update(kind='pdf_page_lines',page=page)
        out.append(_segment(''.join(rows[start:end]),loc,format_));start=None
    for i,line in enumerate(rows):
        marker=re.match(r'^[ \t]{0,3}(`{3,}|~{3,})',line) if format_=='markdown' else None
        if not line.strip() and fence is None:save(i);continue
        if start is None:start=i
        if marker:
            token=marker.group(1)
            if fence is None:fence=token
            elif token[0]==fence[0] and len(token)>=len(fence):fence=None
    save(len(rows));return out

def _xml(blob):
    try:
        text=blob.decode('utf-8-sig')
        if re.search(r'<!\s*(?:DOCTYPE|ENTITY)',text,re.I):
            reject('DOCUMENT_UNSAFE', '不接受 DTD 或实体声明。')
        root=ET.fromstring(text)
    except (UnicodeError,ET.ParseError):reject('DOCUMENT_INVALID','DOCX XML 损坏或不支持的编码。')
    if sum(1 for _ in root.iter())>100_000:reject('DOCUMENT_LIMIT','DOCX XML 节点过多。')
    return root

def _docx(raw):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos=z.infolist(); names=set(); total=0
            if len(infos)>256:reject('DOCUMENT_LIMIT','DOCX 部件数量过多。')
            for item in infos:
                name=item.filename; p=PurePosixPath(name)
                if not name or '\\' in name or p.is_absolute() or '..' in p.parts or ':' in name or name.casefold() in names or item.flag_bits&1 or ((item.external_attr>>16)&0o170000)==0o120000:
                    reject('DOCUMENT_UNSAFE','DOCX 含不安全部件或重复路径。')
                names.add(name.casefold());total+=item.file_size
                if total>MAX_XML_BYTES or item.file_size>MAX_XML_BYTES or item.file_size>max(65536,item.compress_size*200):
                    reject('DOCUMENT_LIMIT','DOCX 解压规模或压缩比超过上限。')
                if 'vbaproject' in name.casefold() or name.casefold().startswith(('word/embeddings/','word/activex/')):
                    reject('DOCUMENT_UNSAFE','不接受宏、嵌入对象或 ActiveX。')
            if '[content_types].xml' not in names or 'word/document.xml' not in names:
                reject('DOCUMENT_INVALID','缺少 DOCX 正文部件。')
            types=z.read('[Content_Types].xml')
            _xml(types)
            if b'macroenabled' in types.lower() or b'vbaproject' in types.lower():reject('DOCUMENT_UNSAFE','不接受含宏文档。')
            for item in infos:
                if item.filename.casefold().endswith('.rels'):
                    for rel in _xml(z.read(item)).iter():
                        if rel.get('TargetMode','').casefold()=='external' or re.match(r'(?i)^(?:[a-z][a-z0-9+.-]*:|//)',rel.get('Target','')):
                            reject('DOCUMENT_UNSAFE','含外部关系，未读取或访问链接。请另存为移除外部关系的文档。')
            root=_xml(z.read('word/document.xml'))
    except DocumentError:raise
    except (zipfile.BadZipFile,KeyError,RuntimeError,NotImplementedError,OSError,ValueError):
        reject('DOCUMENT_INVALID','不能读取 DOCX 压缩包。')
    if any(node.tag in {W+'altChunk',W+'object',W+'instrText',W+'fldSimple'} for node in root.iter()):
        reject('DOCUMENT_UNSAFE','包含动态字段或嵌入内容，不执行；请导出纯文本版本。')
    body=root.find(W+'body')
    if body is None:reject('DOCUMENT_INVALID','无法定位 DOCX 正文。')
    segments=[]; paragraph=0; table=0
    def save(p, extra=None):
        nonlocal paragraph
        paragraph+=1
        text=''.join(node.text or '' if node.tag==W+'t' else '\t' if node.tag==W+'tab' else '\n' if node.tag in {W+'br',W+'cr'} else '' for node in p.iter())
        if text.strip():segments.append(_segment(check_text(text),{'kind':'docx_paragraph','paragraph':paragraph,**(extra or {})},'text'))
    for child in body:
        if child.tag==W+'p':save(child)
        elif child.tag==W+'tbl':
            table+=1
            for ri,row in enumerate(child.findall(W+'tr'),1):
                for ci,cell in enumerate(row.findall(W+'tc'),1):
                    if cell.find(W+'tbl') is not None:reject('DOCUMENT_UNSUPPORTED','嵌套表格请先导出纯文本。')
                    for p in cell.findall(W+'p'):save(p,{'table':table,'row':ri,'cell':ci})
        elif child.tag!=W+'sectPr':reject('DOCUMENT_UNSUPPORTED','正文含不支持的复杂结构，请导出纯文本。')
    limitations=['按正文段落与表格单元格提取；不解释版面、页眉、页脚、图片或批注。']
    return segments, [], limitations

def _pdf(raw):
    try:
        proc=subprocess.run([sys.executable,'-I','-B',str(Path(__file__).with_name('knowledge_pdf_worker.py'))],
                            input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=12,check=False)
    except (OSError,subprocess.TimeoutExpired):reject('PDF_PARSE_BLOCKED','PDF 解析受阻或超时。')
    if proc.returncode or len(proc.stdout)>800_000:reject('PDF_PARSE_BLOCKED','PDF 隔离解析失败或超过资源上限。')
    try:res=json.loads(proc.stdout)
    except (ValueError,UnicodeError):reject('PDF_PARSE_BLOCKED','PDF 解析结果无效。')
    if res.get('error'):
        code=res['error']
        if code=='PDF_DEPENDENCY_MISSING':reject(code,'缺少本地 PDF 文本解析依赖 pypdf。')
        if code=='PDF_RESOURCE_LIMIT_UNAVAILABLE':reject(code,'当前系统无法建立 PDF 解析进程的内存资源上限。')
        reject('DOCUMENT_INVALID','PDF 无法安全读取、加密或超出页数/文字上限。')
    pages=res.get('pages')
    if not isinstance(pages,list) or not 1<=len(pages)<=MAX_PAGES or not all(isinstance(p,str) for p in pages):
        reject('PDF_PARSE_BLOCKED','PDF 页码返回无效。')
    check_text(''.join(pages));segments=[];ocr=[]
    for i,p in enumerate(pages,1):
        if not p.strip():ocr.append(i)
        else:segments.extend(split_lines(p,'text',page=i))
    return segments,ocr,['按 PDF 文本层抽取页及行；行号对应提取文本，不表示视觉版面；图片及复杂表格需人工核对。']

def parse_document(filename: str, raw: bytes) -> dict:
    if not isinstance(raw,bytes) or not raw or len(raw)>MAX_FILE_BYTES:reject('DOCUMENT_LIMIT','文档为空或超过 1 MiB。')
    ext=Path(filename).suffix.casefold()
    if ext in ('.txt','.md','.markdown'):
        try:text=check_text(raw.decode('utf-8-sig'))
        except UnicodeError:reject('DOCUMENT_INVALID','文本必须为 UTF-8。')
        segments=split_lines(text,'markdown' if ext!='.txt' else 'text');ocr=[];limits=[]
    elif ext=='.docx':segments,ocr,limits=_docx(raw)
    elif ext=='.pdf':segments,ocr,limits=_pdf(raw)
    else:reject('DOCUMENT_UNSUPPORTED','仅支持 TXT、Markdown、DOCX 和文本型 PDF。')
    if len(segments)>MAX_SEGMENTS or sum(len(p['text']) for p in segments)>MAX_TEXT_CHARS:
        reject('DOCUMENT_LIMIT','文档段落或文字数量超过上限。')
    if not segments and not ocr:reject('DOCUMENT_EMPTY','没有可抽取的文字。')
    if ocr:limits.append('以下页面无可提取文字，需要 OCR 或人工提供文本：'+', '.join(map(str,ocr)))
    status='OCR_REQUIRED' if not segments else 'PARTIAL_OCR_REQUIRED' if ocr else 'TEXT_EXTRACTED'
    return {'format':ext.lstrip('.'),'status':status,'segments':segments,'ocr_required_pages':ocr,'limitations':limits}
