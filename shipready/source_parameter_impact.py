"""Bounded structural parameter/field/state relations over verified snapshot syntax.

No imported code, SQL, environment configuration, values or inferred runtime
call frames are evaluated. A relation describes a usage candidate only.
"""
from __future__ import annotations

import ast
from collections import defaultdict
import re
from .source_index import digest, stable_id, _module_candidates

_MAX_EDGES=1200
_MAX_FACTS=300
_IDENT=r"[A-Za-z_$][A-Za-z0-9_$-]{0,79}"
_BLOCKED=re.compile(r"password|secret|token|cookie|authorization|api_?key|private_?key",re.I)

def safe_name(value):
    return (value if isinstance(value,str) and len(value)<=160 and
            all(re.fullmatch(_IDENT,p) and not _BLOCKED.search(p) for p in value.split(".")) else None)

def _dotted(node):
    if isinstance(node,ast.Name):return safe_name(node.id)
    if isinstance(node,ast.Attribute):
        base=_dotted(node.value)
        return safe_name(base+"."+node.attr) if base else None
    return None

def _field(node):
    if isinstance(node,ast.Attribute):return _dotted(node.value),safe_name(node.attr)
    if isinstance(node,ast.Subscript) and isinstance(node.slice,ast.Constant):
        return _dotted(node.value),safe_name(node.slice.value)
    return None,None

def _names(node):
    values=set()
    if node is None:return []
    stack=[node];count=0
    while stack and count<120 and len(values)<12:
        q=stack.pop();count+=1
        if isinstance(q,(ast.Name,ast.Attribute)):
            if v:=_dotted(q):values.add(v)
        elif isinstance(q,ast.Call):
            stack.extend(q.args);stack.extend(k.value for k in q.keywords)
        elif not isinstance(q,(ast.Lambda,ast.FunctionDef,ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(q))
    return sorted(values)

def _walk(nodes):
    stack=list(reversed(nodes));count=0
    while stack and count<6000:
        q=stack.pop();count+=1
        if isinstance(q,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef,ast.Lambda)):continue
        yield q
        stack.extend(reversed(list(ast.iter_child_nodes(q))))

def _sql_fields(sql):
    """Only unqualified, literal, simple single-table column syntax; omit values."""
    if not isinstance(sql,str) or len(sql)>4000 or ";" in sql.rstrip().rstrip(";"):return []
    word=r"([A-Za-z_][A-Za-z0-9_]{0,79})"
    def columns(chunk):
        names=[safe_name(v.strip()) for v in chunk.split(",")]
        return names if names and len(names)<=30 and all(names) else []
    m=re.fullmatch(r"\s*SELECT\s+(.+?)\s+FROM\s+"+word+r"(?:\s+WHERE\s+.+)?\s*;?\s*",sql,re.I|re.S)
    if m and safe_name(m[2]):return [(m[2],v,"read") for v in columns(m[1])]
    m=re.fullmatch(r"\s*INSERT\s+INTO\s+"+word+r"\s*\(([^)]+)\)\s*VALUES\s*\([^;]+\)\s*;?\s*",sql,re.I|re.S)
    if m and safe_name(m[1]):return [(m[1],v,"write") for v in columns(m[2])]
    m=re.fullmatch(r"\s*UPDATE\s+"+word+r"\s+SET\s+(.+?)(?:\s+WHERE\s+.+)?\s*;?\s*",sql,re.I|re.S)
    if m and safe_name(m[1]):
        fields=[safe_name(part.split("=",1)[0].strip()) for part in m[2].split(",") if "=" in part]
        return [(m[1],v,"write") for v in fields] if len(fields)==len(m[2].split(",")) and all(fields) else []
    return []

