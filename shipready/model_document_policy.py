"""Project-local enterprise document guard for model dispatch.

Generic project consent is not document-sharing consent. Until a dedicated,
reviewed field-level document authorization exists, all model adapters are
held for a project containing private imported documents or a document-linked
rule. Existing projects without documents keep their original dispatch.
"""
from __future__ import annotations
from contextlib import closing
import sqlite3
from .v2_common import data_dir

NOTICE = ("本项目含企业知识文档或文档引用。泛项目分析授权不等于文档处理授权；"
          "目前仅提供本地确定性事实与问题导航，不生成模型派发内容。")
POLICY_REVISION = "PRIVATE_DOCUMENTS_LOCAL_ONLY_V1"


def _guard(conn, project_id):
    tables={row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                         "AND name IN ('v2_knowledge_documents','v2_knowledge_requirements')")}
    # A metadata row is sufficient to deny dispatch, even if its original
    # bytes are corrupt/retired; never read raw documents or text segments.
    if "v2_knowledge_documents" in tables and conn.execute(
            "SELECT 1 FROM v2_knowledge_documents WHERE project_id=? LIMIT 1",(project_id,)).fetchone():
        return True
    if "v2_knowledge_requirements" in tables and conn.execute(
            """SELECT 1 FROM v2_knowledge_requirements WHERE project_id=?
            AND (json_valid(definition)=0 OR
                 CASE WHEN json_valid(definition)=1 THEN json_type(definition,'$.source.document_ref') IS NOT NULL
                      ELSE 1 END) LIMIT 1""",(project_id,)).fetchone():
        return True
    return False


def blocked(project_id, conn=None):
    """Conservatively block on malformed/unknown metadata, only scoped reads."""
    try:
        if conn is not None:
            return _guard(conn,project_id)
        path=data_dir()/"upgrade.sqlite3"
        if not path.is_file():
            return False
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=10)) as db:
            return _guard(db,project_id)
    except (sqlite3.Error,OSError,ValueError):
        return True
