"""Read only, revision-bound requirements for the V6.2 flow.

Import persists through the existing bounded knowledge_documents API; this
adapter does not parse twice, invoke a model, or change any project state.
"""
from __future__ import annotations
from . import knowledge_documents as kd
from .knowledge_document_parser import MAX_SEGMENTS, MAX_TEXT_CHARS
from .v2_common import error


def verified_requirements(project_id: str, revision: str, document_id: str | None = None,
                          version: int | None = None) -> dict:
    """Verify original bytes and every selected segment at one read snapshot.

    Select a precise current document version, or the bounded current inventory.
    Older revisions/versions remain available in the existing history viewer,
    but cannot become new inputs for automatic generation.
    """
    kd._project(project_id, revision)
    if (document_id is None) != (version is None):
        error(422, 'INVALID_DOCUMENT', '指定文档时须同时指定文档版本。')
    if document_id is not None and (not kd._id(document_id) or not kd._version(version)):
        error(422, 'INVALID_DOCUMENT', '文档引用格式无效。')
    out={'project_id':project_id,'revision':revision,'documents':[], 'segments':[], 'model_calls':0}
    with kd.db() as conn:
        conn.execute('BEGIN')
        if not kd.exists(conn):
            if document_id is not None:error(404, 'DOCUMENT_NOT_FOUND', '文档不存在。')
            return out
        if document_id is not None:
            row=kd._row(conn, project_id, document_id, version)
            if row is None:error(404, 'DOCUMENT_NOT_FOUND', '文档不存在或不属于该项目。')
            latest=kd._row(conn, project_id, document_id)
            if row['revision']!=revision or latest['version']!=version:
                error(409,'DOCUMENT_VERSION_STALE','文档不属于当前固定项目版本，或已有新版。')
            rows=[row]
        else:
            rows=conn.execute('''SELECT d.* FROM v2_knowledge_documents d
                WHERE d.project_id=? AND d.revision=? AND NOT EXISTS (
                    SELECT 1 FROM v2_knowledge_documents n WHERE n.project_id=d.project_id
                    AND n.document_id=d.document_id AND n.version>d.version)
                ORDER BY d.document_id''',(project_id,revision)).fetchall()
        total_chars=0
        for row in rows:
            doc=kd._public_doc(conn,row,True)
            if not doc.get('is_latest') or doc['revision']!=revision:
                error(409,'DOCUMENT_VERSION_STALE','文档版本在分析前已改变，请刷新。')
            segments=doc.pop('segments')
            # _public_doc checks hash, text, locator manifest and original bytes;
            # also ensure stored completeness, rather than silently dropping a
            # deleted segment from the inventory used for a coverage denominator.
            if len(segments)!=doc['segment_count']:
                error(409,'DOCUMENT_REFERENCE_INVALID','文档段落清单不完整，不能分析。')
            for segment in segments:
                source=kd.resolved_source(conn,project_id,revision,segment['reference'])
                if source!=segment['source']:
                    error(409,'DOCUMENT_REFERENCE_INVALID','文档段落原文或引用不一致。')
                total_chars+=len(source['text'])
                if total_chars>MAX_TEXT_CHARS or len(out['segments'])>=MAX_SEGMENTS:
                    error(413,'DOCUMENT_LIMIT','所选文档总段落或文字超限，请逐份分析。')
                out['segments'].append(segment)
            out['documents'].append(doc)
    return out