def _python_facts(index,path,refs):
    text=index.texts[path]
    try:tree=ast.parse(text)
    except (SyntaxError,ValueError,RecursionError):return {}
    result={}
    parents={child:node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    functions=defaultdict(list)
    for q in ast.walk(tree):
        if isinstance(q,(ast.FunctionDef,ast.AsyncFunctionDef)):functions[q.name,q.end_lineno].append(q)
    # Explicit global writes and module-level rebinding invalidate a simple
    # declaration identity. Mere local shadowing does not.
    module_stores=defaultdict(int)
    for q in _walk(tree.body):
        if isinstance(q,ast.Name) and isinstance(q.ctx,(ast.Store,ast.Del)):module_stores[q.id]+=1
    rebound=set()
    for group in functions.values():
        for fn_ in group:
            nodes=list(_walk(fn_.body))
            declared={v for q in nodes if isinstance(q,ast.Global) for v in q.names}
            rebound.update(q.id for q in nodes if isinstance(q,ast.Name) and isinstance(q.ctx,(ast.Store,ast.Del)) and q.id in declared)
    for ref in refs:
        if ref.parse_quality!="static":continue
        if ref.symbol=="<module>":
            fn=tree;body=tree.body;parameters=[];locals_=set();global_names=set()
        else:
            found=[q for q in functions.get((ref.local_name,ref.end_line),[]) if ref.start_line<=q.lineno<=ref.end_line]
            if len(found)!=1:continue
            fn=found[0];body=fn.body
            args=fn.args
            all_pos=[*args.posonlyargs,*args.args];defaults=[None]*(len(all_pos)-len(args.defaults))+list(args.defaults)
            pairs=[*zip(all_pos,defaults),*zip(args.kwonlyargs,args.kw_defaults)]
            parameters=[{"name":a.arg,"line":a.lineno,"keyword_only":a in args.kwonlyargs,
                         "positional_only":a in args.posonlyargs,
                         "signature_hash":digest(ast.dump(a,include_attributes=False)+"|"+(ast.dump(default,include_attributes=False) if default is not None else ""))}
                        for a,default in pairs if safe_name(a.arg)]
            global_names={v for q in _walk(body) if isinstance(q,ast.Global) for v in q.names}
            locals_={a.arg for a in [*args.posonlyargs,*args.args,*args.kwonlyargs] if a.arg not in global_names}
            locals_.update(a.arg for a in (args.vararg,args.kwarg) if a)
            for q in _walk(body):
                if isinstance(q,ast.Name) and isinstance(q.ctx,(ast.Store,ast.Del)) and q.id not in global_names:locals_.add(q.id)
                if isinstance(q,(ast.Import,ast.ImportFrom)):
                    locals_.update(a.asname or a.name.split(".")[0] for a in q.names)
                if isinstance(q,ast.ExceptHandler) and q.name:locals_.add(q.name)
            locals_.update(q.name for q in body if isinstance(q,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)))
        row={"parameters":parameters,"local_names":sorted(locals_),"name_reads":[],"field_uses":[],
             "call_arguments":[],"module_bindings":[],"impact_imports":[],"sql_fields":[],
             "parameters_unknown":ref.symbol!="<module>" and bool(fn.args.vararg or fn.args.kwarg or len(parameters)!=len(pairs))}
        if ref.symbol=="<module>":
            bindings=defaultdict(list)
            for q in body:
                name=q.targets[0].id if isinstance(q,ast.Assign) and len(q.targets)==1 and isinstance(q.targets[0],ast.Name) else (
                     q.target.id if isinstance(q,ast.AnnAssign) and isinstance(q.target,ast.Name) else None)
                if name and safe_name(name):
                    value=q.value
                    kind="state" if isinstance(value,(ast.Dict,ast.List,ast.Set)) else (
                        "configuration" if isinstance(value,(ast.Constant,ast.Tuple)) else (
                        "connection_candidate" if isinstance(value,ast.Call) and (_dotted(value.func) or "").endswith(".connect") else None))
                    fields=None
                    if isinstance(value,ast.Dict) and len(value.keys)<=200 and all(isinstance(k,ast.Constant) and safe_name(k.value) for k in value.keys):
                        fields=[{"name":k.value,"signature_hash":digest(ast.dump(v,include_attributes=False))} for k,v in zip(value.keys,value.values)]
                        if len({f["name"] for f in fields})!=len(fields):fields=None
                    bindings[name].append({"name":name,"kind":kind,"line":q.lineno,"end_line":q.end_lineno,"exported":True,"fields":fields,"signature_hash":digest(ast.dump(value,include_attributes=False)) if value is not None else None})
                if isinstance(q,ast.ImportFrom):
                    spec="."*q.level+(q.module or "")
                    for a in q.names:
                        if a.name!="*" and safe_name(a.asname or a.name):
                            row["impact_imports"].append({"spec":spec,"local":a.asname or a.name,"imported":a.name})
                elif isinstance(q,ast.Import):
                    for a in q.names:
                        if a.asname or "." not in a.name:
                            row["impact_imports"].append({"spec":a.name,"local":a.asname or a.name,"imported":"*"})
            row["module_bindings"]=[v[0] for name,v in bindings.items() if len(v)==1 and v[0]["kind"] and module_stores[name]==1 and name not in rebound]
        for q in _walk(body):
            line=getattr(q,"lineno",None)
            if type(line) is not int:continue
            if isinstance(q,ast.Name) and isinstance(q.ctx,ast.Load) and safe_name(q.id):
                row["name_reads"].append({"name":q.id,"line":line})
            if isinstance(q,(ast.Attribute,ast.Subscript)):
                base,field=_field(q)
                if base and field:
                    write=isinstance(q.ctx,(ast.Store,ast.Del));parent=parents.get(q)
                    direct=(isinstance(parent,ast.Assign) and parent.targets==[q]) or (isinstance(parent,(ast.AnnAssign,ast.AugAssign)) and parent.target is q)
                    row["field_uses"].append({"base":base,"field":field,"line":line,
                       "mode":"write" if write else "read","write_hash":digest(ast.dump(parent,include_attributes=False)) if write and direct else None})
            if isinstance(q,ast.Call):
                name=_dotted(q.func)
                if name:
                    args=[_names(a) for a in q.args[:30]]
                    kwargs=[{"name":k.arg,"inputs":_names(k.value)} for k in q.keywords[:30] if safe_name(k.arg)]
                    row["call_arguments"].append({"name":name,"line":line,"args":args,"kwargs":kwargs,
                        "dynamic":any(isinstance(a,ast.Starred) for a in q.args) or any(k.arg is None for k in q.keywords)})
                if name and name.endswith((".execute",".executemany")) and q.args and isinstance(q.args[0],ast.Constant):
                    base=name.rpartition(".")[0]
                    for table,field,mode in _sql_fields(q.args[0].value):
                        row["sql_fields"].append({"base":base,"table":table,"field":field,"mode":mode,"line":line,
                                                   "write_hash":digest(ast.dump(q,include_attributes=False)) if mode=="write" else None})
        for k,v in list(row.items()):
            if isinstance(v,list) and len(v)>_MAX_FACTS:
                row[k]=v[:_MAX_FACTS];row["impact_truncated"]=True
        result[ref.ref_id]=row
    return result

