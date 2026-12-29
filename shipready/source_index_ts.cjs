
const fs = require('fs');
const hash = n=>require('crypto').createHash('sha256').update(n).digest('hex');
const ts = require(process.argv[2]);
const inputs = JSON.parse(fs.readFileSync(0, 'utf8'));
const result = [];
let remainingSymbols = 1200, remainingCalls = 6000, remainingNodes = 360000, remainingRequests = 1200, remainingRouteHints = 1600, remainingActions = 1000;
for (const input of inputs) {
  const kind = input.ext === '.tsx' ? ts.ScriptKind.TSX : input.ext === '.jsx' ? ts.ScriptKind.JSX :
    input.ext === '.ts' ? ts.ScriptKind.TS : ts.ScriptKind.JS;
  const sf = ts.createSourceFile(input.path, input.text, ts.ScriptTarget.Latest, true, kind);
  const line = pos => sf.getLineAndCharacterOfPosition(Math.min(Math.max(pos,0), sf.end)).line + 1 + input.offset;
  const rows = [{name:'<module>', local_name:'<module>', start:1+input.offset,
    end:line(Math.max(0,sf.end-1)),calls:[],targets:[],exported:[],parent:null}];
  const imports = [], explicitExports = [], reexports = [], warnings = [], actions = [];
  const warn = msg => { if(!warnings.includes(msg)) warnings.push(msg); };
  const pushTarget = (row,t) => {
    if(t && !row.targets.includes(t)) {
      if(row.targets.length < 300) row.targets.push(t);
      else warn('DOM 目标索引预算超限');
    }
  };
  if(--remainingSymbols < 0 || remainingNodes<=0) {
    result.push({key:input.key,symbols:[],imports:[],warnings:['全局语法索引预算超限']});
    continue;
  }
  const aliases = new Map(), ambiguous = new Set();
  const simpleAliasCounts=new Map(), simpleConstAliases=new Map();
  const aliasCount=k=>simpleAliasCounts.set(k,(simpleAliasCounts.get(k)||0)+1);
  const modifiers = n => n.modifiers || [];
  const has = (n,k) => modifiers(n).some(m=>m.kind===k);
  const nameOf = n => {
    if (!n) return null;
    if (ts.isIdentifier(n) || n.kind===ts.SyntaxKind.ThisKeyword || n.kind===ts.SyntaxKind.SuperKeyword) return n.getText(sf);
    if (ts.isPropertyAccessExpression(n)) { const x=nameOf(n.expression); return x ? x+'.'+n.name.text : null; }
    return null;
  };
  const literal = n => n && (ts.isStringLiteralLike(n)) ? n.text : null;
  const methods = new Set(['GET','HEAD','POST','PUT','PATCH','DELETE','OPTIONS']);
  // Only a literal absolute path, or a literal prefix ending before a dynamic
  // query, is a static path. Dynamic path segments are never guessed.
  const urlPath = n => {
    let v=literal(n), queryDynamic=false;
    if(v===null && n && ts.isTemplateExpression(n) && n.head.text.includes('?')) {v=n.head.text;queryDynamic=true;}
    if(v===null && n && ts.isBinaryExpression(n) && n.operatorToken.kind===ts.SyntaxKind.PlusToken) {
      let first=n;
      while(ts.isBinaryExpression(first)&&first.operatorToken.kind===ts.SyntaxKind.PlusToken)first=first.left;
      let head=literal(first);
      if(head!==null&&head.includes('?')){v=head;queryDynamic=true;}
    }
    if(v===null||v.length>1000||!v.startsWith('/')||v.startsWith('//')||v.includes('\\'))return null;
    const path=v.split(/[?#]/,1)[0];
    return path&&path.length<=520?{path,query_dynamic:queryDynamic}:null;
  };
  const options = n => {
    if(!n)return {method:'GET'};
    if(!ts.isObjectLiteralExpression(n))return null;
    let method='GET', seen=false;
    for(const p of n.properties){
      if(!ts.isPropertyAssignment(p)||(!ts.isIdentifier(p.name)&&!ts.isStringLiteralLike(p.name)))return null;
      const name=p.name.text;
      if(name==='method'){
        if(seen)return null;seen=true;
        const v=literal(p.initializer);
        if(v===null||!methods.has(v.toUpperCase()))return null;
        method=v.toUpperCase();
      }
    }
    return {method};
  };
  const httpLiteral = n => {
    if(!ts.isCallExpression(n))return null;
    const fn=nameOf(n.expression)||'';
    if(['fetch','window.fetch','globalThis.fetch'].includes(fn)){
      const path=urlPath(n.arguments[0]), opt=options(n.arguments[1]);
      return {recognized:true,record:path&&opt?{...path,...opt,client:'fetch',line:line(n.getStart(sf))}:null};
    }
    const m=fn.match(/^axios\.(get|head|post|put|patch|delete|options)$/);
    if(m){const path=urlPath(n.arguments[0]);return {recognized:true,record:path?{...path,method:m[1].toUpperCase(),client:'axios',line:line(n.getStart(sf))}:null};}
    return null;
  };
  // Resolve only a single top-level DOM helper whose body is exactly the
  // named DOM method applied to its sole unmodified identifier parameter.
  const helperCandidates=new Map(), helperWrites=new Set();
  function registerHelper(name,fn){
    if(!name||!fn||fn.parameters.length!==1||!ts.isIdentifier(fn.parameters[0].name)||
      fn.parameters[0].initializer||fn.parameters[0].dotDotDotToken||!fn.body)return;
    const param=fn.parameters[0].name.text;
    const expr=ts.isBlock(fn.body)?
      (fn.body.statements.length===1&&ts.isReturnStatement(fn.body.statements[0])?fn.body.statements[0].expression:null):fn.body;
    if(!expr||!ts.isCallExpression(expr)||expr.arguments.length!==1||!ts.isIdentifier(expr.arguments[0])||expr.arguments[0].text!==param)return;
    const method=nameOf(expr.expression)||'';
    if(!/^(?:(?:window|globalThis)\.)?document\.(?:getElementById|querySelector)$/.test(method))return;
    helperCandidates.set(name,helperCandidates.has(name)?null:method);
  }
  for(const st of sf.statements){
    if(ts.isFunctionDeclaration(st)&&st.name)registerHelper(st.name.text,st);
    if(ts.isVariableStatement(st)&&(st.declarationList.flags&ts.NodeFlags.Const))for(const d of st.declarationList.declarations)
      if(ts.isIdentifier(d.name)&&d.initializer&&(ts.isArrowFunction(d.initializer)||ts.isFunctionExpression(d.initializer)))
        registerHelper(d.name.text,d.initializer);
  }
  const helperTarget=n=>{
    if(!n||!ts.isCallExpression(n)||n.arguments.length!==1||simpleAliasCounts.has('document')||simpleAliasCounts.has('window')||simpleAliasCounts.has('globalThis'))return null;
    const name=nameOf(n.expression),method=helperCandidates.get(name),value=literal(n.arguments[0]);
    if(!method||helperWrites.has(name)||simpleAliasCounts.get(name)!==1||!value||value.length>180)return null;
    if(method.endsWith('.getElementById'))return value;
    const m=value.match(/^#([\w.:\-\u0080-\uffff]+)$/)||value.match(/^\[\s*data-testid\s*=\s*["']?([^"'\]\s]+)["']?\s*\]$/);
    return m?m[1]:null;
  };
  const target = n => {
    if (!n || !ts.isCallExpression(n)) return null;
    const helper=helperTarget(n);if(helper)return helper;
    const fn=nameOf(n.expression)||'', v=literal(n.arguments[0]);
    if (v===null || v.length>180) return null;
    if (fn.endsWith('.getElementById') || fn.endsWith('.getByTestId')) return v;
    if (fn.endsWith('.querySelector') || fn.endsWith('.querySelectorAll')) {
      const m=v.match(/^#([\w.:\-\u0080-\uffff]+)$/) || v.match(/^\[\s*data-testid\s*=\s*["']?([^"'\]\s]+)["']?\s*\]$/);
      return m ? m[1] : null;
    }
    return null;
  };
  const nativeListenerTarget=n=>{
    if(!n||!ts.isCallExpression(n))return null;
    const fn=nameOf(n.expression)||'';
    if(!/^(?:(?:window|globalThis)\.)?document\.(?:getElementById|querySelector)$/.test(fn))return null;
    return target(n);
  };
  const addAlias = (k,v) => {
    if (!k || !v) return;
    if(aliases.size >= 600 && !aliases.has(k)) { warn('DOM 别名索引预算超限'); return; }
    if (aliases.has(k) && aliases.get(k)!==v) { ambiguous.add(k); aliases.delete(k); }
    else if (!ambiguous.has(k)) aliases.set(k,v);
  };
  function pre(n) {
    if(--remainingNodes < 0) { warn('语法节点预算超限'); return; }
    if(ts.isBinaryExpression(n)&&ts.isIdentifier(n.left)&&n.operatorToken.kind>=ts.SyntaxKind.FirstAssignment&&n.operatorToken.kind<=ts.SyntaxKind.LastAssignment)
      helperWrites.add(n.left.text);
    if((ts.isPrefixUnaryExpression(n)||ts.isPostfixUnaryExpression(n))&&ts.isIdentifier(n.operand)&&
       [ts.SyntaxKind.PlusPlusToken,ts.SyntaxKind.MinusMinusToken].includes(n.operator))helperWrites.add(n.operand.text);
    if((ts.isParameter(n)||ts.isFunctionDeclaration(n)||ts.isClassDeclaration(n)||ts.isImportClause(n)||
        ts.isImportSpecifier(n)||ts.isNamespaceImport(n)||ts.isBindingElement(n))&&n.name&&ts.isIdentifier(n.name))aliasCount(n.name.text);
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name)) {
      aliasCount(n.name.text);
      const to=nativeListenerTarget(n.initializer);
      if(to && (n.parent.flags&ts.NodeFlags.Const))simpleConstAliases.set(n.name.text,to);
      addAlias(n.name.text,to);
      if(n.initializer && ts.isObjectLiteralExpression(n.initializer)) {
        for(const p of n.initializer.properties) if(ts.isPropertyAssignment(p)) addAlias(n.name.text+'.'+p.name.getText(sf),target(p.initializer));
      }
    }
    ts.forEachChild(n,pre);
  }
  pre(sf);
  // A second bounded pass sees the full shadow/declaration counts, including
  // helpers declared after their lexical use; never execute the helper.
  let helperBudget=10000;
  function helperAliases(n){
    if(--helperBudget<0)return;
    if(ts.isVariableDeclaration(n)&&ts.isIdentifier(n.name)&&(n.parent.flags&ts.NodeFlags.Const)&&simpleAliasCounts.get(n.name.text)===1){
      const to=helperTarget(n.initializer);
      if(to){simpleConstAliases.set(n.name.text,to);addAlias(n.name.text,to);}
    }
    ts.forEachChild(n,helperAliases);
  }
  helperAliases(sf);if(helperBudget<0)warn('DOM 辅助函数别名索引达到预算');
  const actionTarget=n=>{
    if(simpleAliasCounts.has('document')||simpleAliasCounts.has('window')||simpleAliasCounts.has('globalThis'))return null;
    const to=nativeListenerTarget(n)||helperTarget(n);
    if(to)return to;
    const name=nameOf(n);
    return name&&simpleAliasCounts.get(name)===1?simpleConstAliases.get(name):null;
  };
  const actionBinding=(receiver,event,handler,n,current)=>{
    const to=actionTarget(receiver);
    if(!to||!['click','submit','change','input'].includes(event)||!handler)return;
    const row={target:to,event,owner:current.name,line:line(n.getStart(sf))};
    const handlerName=nameOf(handler);
    if(handlerName)row.handler=handlerName;
    else if(ts.isArrowFunction(handler)||ts.isFunctionExpression(handler)){
      row.handler_start=line(handler.getStart(sf));row.handler_end=line(Math.max(handler.getStart(sf),handler.end-1));
    }else return;
    if(remainingActions--<=0){warn('事件绑定索引达到预算');return;}
    actions.push(row);
  };
  const fieldKey=n=>{
    const word=n&&(ts.isIdentifier(n)||ts.isStringLiteralLike(n))?n.text:null;
    return word&&word.length<=80&&/^[A-Za-z_$][A-Za-z0-9_$-]*$/.test(word)&&
      !/(password|secret|token|cookie|authorization|api_?key|private_?key)/i.test(word)?word:null;
  };
  const hints=row=>(row.syntax_hints??={result_calls:[],fields:[],local_names:[],guard:false,calculation:false,pass_through:false,mutation:false});
  const impact=(row,key,item)=>{
    const h=hints(row);
    const list=(h[key]??=[]);
    if(list.length<200)list.push(item);
    else h.impact_truncated=true;
  };
  const safeName=n=>{
    const name=nameOf(n);
    return name&&name.length<=160&&name.split('.').every(part=>fieldKey({kind:ts.SyntaxKind.Identifier,text:part}))?name:null;
  };
  const exprNames=n=>{
    const result=new Set();let budget=120;
    function walk(q){
      if(!q||--budget<0||result.size>=12)return;
      if(ts.isIdentifier(q)||ts.isPropertyAccessExpression(q)){
        const name=safeName(q);if(name)result.add(name);
        return;
      }
      if(ts.isFunctionLike(q))return;
      if(ts.isCallExpression(q)){for(const arg of q.arguments)walk(arg);return;}
      if(ts.isPropertyAssignment(q)){walk(q.initializer);return;}
      ts.forEachChild(q,walk);
    }
    walk(n);return [...result];
  };
  const jsonFields=n=>{
    if(!n)return [];
    if(ts.isCallExpression(n)&&nameOf(n.expression)==='JSON.stringify'&&n.arguments.length===1)n=n.arguments[0];
    if(!ts.isObjectLiteralExpression(n)||n.properties.some(p=>!(ts.isPropertyAssignment(p)||ts.isShorthandPropertyAssignment(p))))return [];
    return n.properties.map(p=>({field:fieldKey(p.name),inputs:exprNames(ts.isPropertyAssignment(p)?p.initializer:p.name)})).filter(x=>x.field).slice(0,30);
  };
  const unwrapAwait=n=>n&&ts.isAwaitExpression(n)?n.expression:n;
  function responseUses(root,param){
    const uses=[];let budget=500;
    function walk(q){
      if(!q||--budget<0||uses.length>=30||ts.isFunctionLike(q))return;
      if(ts.isPropertyAccessExpression(q)&&ts.isIdentifier(q.expression)&&q.expression.text===param){
        const field=fieldKey(q.name),p=q.parent;
        if(field&&!(ts.isBinaryExpression(p)&&p.left===q)){
          const destination=ts.isBinaryExpression(p)&&p.right===q&&p.operatorToken.kind===ts.SyntaxKind.EqualsToken?
            safeName(p.left):null;
          uses.push({field,line:line(q.getStart(sf)),destination});
        }
      }
      ts.forEachChild(q,walk);
    }
    walk(root);return uses;
  }
  const oneParam=fn=>fn&&(ts.isArrowFunction(fn)||ts.isFunctionExpression(fn))&&fn.parameters.length===1&&
      ts.isIdentifier(fn.parameters[0].name)&&!fn.parameters[0].initializer&&!fn.parameters[0].dotDotDotToken?fn.parameters[0].name.text:null;
  const returned=fn=>!ts.isBlock(fn.body)?fn.body:
    fn.body.statements.length===1&&ts.isReturnStatement(fn.body.statements[0])?fn.body.statements[0].expression:null;
  const thenCall=n=>n.parent&&ts.isPropertyAccessExpression(n.parent)&&n.parent.expression===n&&n.parent.name.text==='then'&&
    ts.isCallExpression(n.parent.parent)&&n.parent.parent.expression===n.parent&&n.parent.parent.arguments.length===1?n.parent.parent:null;
  function fetchResponseUses(n){
    const first=thenCall(n);
    if(first){
      const fn=first.arguments[0],param=oneParam(fn),output=param&&returned(fn);
      if(!output||!ts.isCallExpression(output)||nameOf(output.expression)!==param+'.json'||output.arguments.length)return [];
      const second=thenCall(first),next=second?.arguments[0],data=oneParam(next);
      return data?responseUses(next.body,data):[];
    }
    const wait=n.parent;
    if(!ts.isAwaitExpression(wait)||!ts.isVariableDeclaration(wait.parent)||wait.parent.initializer!==wait)return [];
    const decl=wait.parent;
    if(!ts.isIdentifier(decl.name)||!(decl.parent.flags&ts.NodeFlags.Const))return [];
    const response=decl.name.text,stmt=decl.parent.parent,block=stmt.parent;
    if(!ts.isBlock(block))return [];
    const statements=Array.from(block.statements),position=statements.indexOf(stmt);
    if(position<0)return [];
    const matches=[];
    for(const st of statements.slice(position+1)){
      if(!ts.isVariableStatement(st)||!(st.declarationList.flags&ts.NodeFlags.Const))continue;
      for(const d of st.declarationList.declarations){
        const init=unwrapAwait(d.initializer);
        if(ts.isIdentifier(d.name)&&init&&ts.isCallExpression(init)&&nameOf(init.expression)===response+'.json'&&!init.arguments.length)
          matches.push({name:d.name.text,position:statements.indexOf(st)});
      }
    }
    if(matches.length!==1)return [];
    return statements.slice(matches[0].position+1).filter(st=>ts.isExpressionStatement(st)||ts.isReturnStatement(st))
      .flatMap(st=>responseUses(st,matches[0].name)).slice(0,30);
  }
  function impactSyntax(n,row){
    const pos=line(n.getStart(sf));
    if(ts.isVariableDeclaration(n)&&ts.isIdentifier(n.name)&&row.name==='<module>'&&
       n.parent.parent?.parent===sf&&(n.parent.flags&ts.NodeFlags.Const)&&!helperWrites.has(n.name.text)&&n.initializer&&fieldKey(n.name)){
      const value=n.initializer;
      const kind=ts.isObjectLiteralExpression(value)||ts.isArrayLiteralExpression(value)?'state':
        ts.isLiteralExpression(value)||[ts.SyntaxKind.TrueKeyword,ts.SyntaxKind.FalseKeyword,ts.SyntaxKind.NullKeyword].includes(value.kind)?'configuration':null;
      if(kind)impact(row,'module_bindings',{name:n.name.text,kind,line:pos,end_line:line(Math.max(n.getStart(sf),n.end-1)),
        exported:has(n.parent.parent,ts.SyntaxKind.ExportKeyword),signature_hash:hash(value.getText(sf)),
        fields:ts.isObjectLiteralExpression(value)&&value.properties.every(p=>ts.isPropertyAssignment(p)&&fieldKey(p.name))?
          value.properties.map(p=>({name:fieldKey(p.name),signature_hash:hash(p.initializer.getText(sf))})).slice(0,200):null});
    }
    if(ts.isIdentifier(n)){
      if((ts.isPropertyAccessExpression(n.parent)&&n.parent.name===n)||(ts.isPropertyAssignment(n.parent)&&n.parent.name===n)||
         ((ts.isVariableDeclaration(n.parent)||ts.isParameter(n.parent)||ts.isFunctionDeclaration(n.parent))&&n.parent.name===n)||
         ts.isImportSpecifier(n.parent)||ts.isImportClause(n.parent)||ts.isNamespaceImport(n.parent))return;
      const name=fieldKey(n);
      if(name)impact(row,'name_reads',{name,line:pos});
    }
    if(ts.isPropertyAccessExpression(n)||ts.isElementAccessExpression(n)){
      const base=safeName(n.expression),key=ts.isPropertyAccessExpression(n)?fieldKey(n.name):
        (n.argumentExpression&&ts.isStringLiteralLike(n.argumentExpression)?fieldKey(n.argumentExpression):null);
      const parent=n.parent;
      const write=ts.isBinaryExpression(parent)&&parent.left===n&&parent.operatorToken.kind>=ts.SyntaxKind.FirstAssignment&&parent.operatorToken.kind<=ts.SyntaxKind.LastAssignment;
      if(base&&key)impact(row,'field_uses',{base,field:key,line:pos,mode:write?'write':'read',
          write_hash:write?hash(parent.getText(sf)):null});
    }
    if(ts.isCallExpression(n)){
      const name=safeName(n.expression);
      if(name)impact(row,'call_arguments',{name,line:pos,args:n.arguments.slice(0,30).map(arg=>exprNames(arg))});
      const http=httpLiteral(n);
      if(http?.record){
        let payload=[];
        if(['fetch','window.fetch','globalThis.fetch'].includes(name)&&n.arguments[1]&&ts.isObjectLiteralExpression(n.arguments[1])){
          const body=n.arguments[1].properties.find(p=>ts.isPropertyAssignment(p)&&fieldKey(p.name)==='body');
          if(body)payload=jsonFields(body.initializer);
        }else if(/^axios\.(post|put|patch)$/.test(name||''))payload=jsonFields(n.arguments[1]);
        payload=payload.map(x=>({...x,location:'body'}));
        const url=n.arguments[0],query=[];
        const keyBefore=value=>{
          const match=value.match(/[?&]([A-Za-z_$][A-Za-z0-9_$-]{0,79})=$/);
          return match&&fieldKey({kind:ts.SyntaxKind.Identifier,text:match[1]});
        };
        if(url&&ts.isTemplateExpression(url)){
          let literalPart=url.head.text;
          for(const span of url.templateSpans){
            const key=keyBefore(literalPart);
            if(key)query.push({field:key,inputs:exprNames(span.expression),location:'query'});
            literalPart=span.literal.text;
          }
        }else if(url&&ts.isBinaryExpression(url)&&url.operatorToken.kind===ts.SyntaxKind.PlusToken){
          const key=literal(url.left)!==null?keyBefore(literal(url.left)):null;
          if(key)query.push({field:key,inputs:exprNames(url.right),location:'query'});
        }
        payload.push(...query);
        if(payload.length)impact(row,'request_fields',{method:http.record.method,path:http.record.path,line:pos,fields:payload});
        if(['fetch','window.fetch','globalThis.fetch'].includes(name)){
          const response=fetchResponseUses(n);
          if(response.length)impact(row,'response_fields',{method:http.record.method,path:http.record.path,line:pos,fields:response});
        }
      }
    }
  }

  function bindLocal(row,name){
    if(!name||row.name==='<module>')return;
    if(ts.isIdentifier(name)){
      const h=hints(row);
      if(h.local_names.length<200&&!h.local_names.includes(name.text))h.local_names.push(name.text);
      else if(h.local_names.length>=200)h.scope_unknown=true;
    }else if(ts.isObjectBindingPattern(name)||ts.isArrayBindingPattern(name)){
      for(const e of name.elements)if(ts.isBindingElement(e))bindLocal(row,e.name);
    }
  }
  const scopeConsts=new Map();
  function markResult(root,row,field=null,seen=new Set(),depth=0){
    if(!root||depth>10||seen.size>200)return;
    if(seen.has(root))return;
    seen.add(root);
    const h=hints(row);
    if(ts.isCallExpression(root)){
      const name=nameOf(root.expression);
      if(name&&h.result_calls.length<100)h.result_calls.push({name,line:line(root.getStart(sf)),field});
    }
    if(ts.isObjectLiteralExpression(root)){
      for(const item of root.properties){
        if(ts.isPropertyAssignment(item)){
          const key=fieldKey(item.name);
          if(key&&h.fields.length<60&&!h.fields.includes(key))h.fields.push(key);
          markResult(item.initializer,row,key||field,seen,depth+1);
        }else if(ts.isShorthandPropertyAssignment(item)){
          const key=fieldKey(item.name);
          if(key&&h.fields.length<60&&!h.fields.includes(key))h.fields.push(key);
          markResult(item.name,row,key||field,seen,depth+1);
        }
      }
      return;
    }
    if(ts.isIdentifier(root)){
      const values=scopeConsts.get(row)||new Map(),entry=values.get(root.text);
      if(entry&&entry!==false)markResult(entry,row,field,seen,depth+1);
      return;
    }
    if(ts.isArrowFunction(root)||ts.isFunctionExpression(root)||ts.isFunctionDeclaration(root))return;
    ts.forEachChild(root,child=>markResult(child,row,field,seen,depth+1));
  }
  function syntax(n,row){
    if(ts.isVariableDeclaration(n))bindLocal(row,n.name);
    if(ts.isVariableDeclaration(n)&&ts.isIdentifier(n.name)&&(n.parent.flags&ts.NodeFlags.Const)&&n.initializer){
      const values=scopeConsts.get(row)||new Map();
      values.set(n.name.text,values.has(n.name.text)?false:n.initializer);scopeConsts.set(row,values);
    }
    if(ts.isReturnStatement(n)&&n.expression)markResult(n.expression,row);
    if(ts.isIfStatement(n)||ts.isConditionalExpression(n)||ts.isThrowStatement(n))hints(row).guard=true;
    if(ts.isBinaryExpression(n)){
      const op=n.operatorToken.kind;
      if([ts.SyntaxKind.EqualsEqualsToken,ts.SyntaxKind.EqualsEqualsEqualsToken,ts.SyntaxKind.ExclamationEqualsToken,
          ts.SyntaxKind.ExclamationEqualsEqualsToken,ts.SyntaxKind.LessThanToken,ts.SyntaxKind.GreaterThanToken,
          ts.SyntaxKind.LessThanEqualsToken,ts.SyntaxKind.GreaterThanEqualsToken].includes(op))hints(row).guard=true;
      if([ts.SyntaxKind.PlusToken,ts.SyntaxKind.MinusToken,ts.SyntaxKind.AsteriskToken,
          ts.SyntaxKind.SlashToken,ts.SyntaxKind.PercentToken].includes(op))hints(row).calculation=true;
      if(op>=ts.SyntaxKind.FirstAssignment&&op<=ts.SyntaxKind.LastAssignment&&
         (ts.isPropertyAccessExpression(n.left)||ts.isElementAccessExpression(n.left)))hints(row).mutation=true;
    }
  }
  function visit(n,current,prefix) {
    if(--remainingNodes < 0) { warn('语法节点预算超限'); return; }
    if (ts.isImportDeclaration(n) && ts.isStringLiteralLike(n.moduleSpecifier)) {
      const spec=n.moduleSpecifier.text, c=n.importClause;
      if(c&&!c.isTypeOnly) {
        if(c.name) imports.push({local:c.name.text,imported:'default',spec,line:line(n.getStart(sf))});
        if(c.namedBindings && ts.isNamespaceImport(c.namedBindings)) imports.push({local:c.namedBindings.name.text,imported:'*',spec,line:line(n.getStart(sf))});
        if(c.namedBindings && ts.isNamedImports(c.namedBindings)) for(const e of c.namedBindings.elements)
          if(!e.isTypeOnly)imports.push({local:e.name.text,imported:(e.propertyName||e.name).text,spec,line:line(n.getStart(sf))});
      }
    }
    if(ts.isExportDeclaration(n)&&!n.isTypeOnly) {
      if(n.exportClause&&ts.isNamedExports(n.exportClause)){
        for(const e of n.exportClause.elements){
          if(e.isTypeOnly)continue;
          if(!n.moduleSpecifier)explicitExports.push({local:(e.propertyName||e.name).text,as:e.name.text});
          else if(ts.isStringLiteralLike(n.moduleSpecifier)&&n.moduleSpecifier.text.startsWith('.')&&reexports.length<200)
            reexports.push({imported:(e.propertyName||e.name).text,exported:e.name.text,spec:n.moduleSpecifier.text,line:line(n.getStart(sf))});
          else warn('无法解析重复导出链');
        }
      }else if(n.moduleSpecifier)warn('动态或通配重导出未解析');
    }
    if(ts.isExportAssignment(n) && ts.isIdentifier(n.expression)) explicitExports.push({local:n.expression.text,as:'default'});
    if (ts.isClassDeclaration(n) || ts.isClassExpression(n)) {
      if(ts.isClassDeclaration(n)&&n.name)bindLocal(current,n.name);
      const c=n.name ? n.name.text : 'class@'+line(n.getStart(sf));
      ts.forEachChild(n,x=>visit(x,current,prefix+c+'.')); return;
    }
    const isFn=ts.isFunctionDeclaration(n)||ts.isFunctionExpression(n)||ts.isArrowFunction(n)||ts.isMethodDeclaration(n)||
      ts.isGetAccessorDeclaration(n)||ts.isSetAccessorDeclaration(n)||ts.isConstructorDeclaration(n);
    if(isFn && n.body) {
      if(ts.isFunctionDeclaration(n)&&n.name)bindLocal(current,n.name);
      if(--remainingSymbols < 0) { warn('符号预算超限'); return; }
      let local=n.name&&n.name.getText(sf);
      if((ts.isArrowFunction(n)||ts.isFunctionExpression(n)) && n.parent && (ts.isVariableDeclaration(n.parent)||ts.isPropertyAssignment(n.parent))) local=n.parent.name.getText(sf);
      if(ts.isConstructorDeclaration(n)) local='constructor';
      if(!local) local='callback@'+line(n.getStart(sf));
      let startNode=n, exportNode=n;
      if(n.parent && ts.isVariableDeclaration(n.parent)) {
        startNode=n.parent; exportNode=n.parent.parent && n.parent.parent.parent || n;
      }
      const row={name:prefix+local,local_name:local,start:line(startNode.getStart(sf)),end:line(Math.max(startNode.getStart(sf),n.end-1)),
        calls:[],targets:[],exported:[],parent:current.name};
      if(has(exportNode,ts.SyntaxKind.ExportKeyword)) row.exported.push(has(exportNode,ts.SyntaxKind.DefaultKeyword)?'default':local);
      rows.push(row);
      for(const arg of n.parameters||[]){
        bindLocal(row,arg.name);
        if(ts.isIdentifier(arg.name)&&fieldKey(arg.name)&&!arg.dotDotDotToken)
          impact(row,'parameters',{name:arg.name.text,line:line(arg.getStart(sf)),signature_hash:hash(arg.getText(sf))});
        else hints(row).parameters_unknown=true;
      }
      if(ts.isArrowFunction(n)&&!ts.isBlock(n.body))markResult(n.body,row);
      if(ts.isArrowFunction(n)&&!ts.isBlock(n.body)&&ts.isCallExpression(n.body))hints(row).pass_through=true;
      if(ts.isBlock(n.body)&&n.body.statements.length===1&&ts.isReturnStatement(n.body.statements[0])&&
         n.body.statements[0].expression&&ts.isCallExpression(n.body.statements[0].expression))hints(row).pass_through=true;
      visit(n.body,row,prefix+local+'.'); return;
    }
    syntax(n,current);
    impactSyntax(n,current);
    if(ts.isCallExpression(n)&&ts.isPropertyAccessExpression(n.expression)&&
       n.expression.name.text==='addEventListener'&&n.arguments.length>=2&&n.arguments.length<=3)
      actionBinding(n.expression.expression,literal(n.arguments[0]),n.arguments[1],n,current);
    if(ts.isBinaryExpression(n)&&n.operatorToken.kind===ts.SyntaxKind.EqualsToken&&
       ts.isPropertyAccessExpression(n.left)&&['onclick','onsubmit','onchange','oninput'].includes(n.left.name.text))
      actionBinding(n.left.expression,n.left.name.text.slice(2),n.right,n,current);
    if(ts.isCallExpression(n) || ts.isNewExpression(n)) {
      const fn=nameOf(n.expression);
      if(fn) {
        if(--remainingCalls >= 0) current.calls.push({name:fn,line:line(n.getStart(sf))});
        else warn('调用边预算超限');
      } else current.dynamic=true;
      pushTarget(current,target(n));
      const http=httpLiteral(n);
      if(http){
        if(http.record && remainingRequests>0){remainingRequests--; (current.request_literals??=[]).push(http.record);}
        else {current.request_dynamic=true;if(http.record)warn('静态请求字面量预算超限');}
      }
    }
    if(ts.isIdentifier(n)||ts.isPropertyAccessExpression(n)) {
      const key=nameOf(n); if(key && aliases.has(key)) pushTarget(current,aliases.get(key));
    }
    if(ts.isElementAccessExpression(n)&&!literal(n.argumentExpression)) current.dynamic=true;
    ts.forEachChild(n,x=>visit(x,current,prefix));
  }
  visit(sf,rows[0],'');
  for(const e of explicitExports) for(const row of rows) if(row.name===e.local) row.exported.push(e.as);
  hints(rows[0]).impact_imports=imports.filter(i=>i.spec?.startsWith('.')).slice(0,200);
  for(const row of rows)for(const binding of (row.syntax_hints?.module_bindings||[]))
    if(explicitExports.some(e=>e.local===binding.name&&e.as===binding.name))binding.exported=true;
  if(sf.parseDiagnostics.length) warnings.push('TypeScript parser reported syntax errors（语法错误）');
  if(ambiguous.size) warnings.push('DOM 别名存在歧义，已省略');
  if(imports.length>1200) warn('导入绑定预算超限');
  // Express candidates use only module-level syntax and explicit framework
  // imports. Imported application code is never required or executed.
  const ex={containers:[],imports:[],exports:[],mounts:[],routes:[],unknown:false};
  const exAliases=new Map(), bindCount=new Map();
  const count=k=>{if(k)bindCount.set(k,(bindCount.get(k)||0)+1);};
  const requireOf=n=>!bindCount.has('require') && n && ts.isCallExpression(n) && nameOf(n.expression)==='require' &&
    n.arguments.length===1 ? literal(n.arguments[0]) : null;
  const decls=sf.statements.flatMap(s=>ts.isVariableStatement(s)?Array.from(s.declarationList.declarations):[]);
  for(const d of decls) {
    if(ts.isIdentifier(d.name)) count(d.name.text);
    else if(ts.isObjectBindingPattern(d.name)) for(const e of d.name.elements) if(ts.isIdentifier(e.name)) count(e.name.text);
  }
  for(const s of sf.statements) {
    if((ts.isFunctionDeclaration(s)||ts.isClassDeclaration(s))&&s.name)count(s.name.text);
    if(ts.isImportDeclaration(s)&&s.importClause) {
      const c=s.importClause;
      if(c.name)count(c.name.text);
      if(c.namedBindings&&ts.isNamespaceImport(c.namedBindings)) count(c.namedBindings.name.text);
      if(c.namedBindings&&ts.isNamedImports(c.namedBindings))for(const e of c.namedBindings.elements)count(e.name.text);
    }
  }
  const bindImport=(local, spec, imported, pos)=>{
    if(bindCount.get(local)!==1)return;
    if(spec==='express'){
      if(imported==='default')exAliases.set(local,'express');
      if(imported==='*')exAliases.set(local,'express_namespace');
      if(imported==='Router')exAliases.set(local,'router');
    }else if(typeof spec==='string'&&spec.startsWith('.')){
      ex.imports.push({local,spec,imported,line:line(pos)});
    }
  };
  for(const s of sf.statements) {
    if(ts.isImportDeclaration(s)&&s.importClause&&!s.importClause.isTypeOnly) {
      const spec=literal(s.moduleSpecifier),c=s.importClause;
      if(c.name)bindImport(c.name.text,spec,'default',s.getStart(sf));
      if(c.namedBindings&&ts.isNamespaceImport(c.namedBindings))bindImport(c.namedBindings.name.text,spec,'*',s.getStart(sf));
      if(c.namedBindings&&ts.isNamedImports(c.namedBindings))for(const e of c.namedBindings.elements)
        if(!e.isTypeOnly)bindImport(e.name.text,spec,(e.propertyName||e.name).text,s.getStart(sf));
    }
  }
  for(const d of decls) {
    if(!(d.parent.flags&ts.NodeFlags.Const))continue;
    const init=d.initializer, spec=requireOf(init);
    if(spec&&ts.isIdentifier(d.name))bindImport(d.name.text,spec,spec==='express'?'default':'cjs',d.getStart(sf));
    if(spec&&ts.isObjectBindingPattern(d.name))for(const e of d.name.elements)
      if(ts.isIdentifier(e.name)&&!e.dotDotDotToken&&!e.initializer)
        bindImport(e.name.text,spec,e.propertyName?.text||e.name.text,d.getStart(sf));
  }
  const pushHint=(key,item)=>{
    if(remainingRouteHints<=0){ex.unknown=true;warn('Express 静态路由元数据达到预算');return;}
    remainingRouteHints--;
    ex[key].push(item);
  };
  for(const d of decls) {
    if(!ts.isIdentifier(d.name)||!d.initializer||!ts.isCallExpression(d.initializer))continue;
    const local=d.name.text, name=nameOf(d.initializer.expression)||'', alias=exAliases.get(name);
    const kind=alias==='express'?'Express':
      alias==='router'||(name.endsWith('.Router')&&['express','express_namespace'].includes(exAliases.get(name.slice(0,-7))))?'ExpressRouter':null;
    if(!kind)continue;
    if(!(d.parent.flags&ts.NodeFlags.Const)||bindCount.get(local)!==1){ex.unknown=true;continue;}
    pushHint('containers',{name:local,kind});
    const statement=d.parent.parent;
    if(has(statement,ts.SyntaxKind.ExportKeyword))pushHint('exports',{local,exported:local});
  }
  for(const e of explicitExports)pushHint('exports',{local:e.local,exported:e.as});
  // Include named handler exports for module-to-module route declarations.
  for(const row of rows) if(row.parent==='<module>'&&row.name===row.local_name)
    for(const name of row.exported)pushHint('exports',{local:row.name,exported:name});
  const exKnown=new Set(ex.containers.map(x=>x.name));
  for(const s of sf.statements) {
    if(!ts.isExpressionStatement(s))continue;
    const expr=s.expression;
    if(ts.isBinaryExpression(expr)&&expr.operatorToken.kind===ts.SyntaxKind.EqualsToken){
      const left=nameOf(expr.left)||'',right=nameOf(expr.right);
      if(right&&left==='module.exports')pushHint('exports',{local:right,exported:'cjs'});
      const named=left.match(/^(?:module\.)?exports\.([A-Za-z_$][A-Za-z0-9_$]*)$/);
      if(right&&named)pushHint('exports',{local:right,exported:named[1]});
      continue;
    }
    if(!ts.isCallExpression(expr)||!ts.isPropertyAccessExpression(expr.expression))continue;
    const owner=nameOf(expr.expression.expression), op=expr.expression.name.text, args=expr.arguments;
    if(!exKnown.has(owner))continue;
    const pos=line(expr.getStart(sf));
    if(op==='use'){
      if(args.length===1||args.length===2){
        const child=nameOf(args[args.length-1]), mount=args.length===1?'':literal(args[0]);
        if(child)pushHint('mounts',{owner,child,prefix:mount,line:pos});
        else if(args.length>1)ex.unknown=true;
      }else ex.unknown=true;
      continue;
    }
    if(op==='route'||op==='all'){ex.unknown=true;continue;}
    if(!methods.has(op.toUpperCase())||op!==op.toLowerCase())continue;
    // Multiple middlewares are not equivalent to a unique handler.
    const path=literal(args[0]), handler=args.length===2?args[1]:null;
    if(path===null||!handler){ex.unknown=true;continue;}
    const handlerName=nameOf(handler);
    if(handlerName)pushHint('routes',{owner,method:op.toUpperCase(),path,handler:handlerName,line:pos});
    else if(ts.isArrowFunction(handler)||ts.isFunctionExpression(handler))
      pushHint('routes',{owner,method:op.toUpperCase(),path,line:pos,
        handler_start:line(handler.getStart(sf)),handler_end:line(Math.max(handler.getStart(sf),handler.end-1))});
    else ex.unknown=true;
  }
  const jsBindings={aliases:[],instances:[],classes:[],class_fields:[],reexports,local_exports:explicitExports};
  for(const d of decls){
    if(!ts.isIdentifier(d.name)||bindCount.get(d.name.text)!==1||!(d.parent.flags&ts.NodeFlags.Const)||!d.initializer)continue;
    const local=d.name.text;
    if(ts.isNewExpression(d.initializer)){
      const ctor=nameOf(d.initializer.expression);
      if(ctor)jsBindings.instances.push({local,ctor,line:line(d.getStart(sf))});
    }else{
      const alias=nameOf(d.initializer);
      if(alias)jsBindings.aliases.push({local,alias,line:line(d.getStart(sf))});
    }
  }
  for(const c of sf.statements){
    if(!ts.isClassDeclaration(c)||!c.name||bindCount.get(c.name.text)!==1)continue;
    const cname=c.name.text;
    const exported=has(c,ts.SyntaxKind.ExportKeyword)?[has(c,ts.SyntaxKind.DefaultKeyword)?'default':cname]:[];
    for(const e of explicitExports)if(e.local===cname)exported.push(e.as);
    for(const e of ex.exports)if(e.local===cname)exported.push(e.exported);
    jsBindings.classes.push({name:cname,exported,line:line(c.getStart(sf))});
    const fieldWrites=new Map(),constructs=new Map();
    let dynamicWrite=false;
    const incr=k=>fieldWrites.set(k,(fieldWrites.get(k)||0)+1);
    function walkWrites(n){
      if(ts.isBinaryExpression(n)&&ts.isPropertyAccessExpression(n.left)&&
         n.left.expression.kind===ts.SyntaxKind.ThisKeyword&&n.operatorToken.kind>=ts.SyntaxKind.FirstAssignment&&
         n.operatorToken.kind<=ts.SyntaxKind.LastAssignment)incr(n.left.name.text);
      if(ts.isBinaryExpression(n)&&ts.isElementAccessExpression(n.left)&&n.left.expression.kind===ts.SyntaxKind.ThisKeyword&&
         n.operatorToken.kind>=ts.SyntaxKind.FirstAssignment&&n.operatorToken.kind<=ts.SyntaxKind.LastAssignment)dynamicWrite=true;
      if(ts.isCallExpression(n)&&['Object.assign','Reflect.set','Object.defineProperty'].includes(nameOf(n.expression))&&
         n.arguments[0]?.kind===ts.SyntaxKind.ThisKeyword)dynamicWrite=true;
      ts.forEachChild(n,walkWrites);
    }
    walkWrites(c);
    if(dynamicWrite){warn('动态实例属性写入，未猜测接收者');continue;}
    for(const member of c.members){
      if(ts.isPropertyDeclaration(member)&&ts.isIdentifier(member.name)&&member.initializer&&ts.isNewExpression(member.initializer)){
        const ctor=nameOf(member.initializer.expression);
        incr(member.name.text);if(ctor)constructs.set(member.name.text,{ctor,line:line(member.getStart(sf))});
      }
      if(!ts.isConstructorDeclaration(member)||!member.body)continue;
      for(const stmt of member.body.statements){
        if(!ts.isExpressionStatement(stmt)||!ts.isBinaryExpression(stmt.expression))continue;
        const expr=stmt.expression;
        if(expr.operatorToken.kind!==ts.SyntaxKind.EqualsToken||!ts.isPropertyAccessExpression(expr.left)||
           expr.left.expression.kind!==ts.SyntaxKind.ThisKeyword||!ts.isNewExpression(expr.right))continue;
        const ctor=nameOf(expr.right.expression);
        if(ctor)constructs.set(expr.left.name.text,{ctor,line:line(stmt.getStart(sf))});
      }
    }
    for(const [field,hint] of constructs)if(fieldWrites.get(field)===1)
      jsBindings.class_fields.push({class_name:cname,field,...hint});
  }
  for(const key of ['aliases','instances','classes','class_fields','reexports','local_exports']){
    if(jsBindings[key].length>200){jsBindings[key]=jsBindings[key].slice(0,200);warn('JS 接收者/别名索引达到预算');}
  }
  if(ex.imports.length>240) {ex.imports=ex.imports.slice(0,240);ex.unknown=true;}
  result.push({key:input.key,symbols:rows,imports:imports.slice(0,1200),warnings,express:ex,actions,js_bindings:jsBindings});
}
process.stdout.write(JSON.stringify(result));
