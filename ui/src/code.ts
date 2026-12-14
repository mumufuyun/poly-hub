import {html, type Fragment} from "./html";

// A small presentation pass for the common fenced snippets in replies.
// All characters come from the original code. No HTML highlighter, network
// language lookup, generated line numbers or executable preview.
const keywords={
  script:"abstract as async await break case catch class const continue default delete do else enum export extends finally for from function if implements import in instanceof interface keyof let new of private public readonly return static switch throw try type typeof var void while yield",
  python:"as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal pass raise return try while with yield",
  shell:"if then else elif fi do done for until case esac while function in return export source set local exit",
  sql:"select distinct from inner left right outer full join on as where case when then else end count sum avg group by order desc asc and or having limit offset union all insert update delete create into values with over partition between in is not like exists",
  json:""
};
type Language=keyof typeof keywords;
const vocabulary=new Map(Object.entries(keywords).map(([k,v])=>[k,new Set(v.split(" "))]));

function language(name:string):Language|undefined{
  if(/^(?:js|javascript|jsx|ts|typescript|tsx|mjs|cjs)$/.test(name))return "script";
  if(/^(?:python3?|py)$/.test(name))return "python";
  if(/^(?:bash|shell|sh|zsh)$/.test(name))return "shell";
  if(/^(?:json|jsonc|jsonl)$/.test(name))return "json";
  if(/^(?:sql|postgresql|mysql)$/.test(name))return "sql";
}

export function colorCode(source:string,name:string){
  const kind=language(name.toLowerCase());
  if(!kind||source.length>24000)return source;
  const words=vocabulary.get(kind)!;
  const parts:(Fragment|string)[]=[];
  const scanner=/"(?:\\[^\n]|[^"\\\n])*"?|'(?:\\[^\n]|[^'\\\n])*'?|`(?:\\[^\n]|[^`\\\n])*`?|\/\/|\/\*|#|--|\$[A-Za-z_]\w*|\b[A-Za-z_]\w*|\b\d+(?:\.\d+)?\b/g;
  let start=0;
  for(let m;(m=scanner.exec(source));){
    const word=m[0];
    let style="";
    if(word==="#"&&(kind==="python"||kind==="shell"&&(m.index===0||/\s/.test(source[m.index-1])))||
       word==="//"&&(kind==="script"||kind==="json")||word==="--"&&kind==="sql"){
      const end=source.indexOf("\n",m.index);
      scanner.lastIndex=end===-1?source.length:end;
      style="comment";
    }else if(word==="/*"&&(kind==="script"||kind==="sql"||kind==="json")){
      const end=source.indexOf("*/",m.index+2);
      scanner.lastIndex=end===-1?source.length:end+2;
      style="comment";
    }else if(/^['"`]/.test(word))style=kind==="json"&&/^\s*:/.test(source.slice(scanner.lastIndex,scanner.lastIndex+18))?"key":"string";
    else if(words.has(kind==="sql"?word.toLowerCase():word))style="keyword";
    else if(/^\d|^(?:null|true|false|none|undefined)$/i.test(word))style="constant";
    else if(kind==="shell"&&word.startsWith("$"))style="key";
    else if(kind==="script"||kind==="python"){
      if(source[scanner.lastIndex]==="("&&/^\w/.test(word))style="call";
      else if(/^[A-Z]/.test(word)||kind==="script"&&/^(?:string|number|boolean|unknown|never|any)$/.test(word))style="key";
    }
    if(!style)continue;
    if(parts.length>1600)return source;
    parts.push(source.slice(start,m.index),html`<span class="tok-${style}">${source.slice(m.index,scanner.lastIndex)}</span>`);
    start=scanner.lastIndex;
  }
  parts.push(source.slice(start));
  return parts;
}