def facts_for_index(index):
    facts={}
    groups=defaultdict(list)
    for ref in index.symbols.values():
        if ref.parse_quality=="static" and ref.path in index.source_file_hashes and digest(index.snippet(ref))==ref.snippet_hash:
            groups[ref.path].append(ref)
    for path,refs in groups.items():
        if path.endswith(".py"):facts.update(_python_facts(index,path,refs))
        else:
            for ref in refs:
                if ref.language in {"javascript","typescript"}:facts[ref.ref_id]=ref.syntax_hints
    return facts

def usage(index,ref_id,line=None):
    ref=index.symbols[ref_id];line=line if type(line) is int and ref.start_line<=line<=ref.end_line else ref.start_line
    return {"ref_id":ref_id,"path":ref.path,"symbol":ref.symbol,"line":line,
            "source_file_sha256":index.source_file_hashes.get(ref.path),"snippet_hash":ref.snippet_hash}

def _annotate_calls(index,edge,facts):
    caller=facts.get(edge["from_ref_id"],{});callee=facts.get(edge["to_ref_id"],{})
    sites=[c for c in caller.get("call_arguments",[]) if c.get("line")==edge["line"] and
           (not edge.get("call_name") or c["name"]==edge["call_name"])]
    if len(sites)!=1 or sites[0].get("dynamic") or callee.get("parameters_unknown"):return edge
    site=sites[0];params=list(callee.get("parameters",[]))
    if params and params[0]["name"] in {"self","cls"} and edge["relation"]=="constructed_receiver_call":params=params[1:]
    positional=[p for p in params if not p.get("keyword_only")]
    if len(site["args"])>len(positional):return edge
    bindings=[]
    for i,inputs in enumerate(site["args"]):
        bindings.append({"parameter":positional[i]["name"],"inputs":[v for x in inputs if (v:=safe_name(x))],
                         "position":i,"parameter_line":positional[i]["line"]})
    for kw in site.get("kwargs",[]):
        found=[p for p in params if p["name"]==kw["name"] and not p.get("positional_only")]
        if len(found)!=1 or any(b["parameter"]==kw["name"] for b in bindings):return edge
        bindings.append({"parameter":kw["name"],"inputs":[v for x in kw["inputs"] if (v:=safe_name(x))],
                         "parameter_line":found[0]["line"]})
    return {**edge,"parameter_bindings":bindings} if bindings else edge

