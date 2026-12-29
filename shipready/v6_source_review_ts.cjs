/* Fixed platform syntax-only parser. Inspected source is data on stdin.
 * No imports, type-checker, project configuration, evaluation or target code.
 */
'use strict';
const fs=require('node:fs');
const ts=require(process.argv[2]);
const inputs=JSON.parse(fs.readFileSync(0,'utf8'));
let nodeBudget=220000, findingBudget=120;
const ident=/^[A-Za-z_$][A-Za-z0-9_$]{0,79}$/;
const blocked=/(password|secret|token|cookie|authorization|api_?key|private_?key|credential)/i;
const safe=s=>typeof s==='string'&&s.length<=160&&s.split('.').every(x=>ident.test(x)&&!blocked.test(x));
function prop(n) {
  if(!n)return null;
  while(ts.isParenthesizedExpression(n)||ts.isNonNullExpression(n)||ts.isAsExpression(n))n=n.expression;
  if(ts.isIdentifier(n))return safe(n.text)?n.text:null;
  if(ts.isPropertyAccessExpression(n)){
    const base=prop(n.expression),key=n.name.text;return base&&safe(key)?base+'.'+key:null;
  }
  if(ts.isElementAccessExpression(n)&&n.argumentExpression&&ts.isStringLiteralLike(n.argumentExpression)){
    const base=prop(n.expression),key=n.argumentExpression.text;return base&&safe(key)&&!key.includes('.')?base+'.'+key:null;
  }
  return null;
}
// Report only a generic privacy boundary, never the sensitive identifier,
// value, literal, or its source spelling. The original refusal remains.
function sensitiveMember(n){
  if(!n)return false;
  while(ts.isParenthesizedExpression(n)||ts.isNonNullExpression(n)||ts.isAsExpression(n))n=n.expression;
  if(ts.isIdentifier(n))return blocked.test(n.text);
  if(ts.isPropertyAccessExpression(n))return blocked.test(n.name.text)||sensitiveMember(n.expression);
  if(ts.isElementAccessExpression(n)&&n.argumentExpression&&ts.isStringLiteralLike(n.argumentExpression))
    return blocked.test(n.argumentExpression.text)||sensitiveMember(n.expression);
  return false;
}
const rootName=n=>n?.split('.')[0];
const isFn=n=>ts.isFunctionDeclaration(n)||ts.isFunctionExpression(n)||ts.isArrowFunction(n)||ts.isMethodDeclaration(n);
const hasAsync=n=>(n.modifiers||[]).some(m=>m.kind===ts.SyntaxKind.AsyncKeyword);
function bindingNames(n,out){
  if(!n)return;
  if(ts.isIdentifier(n))out.add(n.text);
  else if(ts.isObjectBindingPattern(n)||ts.isArrayBindingPattern(n))for(const e of n.elements)if(ts.isBindingElement(e))bindingNames(e.name,out);
}
function walk(n,fn,skipFn=true){
  if(--nodeBudget<0)throw Error('syntax budget');
  if(skipFn&&isFn(n)){fn(n);return;}
  fn(n);ts.forEachChild(n,c=>walk(c,fn,skipFn));
}
function names(n){
  const result=new Set();
  if(n)walk(n,q=>{
    if(!ts.isIdentifier(q)||!safe(q.text))return;
    const p=q.parent;
    if(p&&((ts.isPropertyAccessExpression(p)&&p.name===q)||(ts.isPropertyAssignment(p)&&p.name===q)||
      ((ts.isVariableDeclaration(p)||ts.isParameter(p)||ts.isBindingElement(p))&&p.name===q)))return;
    result.add(q.text);
  });
  return result;
}
function flattenLogical(n,operator,out){
  if(ts.isParenthesizedExpression(n))return flattenLogical(n.expression,operator,out);
  if(ts.isBinaryExpression(n)&&n.operatorToken.kind===operator){
    flattenLogical(n.left,operator,out);flattenLogical(n.right,operator,out);
  }else out.push(n);
}
function immediateReturn(n){
  return ts.isReturnStatement(n)||(ts.isBlock(n)&&n.statements.length===1&&ts.isReturnStatement(n.statements[0]));
}
// No identifier- or property-name convention. Only exact static member
// expressions and the unique lexical capture used in the awaited arguments.
function compareIdentity(e,capture,generations,positive){
  const ops=positive?[ts.SyntaxKind.EqualsEqualsEqualsToken,ts.SyntaxKind.EqualsEqualsToken]:
    [ts.SyntaxKind.ExclamationEqualsEqualsToken,ts.SyntaxKind.ExclamationEqualsToken];
  if(!ts.isBinaryExpression(e)||!ops.includes(e.operatorToken.kind))return null;
  const a=prop(e.left),b=prop(e.right);
  if((a===capture.current&&b===capture.local)||(b===capture.current&&a===capture.local))return 'identity';
  if(generations.some(g=>(a===g.local&&b===g.counter)||(b===g.local&&a===g.counter)))return 'sequence';
  return null;
}
function guard(node,capture,generations,positive=false){
  if(!ts.isIfStatement(node)||node.elseStatement||(!positive&&!immediateReturn(node.thenStatement)))return null;
  const parts=[];flattenLogical(node.expression,positive?ts.SyntaxKind.AmpersandAmpersandToken:ts.SyntaxKind.BarBarToken,parts);
  let identity=false,sequence=false;
  for(const e of parts){
    const type=compareIdentity(e,capture,generations,positive);
    if(type==='identity')identity=true;
    else if(type==='sequence')sequence=true;
    else return null;
  }
  return {identity,sequence};
}
function emptyGuard(n,capture){
  if(!ts.isIfStatement(n)||n.elseStatement||!immediateReturn(n.thenStatement))return false;
  const e=n.expression;
  if(ts.isPrefixUnaryExpression(e)&&e.operator===ts.SyntaxKind.ExclamationToken&&prop(e.operand)===capture.local)return true;
  if(ts.isBinaryExpression(e)&&[ts.SyntaxKind.EqualsEqualsToken,ts.SyntaxKind.EqualsEqualsEqualsToken].includes(e.operatorToken.kind)){
    return (prop(e.left)===capture.local&&[ts.SyntaxKind.NullKeyword,ts.SyntaxKind.UndefinedKeyword].includes(e.right.kind))||
      (prop(e.right)===capture.local&&e.left.kind===ts.SyntaxKind.NullKeyword);
  }
  return false;
}
function awaitCount(n){let count=0;walk(n,q=>{if(ts.isAwaitExpression(q))count++});return count}
function moduleFacts(sf){
  const vueRefs=new Set(),objects=new Map(),declCounts=new Map(),functions=[];
  const count=n=>declCounts.set(n,(declCounts.get(n)||0)+1);
  for(const st of sf.statements){
    if(ts.isImportDeclaration(st)&&ts.isStringLiteralLike(st.moduleSpecifier)&&st.moduleSpecifier.text==='vue'){
      const clause=st.importClause;
      if(clause?.namedBindings&&ts.isNamedImports(clause.namedBindings))
        for(const e of clause.namedBindings.elements)if(['ref','shallowRef','reactive'].includes((e.propertyName||e.name).text))vueRefs.add(e.name.text);
    }
  }
  for(const st of sf.statements){
    if(ts.isFunctionDeclaration(st)&&st.name){count(st.name.text);if(hasAsync(st)&&st.body)functions.push({n:st,name:st.name.text,start:st});}
    if(!ts.isVariableStatement(st))continue;
    const constant=!!(st.declarationList.flags&ts.NodeFlags.Const);
    for(const d of st.declarationList.declarations){
      if(!ts.isIdentifier(d.name))continue;
      const name=d.name.text;count(name);
      if(!safe(name)||!d.initializer)continue;
      const v=d.initializer;
      if(isFn(v)&&hasAsync(v)&&v.body&&ts.isBlock(v.body))functions.push({n:v,name,start:d});
      else if(ts.isObjectLiteralExpression(v)||ts.isArrayLiteralExpression(v))objects.set(name,'object');
      else if(ts.isCallExpression(v)&&vueRefs.has(prop(v.expression)))objects.set(name,'vue_state');
      else if(!constant&&[ts.SyntaxKind.StringLiteral,ts.SyntaxKind.NumericLiteral,ts.SyntaxKind.NullKeyword,ts.SyntaxKind.TrueKeyword,ts.SyntaxKind.FalseKeyword].includes(v.kind))objects.set(name,'scalar');
    }
  }
  for(const name of objects.keys())if(declCounts.get(name)!==1)objects.delete(name);
  return {objects,functions:functions.filter(x=>declCounts.get(x.name)===1)};
}
function analyze(input){
  const kind=input.ext==='.tsx'?ts.ScriptKind.TSX:input.ext==='.jsx'?ts.ScriptKind.JSX:input.ext==='.ts'?ts.ScriptKind.TS:ts.ScriptKind.JS;
  const sf=ts.createSourceFile(input.path,input.text,ts.ScriptTarget.Latest,true,kind);
  if(sf.parseDiagnostics.length)return {key:input.key,findings:[],unknowns:['SYNTAX_ERRORS'],examined:0};
  const line=n=>sf.getLineAndCharacterOfPosition(n.getStart(sf)).line+1+input.offset;
  const col=n=>sf.getLineAndCharacterOfPosition(n.getStart(sf)).character+1;
  const endLine=n=>sf.getLineAndCharacterOfPosition(Math.max(n.getStart(sf),n.end-1)).line+1+input.offset;
  const {objects,functions}=moduleFacts(sf);
  const rows=[],unknowns=new Set();
  function entrySites(target){
    const sites=[];let shadowed=false;
    walk(sf,n=>{
      if((ts.isParameter(n)||ts.isBindingElement(n)||ts.isVariableDeclaration(n)||ts.isFunctionDeclaration(n))&&n.name&&ts.isIdentifier(n.name)&&n.name.text===target.name&&n!==target.n&&n!==target.start)shadowed=true;
      if(ts.isBinaryExpression(n)&&n.operatorToken.kind>=ts.SyntaxKind.FirstAssignment&&n.operatorToken.kind<=ts.SyntaxKind.LastAssignment&&prop(n.left)===target.name)shadowed=true;
    },false);
    if(shadowed)return {sites:[],binding_known:false};
    walk(sf,n=>{
      if(n.pos>=target.n.pos&&n.end<=target.n.end)return;
      if(!ts.isCallExpression(n))return;
      const k=prop(n.expression);
      let actual=k===target.name;
      let timer=['setInterval','window.setInterval','globalThis.setInterval'].includes(k)&&n.arguments.some(a=>prop(a)===target.name);
      if(!actual&&!timer)return;
      let p=n.parent;
      while(p&&p!==sf){
        if(ts.isCallExpression(p)&&['setInterval','window.setInterval','globalThis.setInterval'].includes(prop(p.expression))){timer=true;break;}
        p=p.parent;
      }
      if(sites.length<20)sites.push({line:line(n),column:col(n),kind:timer?'timer_candidate':'call_site',
        invocation_form:ts.isVoidExpression(n.parent)?'void_call':timer?'timer':'call'});
    },false);
    return {sites,binding_known:true};
  }
  for(const fn of functions){
    if(!safe(fn.name)||!ts.isBlock(fn.n.body)||fn.n.body.end-fn.n.body.pos>80000)continue;
    const body=fn.n.body.statements,locals=new Set();
    for(const p of fn.n.parameters||[])bindingNames(p.name,locals);
    walk(fn.n.body,n=>{
      if(ts.isVariableDeclaration(n)||ts.isParameter(n)||ts.isBindingElement(n))bindingNames(n.name,locals);
      if(ts.isCatchClause(n)&&n.variableDeclaration)bindingNames(n.variableDeclaration.name,locals);
      if(ts.isFunctionDeclaration(n)&&n.name)locals.add(n.name.text);
    });
    const shared=x=>safe(x)&&objects.has(rootName(x))&&!locals.has(rootName(x))&&
      (objects.get(rootName(x))==='scalar'||x.includes('.'));
    // One structural await, a direct function body or single direct try block.
    const aw=Array.from(body).filter(s=>awaitCount(s)>0);
    if(!aw.length)continue;
    if(aw.length!==1||awaitCount(aw[0])!==1){unknowns.add('MULTIPLE_AWAITS_OR_BRANCHES');continue;}
    const stmt=aw[0],tryStmt=ts.isTryStatement(stmt)?stmt:null;
    if(tryStmt?.finallyBlock){unknowns.add('POSSIBLE_LIFECYCLE_CONTROL');continue;}
    const success=tryStmt?Array.from(tryStmt.tryBlock.statements):Array.from(body);
    const awaitStatements=success.filter(s=>awaitCount(s)>0);
    if(awaitStatements.length!==1||!ts.isVariableStatement(awaitStatements[0])){unknowns.add('UNSUPPORTED_AWAIT_SHAPE');continue;}
    const awaitStmt=awaitStatements[0];
    const awaited=[];
    for(const d of awaitStmt.declarationList.declarations)if(d.initializer&&ts.isAwaitExpression(d.initializer))awaited.push(d);
    if(awaited.length!==1){unknowns.add('UNSUPPORTED_AWAIT_SHAPE');continue;}
    const awaitedDecl=awaited[0],awaitedNames=new Set();bindingNames(awaitedDecl.name,awaitedNames);
    if(!awaitedNames.size)continue;
    const before=Array.from(body).filter(s=>s.end<=stmt.pos).concat(tryStmt?success.filter(s=>s.end<=awaitStmt.pos):[]);
    const captures=[],generations=[];
    let unsafe=false;
    for(const st of before){
      if(ts.isVariableStatement(st)&&(st.declarationList.flags&ts.NodeFlags.Const)){
        for(const d of st.declarationList.declarations){
          if(!ts.isIdentifier(d.name)||!d.initializer)continue;
          if(blocked.test(d.name.text)||sensitiveMember(d.initializer)){
            unknowns.add('SENSITIVE_IDENTIFIER_OMITTED');continue;
          }
          if(!safe(d.name.text))continue;
          const p=prop(d.initializer);
          if(p&&shared(p))captures.push({local:d.name.text,current:p,line:line(d)});
          const q=d.initializer;
          if(ts.isPrefixUnaryExpression(q)&&q.operator===ts.SyntaxKind.PlusPlusToken){
            const counter=prop(q.operand);
            if(shared(counter))generations.push({local:d.name.text,counter,line:line(d)});
          }
        }
      }
    }
    const actualCalls=[];
    walk(awaitedDecl.initializer.expression,n=>{
      if(!ts.isCallExpression(n))return;
      const callee=prop(n.expression);
      if(!callee||callee==='Promise.all'||callee==='Promise.allSettled')return;
      const args=n.arguments.map(a=>[...names(a)]);
      if(actualCalls.length<20)actualCalls.push({callee,line:line(n),column:col(n),args});
      if(n.arguments.some(a=>[...names(a)].some(x=>x==='signal')))unsafe=true;
    });
    const used=captures.filter(c=>actualCalls.some(a=>a.args.some(v=>v.includes(c.local))));
    const afterAwait=success.filter(s=>s.pos>=awaitStmt.end);
    // When multiple request fields are captured, select one ONLY if the
    // success branch itself structurally identifies one exact identity pair.
    // A different attribute, dynamic index, composite key or multiple exact
    // compared pairs does not authorize guessing which field is the identity.
    const guarded=used.filter(c=>afterAwait.some(st=>guard(st,c,generations)?.identity||
      guard(st,c,generations,true)?.identity));
    const chosen=used.length===1?used:(guarded.length===1?guarded:[]);
    if(chosen.length!==1){unknowns.add('IDENTITY_CAPTURE_UNKNOWN');continue;}
    const capture=chosen[0];
    // An identity capture must not be reassigned; any other early guard or
    // control flow before await may serialize/cancel. Do not infer a defect.
    for(const st of before){
      if(ts.isReturnStatement(st)||ts.isThrowStatement(st)){unsafe=true;break;}
      if(ts.isIfStatement(st)&&!used.some(c=>emptyGuard(st,c))){unsafe=true;break;}
      if(ts.isForStatement(st)||ts.isForOfStatement(st)||ts.isWhileStatement(st)||ts.isTryStatement(st)||ts.isSwitchStatement(st)){unsafe=true;break;}
    }
    walk(fn.n.body,n=>{
      if(ts.isNewExpression(n)&&prop(n.expression)==='AbortController')unsafe=true;
      if(ts.isCallExpression(n)&&prop(n.expression)?.endsWith('.abort'))unsafe=true;
      if(ts.isBinaryExpression(n)&&n.operatorToken.kind>=ts.SyntaxKind.FirstAssignment&&n.operatorToken.kind<=ts.SyntaxKind.LastAssignment&&prop(n.left)===capture.local)unsafe=true;
    });
    if(unsafe){unknowns.add('POSSIBLE_SERIALIZATION_OR_CANCELLATION');continue;}
    const calls=actualCalls.filter(a=>a.args.some(v=>v.includes(capture.local))).map(a=>({callee:a.callee,line:a.line,column:a.column,
      argument_positions:a.args.flatMap((v,i)=>v.includes(capture.local)?[i]:[])}));
    function branch(stmts,inputs,prior={identity:false,sequence:false},depth=0){
      const writes=[];let {identity,sequence}=prior,ambiguous=false;
      if(depth>1)return {writes,ambiguous:true};
      for(const s of stmts){
        if(ts.isIfStatement(s)){
          const g=guard(s,capture,generations);
          if(g){
            identity=identity||g.identity;sequence=sequence||g.sequence;
            continue;
          }
          const positive=guard(s,capture,generations,true);
          if(!positive||(!positive.identity&&!positive.sequence)){ambiguous=true;break}
          // A positive comparison governs only its consequent; do not
          // propagate it to unrelated writes after the closed block.
          const nested=branch(ts.isBlock(s.thenStatement)?Array.from(s.thenStatement.statements):[s.thenStatement],
            inputs,{identity:identity||positive.identity,sequence:sequence||positive.sequence},depth+1);
          if(nested.ambiguous){ambiguous=true;break}
          writes.push(...nested.writes);continue;
        }
        if(ts.isExpressionStatement(s)&&ts.isBinaryExpression(s.expression)&&s.expression.operatorToken.kind===ts.SyntaxKind.EqualsToken){
          const ex=s.expression,field=prop(ex.left);
          if(shared(field)&&[...names(ex.right)].some(x=>inputs.has(x))){
            writes.push({field,line:line(ex),column:col(ex),identity_guard:identity,sequence_guard:sequence});
          }
          continue;
        }
        if(ts.isExpressionStatement(s)&&ts.isCallExpression(s.expression)){if(!writes.length){ambiguous=true;break}continue}
        if(ts.isReturnStatement(s)||ts.isThrowStatement(s))break;
        if(ts.isVariableStatement(s)||ts.isExpressionStatement(s))continue;
        // Nested writes/branches are not a proved linear post-await path.
        ambiguous=true;break;
      }
      return {writes,ambiguous};
    }
    const post=success.filter(s=>s.pos>=awaitStmt.end);
    const good=branch(post,awaitedNames);
    let bad={writes:[],ambiguous:false};
    if(tryStmt?.catchClause){
      const errs=new Set();bindingNames(tryStmt.catchClause.variableDeclaration?.name,errs);
      bad=branch(Array.from(tryStmt.catchClause.block.statements),errs);
    }
    if(good.ambiguous||bad.ambiguous){unknowns.add('UNRESOLVED_POST_AWAIT_GUARD');continue;}
    if(!good.writes.length)continue;
    const issues=[];
    if(good.writes.some(w=>!w.identity_guard&&!w.sequence_guard))issues.push({rule_id:'ASYNC_MISSING_SUCCESS_SCOPE',writes:good.writes.filter(w=>!w.identity_guard&&!w.sequence_guard)});
    if(good.writes.some(w=>w.identity_guard&&!w.sequence_guard))issues.push({rule_id:'ASYNC_IDENTITY_ONLY_SUCCESS',writes:good.writes.filter(w=>w.identity_guard&&!w.sequence_guard)});
    if(bad.writes.some(w=>!w.identity_guard&&!w.sequence_guard))issues.push({rule_id:'ASYNC_MISSING_ERROR_SCOPE',writes:bad.writes.filter(w=>!w.identity_guard&&!w.sequence_guard)});
    if(bad.writes.some(w=>w.identity_guard&&!w.sequence_guard)&&good.writes.every(w=>w.sequence_guard))issues.push({rule_id:'ASYNC_IDENTITY_ONLY_ERROR',writes:bad.writes.filter(w=>w.identity_guard&&!w.sequence_guard)});
    if(!issues.length)continue;
    const entry=entrySites(fn);
    for(const issue of issues){
      if(--findingBudget<0){unknowns.add('FINDING_BUDGET');break;}
      rows.push({symbol:fn.name,start_line:line(fn.start),end_line:endLine(fn.n),capture,calls,await_line:line(awaitStmt),entry_sites:entry.sites,entry_binding_known:entry.binding_known,
                 ...issue});
    }
  }
  return {key:input.key,findings:rows,unknowns:[...unknowns],examined:functions.length};
}
const out=[];
for(const i of inputs){
 try{out.push(analyze(i))}catch(e){out.push({key:i.key,findings:[],unknowns:['SYNTAX_BUDGET_OR_PARSER_FAILURE'],examined:0});}
}
process.stdout.write(JSON.stringify(out));