def _annotate_http(index,edge,facts,syntax):
    source=facts.get(edge["from_ref_id"],{});target=facts.get(edge["to_ref_id"],{})
    sites=[c for c in source.get("request_fields",[]) if c.get("line")==edge["line"] and c.get("method")==edge.get("method")]
    names={p["name"] for p in target.get("parameters",[])}
    matches=[]
    for field in (sites[0].get("fields",[]) if len(sites)==1 else []):
        uses=[u for u in target.get("field_uses",[]) if u.get("field")==field.get("field") and u.get("base") in names and u.get("mode")=="read"]
        if field.get("location")=="query":
            parameters=[p for p in target.get("parameters",[]) if p["name"]==field.get("field")]
            uses=[{"base":p["name"],"line":p["line"]} for p in parameters]
        if len(uses)==1:
            matches.append({"field":field["field"],"inputs":[v for x in field.get("inputs",[]) if (v:=safe_name(x))],
                            "location":field.get("location","body"),"handler_parameter":uses[0]["base"],"handler_usage_line":uses[0]["line"]})
    result={**edge,"request_field_bindings":matches} if matches else dict(edge)
    response_sites=[c for c in source.get("response_fields",[]) if c.get("line")==edge["line"] and c.get("method")==edge.get("method")]
    if len(response_sites)==1:
        returned=set(syntax.get(edge["to_ref_id"],{}).get("fields",[]))
        uses=[{"field":f["field"],"line":f["line"],"destination":safe_name(f.get("destination"))}
              for f in response_sites[0].get("fields",[]) if f.get("field") in returned and safe_name(f["field"])]
        if uses:result["response_field_bindings"]=uses
    return result

def parameter_relations(index,call_edges,http_edges,syntax):
    facts=facts_for_index(index)
    call_edges=tuple(_annotate_calls(index,e,facts) for e in call_edges)
    http_edges=tuple(_annotate_http(index,e,facts,syntax) for e in http_edges)
    modules=defaultdict(list)
    for rid,row in facts.items():
        if index.symbols[rid].symbol=="<module>":modules[index.symbols[rid].path].append(rid)
    definitions={}
    for path,rids in modules.items():
        if len(rids)!=1:continue
        rid=rids[0]
        for b in facts[rid].get("module_bindings",[]):
            if safe_name(b.get("name")) and b.get("kind") in {"state","configuration","connection_candidate"}:
                definitions[path,b["name"]]=(rid,b)
    edges=[];unknowns=[];seen=set();accesses=defaultdict(list)
    def add(caller,callee,line,relation,object_,**extra):
        if caller==callee or len(edges)>=_MAX_EDGES:return
        usage_row=usage(index,caller,line)
        if usage_row["line"]!=line:return
        ident=(caller,callee,line,relation,object_["kind"],object_["name"],extra.get("field"))
        if ident in seen:return
        seen.add(ident)
        edges.append({"edge_id":stable_id("edge",index.project_id,index.revision,*ident),
                      "from_ref_id":caller,"to_ref_id":callee,"from_symbol":index.symbols[caller].symbol,
                      "to_symbol":index.symbols[callee].symbol,"path":usage_row["path"],"line":line,
                      "relation":relation,"basis":"static","candidate_only":True,"ambiguous":False,
                      "object":object_,**extra})
    for rid,row in facts.items():
        ref=index.symbols[rid];path=ref.path
        if ref.symbol=="<module>" or len(modules[path])!=1 or row.get("scope_unknown") or row.get("impact_truncated"):continue
        mr=modules[path][0];locals_=set(row.get("local_names",[]))
        imports=defaultdict(list)
        for entry in facts[mr].get("impact_imports",[]):
            imports[entry["local"]].append(entry)
        def resolve(name):
            if not safe_name(name):return None
            first,*rest=name.split(".")
            if first in locals_:return None
            local=definitions.get((path,first))
            if local and first not in imports:return local,rest
            hits=imports.get(first,[])
            if len(hits)!=1:return None
            entry=hits[0]
            targets=_module_candidates(path,entry["spec"],ref.language=="python",set(index.texts))
            if len(targets)!=1:return None
            imported=entry["imported"]
            if imported=="*":
                if not rest:return None
                imported,*rest=rest
            target=definitions.get((targets[0],imported))
            if not target or not target[1].get("exported"):return None
            return target,rest
        for n in row.get("name_reads",[]):
            found=resolve(n.get("name"))
            if found:
                (module,b),rest=found
                if not rest and b["kind"]=="configuration":
                    add(rid,module,n["line"],"configuration_read_candidate",
                        {**usage(index,module,b["line"]),"kind":"configuration","name":b["name"]},
                        declaration_end_line=b["end_line"])
        for f in row.get("field_uses",[]):
            found=resolve(f.get("base"))
            if not found or not safe_name(f.get("field")):continue
            (module,b),rest=found
            if rest or b["kind"]!="state":continue
            object_={**usage(index,module,b["line"]),"kind":"state_field","name":b["name"]+"."+f["field"]}
            add(rid,module,f["line"],"state_field_use_candidate",object_,field=f["field"],access=f["mode"],
                declaration_end_line=b["end_line"],binding_name=b["name"])
            accesses[module,b["name"],f["field"],"state_field"].append((rid,f,object_))
        for f in row.get("sql_fields",[]):
            found=resolve(f.get("base"))
            if not found:continue
            (module,b),rest=found
            if rest or b["kind"]!="connection_candidate":continue
            object_={**usage(index,module,b["line"]),"kind":"database_field","name":f["table"]+"."+f["field"]}
            accesses[module,b["name"],f["table"]+"."+f["field"],"database_field"].append((rid,f,object_))
    for key,rows in accesses.items():
        readers=[x for x in rows if x[1]["mode"]=="read"]
        writers=[x for x in rows if x[1]["mode"]=="write"]
        if len(readers)*len(writers)>100:
            unknowns.append("某静态字段存在过多读写组合，未选取部分作为确定依赖。");continue
        for reader,rf,obj in readers:
            for writer,wf,_ in writers:
                add(reader,writer,rf["line"],key[-1]+"_read_after_write_candidate",
                    {**usage(index,writer,wf["line"]),"kind":obj["kind"],"name":obj["name"]},
                    field=rf["field"],declaration_ref_id=obj["ref_id"],declaration_line=obj["line"],
                    writer_key=[wf["base"],wf.get("table"),wf["field"]])
    if any(row.get("impact_truncated") for row in facts.values()):unknowns.append("部分参数、字段和使用点语法达到预算。")
    if len(edges)>=_MAX_EDGES:unknowns.append("静态参数与字段依赖达到预算，更多关系未验证。")
    return call_edges,http_edges,tuple(edges),facts,tuple(dict.fromkeys(unknowns))

class ChangeSpans(dict):
    """Current changed lines plus structural differences for known objects."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.parameters={}
        self.state_fields={}
        self.configuration={}
        self.writes={}

def describe_changes(index,parent,spans):
    spans=ChangeSpans(spans)
    if not spans:return spans
    current=facts_for_index(index);old=facts_for_index(parent)
    previous=defaultdict(list)
    for ref in parent.symbols.values():previous[ref.path,ref.symbol].append(ref)
    for ref in index.symbols.values():
        if ref.path not in spans:continue
        prior=previous.get((ref.path,ref.symbol),[])
        if len(prior)!=1:continue
        before=old.get(prior[0].ref_id,{});after=current.get(ref.ref_id,{})
        def signatures(rows):return {v["name"]:v.get("signature_hash") for v in rows}
        if not before.get("parameters_unknown") and not after.get("parameters_unknown"):
            old_params=signatures(before.get("parameters",[]));new_params=signatures(after.get("parameters",[]))
            spans.parameters[ref.ref_id]={name for name,h in new_params.items() if h and old_params.get(name)!=h}
        bindings={b["name"]:b for b in before.get("module_bindings",[])}
        changed_configs=set()
        for b in after.get("module_bindings",[]):
            prior_binding=bindings.get(b["name"],{})
            if b.get("kind")=="configuration" and b.get("signature_hash") and b["signature_hash"]!=prior_binding.get("signature_hash"):
                changed_configs.add(b["name"])
            if b.get("kind")=="state" and isinstance(b.get("fields"),list) and isinstance(prior_binding.get("fields"),list):
                old_fields=signatures(prior_binding["fields"]);new_fields=signatures(b["fields"])
                spans.state_fields[ref.ref_id,b["name"]]={name for name,h in new_fields.items() if h and old_fields.get(name)!=h}
        spans.configuration[ref.ref_id]=changed_configs
        def writes(row):
            groups=defaultdict(list)
            for f in [*row.get("field_uses",[]),*row.get("sql_fields",[])]:
                if f.get("mode")=="write":groups[f.get("base"),f.get("table"),f.get("field")].append(f.get("write_hash"))
            return groups
        old_writes=writes(before);new_writes=writes(after)
        spans.writes[ref.ref_id]={k for k,v in new_writes.items() if all(v) and None not in old_writes.get(k,[]) and sorted(v)!=sorted(old_writes.get(k,[]))}
    return spans

def semantic_edge_selected(edge,seed,index,change_spans):
    """Only selected declarations can connect a diff's broad module seed.

    An absent or incomplete span cannot be guessed from module names.
    """
    if not edge.get("object"):return True
    if index.symbols[edge["to_ref_id"]].symbol!="<module>":return True
    if seed!=edge["to_ref_id"]:return False
    obj=edge["object"];lines=(change_spans or {}).get(obj["path"])
    if lines is None or not any(obj["line"]<=n<=edge.get("declaration_end_line",obj["line"]) for n in lines):return False
    if edge["relation"]=="configuration_read_candidate":
        changed=getattr(change_spans,"configuration",{}).get(seed)
        if changed is not None:return obj["name"] in changed
    if edge["relation"]=="state_field_use_candidate":
        changed=getattr(change_spans,"state_fields",{}).get((seed,edge.get("binding_name")))
        if changed is not None:return edge.get("field") in changed
        # A shared object whose changed fields could not be compared cannot
        # safely nominate every consumer as a precise regression attachment.
        return False
    return True

def contextual_semantic_edge(edge,seed,kind,change_spans):
    """Same-field readers are precise only when the writer itself changed.

    A different edit in the writer or its dependency can still affect the
    write, but absent data-flow proof keep it an enlarged candidate.
    """
    if kind!="actual_revision_diff" or not edge.get("writer_key"):return edge
    changed=getattr(change_spans,"writes",{}).get(seed)
    if seed==edge["to_ref_id"] and changed is not None and tuple(edge["writer_key"]) in changed:
        return edge
    return {**edge,"ambiguous":True,"parameter_unknown_reason":"同字段静态读写关系存在，但当前变更是否到达该写入表达式待核实。"}
