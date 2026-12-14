// Tokenize Markdown, never render the HTML returned by a Markdown library.
// Only fixed templates may create elements. Links use the same local policy on all surfaces.
import { Lexer, Marked, type MarkedToken, type Token, type Tokens } from "marked";
import { codeFences, displayText, destination, reference, withoutPunctuation, type Reference } from "./display";
import { html, type Fragment } from "./html";
import {hasColumn,protectTables} from "./tables";
import {colorCode} from "./code";

// A pasted log may contain thousands of opening ** markers and no closing
// one. Index the last possible closer once per long, masked paragraph.
const ends=new WeakMap<Lexer,{mask:string;"*":number;"_":number}>();
function hasCloser(lexer:Lexer,mask:string,start:number,marker:"*"|"_"){
  let end=ends.get(lexer);
  if(end?.mask!==mask){
    end={mask,"*":0,"_":0};
    for(let i=1;i<mask.length;i++){
      const c=mask[i];
      if((c==="*"||c==="_")&&mask[i-1]!==c&&!/\s/.test(mask[i-1]))end[c]=i;
    }
    ends.set(lexer,end);
  }
  return end[marker]>start;
}

const syntax = new Marked({
  gfm: true, breaks: true,
  tokenizer: {
    // WebKit pays for matching each regexp against the remaining paragraph,
    // even on a miss. Avoid those scans on ordinary text and line breaks.
    // In a Marked extension, false delegates and undefined skips this rule.
    space(src){return " \n\t".includes(src[0])?false:undefined},
    code(src){return src[0]===" "||src[0]==="\t"?false:undefined},
    fences(src){return " `~".includes(src[0])?false:undefined},
    heading(src){return src[0]===" "||src[0]==="#"?false:undefined},
    hr(src){return " -_*".includes(src[0])?false:undefined},
    blockquote(src){return src[0]===" "||src[0]===">"?false:undefined},
    list(src){return " *+-0123456789".includes(src[0])?false:undefined},
    // Both forms require content on the next line. An empty line ends
    // a paragraph, so a later underline cannot turn it into a heading.
    table(src){
      const i=src.indexOf("\n")+1;
      return i&&i<src.length&&" |:-".includes(src[i])?false:undefined;
    },
    lheading(src){
      const i=src.indexOf("\n")+1;
      return i&&i<src.length&&src[i]!=="\n"?false:undefined;
    },
    html(src){return src[0]===" "||src[0]==="<"?false:undefined},
    def(src){return src[0]===" "||src[0]==="["?false:undefined},
    escape(src){return src[0]==="\\"&&!/[a-z0-9\s]/i.test(src[1]||"")?false:undefined},
    tag(src){return src[0]==="<"?false:undefined},
    codespan(src){return src[0]==="`"?false:undefined},
    reflink(src){return src[0]==="["||src.startsWith("![")?false:undefined},
    br(src){
      if(src[0]==="\n"&&src[1]&&!/\s/.test(src[1]))return {type:"br",raw:"\n"};
      return src[0]==="\n"||src[0]===" "||src.startsWith("\\\n")?false:undefined;
    },
    // Bare URLs need to stop at Chinese punctuation. Local paths can also be unquoted.
    url() { return undefined; },
    autolink() { return undefined; },
    // Two ranges on a line must not become a single deletion. Keep a
    // standalone ~word~ and explicit ~~deletions~~ as normal Markdown.
    del(src,_masked,prev="") {
      if(src[0]!=="~"||(/[\p{L}\p{N}]$/u.test(prev)&&/[\p{L}\p{N}]/u.test(src[1]||"")))return undefined;
      return false;
    },
    // GFM can pair the stars in **建议：**先将**“项目”** across
    // two separate phrases. Resolve only an unambiguous CJK pair. The
    // lexer's mask already protects escapes, code spans and link targets.
    emStrong(src,masked,prev="") {
      if(src[0]!=="*"&&src[0]!=="_")return undefined;
      // A second multiplication or power in prose is not a closing marker.
      if(src[0]==="*"&&/\d$/.test(prev)&&/\d/.test(src[src[1]==="*"?2:1]||""))return undefined;
      if(src.length>2048&&!hasCloser(this.lexer,masked,masked.length-src.length,src[0]))return undefined;
      if(!src.startsWith("**")||!src[2]||/[\s*]/.test(src[2]))return false;
      const visible=masked.slice(masked.length-src.length);
      const end=visible.indexOf("*",2);
      if(end<3||visible[end+1]!=="*"||visible[end+2]==="*"||!src.startsWith("**",end))return false;
      const text=src.slice(2,end);
      if(/\s$|\n/.test(text)||!/^[\p{P}\p{S}]|[\p{P}\p{S}]$/u.test(text))return false;
      if(!/[\p{Script=Han}「」『』：，。、！？（）]/u.test(prev+text+(src[end+2]||"")))return false;
      return {type:"strong",raw:src.slice(0,end+2),text,tokens:this.lexer.inlineTokens(text)};
    },
    link(src) {
      if(src[0]!=="["&&!src.startsWith("!["))return undefined;
      const match = /^!?\[([^\]\n]{0,1200})\]\(/.exec(src);
      if (!match) return false;
      const dest = destination(src, match[0].length);
      if (!dest || !/\s/.test(dest.raw)) return false;
      return {type: "link", raw: src.slice(0, dest.end), href: dest.raw, title: null, text: match[1], tokens: []};
    },
  }
});

function link(ref: Reference, label = "") {
  const clean = label.trim().replace(/^(?:`([^`]+)`|\*\*([^*]+)\*\*)$/, "$1$2") || ref.label;
  const body = label.startsWith("**") ? html`<strong>${clean}</strong>` : clean;
  return html`<a class="reference" role="link" tabindex="0" data-reference="${ref.target}" data-kind="${ref.kind}"
    ${ref.kind==="web"&&html`href="${ref.target}" target="_blank" rel="noopener noreferrer"`} title="${ref.kind==="file"?"打开文件 · "+ref.target:ref.target}">${body}</a>`;
}

const entity:Record<string,string> = {amp:"&",lt:"<",gt:">",quot:'"',apos:"'",nbsp:"\u00a0",ndash:"–",mdash:"—"};
function decode(s:string) {
  return s.includes("&") ? s.replace(/&(amp|lt|gt|quot|apos|nbsp|ndash|mdash|#39);/g,(_,k)=>k==="#39"?"'":entity[k]) : s;
}
function prose(text:string,literal=false):(Fragment|string)[] {
  const read=literal?(s:string)=>s:decode;
  const parts:(Fragment|string)[]=[];
  const candidate=/<((?:https?:\/\/|file:\/\/|\/(?:Users|Volumes|private|tmp)\/|~\/)[^<>\n]+)>|(?:https?:\/\/|file:\/\/(?:localhost)?\/|(?<![a-zA-Z0-9_./:\-])(?:\/(?:Users|Volumes|private|tmp)\/|~\/|\.\.?\/))[^\s<>"'`*，。；！？、：（）“”‘’【】《》]+/gi;
  let last=0;
  if(text.includes("/"))for(const m of text.matchAll(candidate)){
    const raw=m[0], value=m[1]||withoutPunctuation(raw), ref=reference(value.replace(/&amp;/g,"&"));
    if(!ref)continue;
    parts.push(read(text.slice(last,m.index)),link(ref));
    last=m.index!+(m[1]?raw.length:value.length);
  }
  parts.push(read(text.slice(last)));
  return parts;
}

// No third-party extensions are registered, so tokens use only the built-in union.
function inline(tokens:Token[],depth=0,literal=false):Fragment {
  if(depth>=24)return html`${(tokens as MarkedToken[]).map(t=>t.raw)}`;
  return html`${(tokens as MarkedToken[]).map(t=>{
    if(literal&&!(["codespan","strong","link","image","text"] as string[]).includes(t.type))return t.raw;
    switch(t.type){
      case "text":return t.tokens?inline(t.tokens,depth+1,literal):prose(t.text,literal);
      case "escape":return t.text;
      case "br":return html`<br>`;
      case "em":return html`<em>${inline(t.tokens,depth+1)}</em>`;
      case "del":return html`<del>${inline(t.tokens,depth+1)}</del>`;
      case "strong":return html`<strong>${inline(t.tokens,depth+1,literal)}</strong>`;
      case "codespan":{
        const ref=/^(?:\/(?:Users|Volumes|private|tmp)\/|file:\/\/\/|~\/)[^;|<>]+\.\w{1,10}(?::\d+(?::\d+)?|#L[\dCL-]+)?$/i.test(t.text)?reference(t.text):undefined;
        return html`<code>${ref?link(ref):t.text}</code>`;
      }
      case "link": case "image":{
        // An attachment is a user-activated reference. Never fetch an image, frame or script.
        const ref=reference(t.href.replace(/&amp;/g,"&"),true);
        return ref?link(ref,decode(t.text)):t.text||t.href;
      }
      case "html":return /^<br\s*\/?>$/i.test(t.raw)?html`<br>`:t.raw;
      default:return t.raw;
    }
  })}`;
}

// Pasted logs can consist of a single, very long run of delimiters or
// whitespace. Spending a second resolving ambiguous syntax blocks typing.
// Keep that line verbatim and parse the surrounding message normally.
const largeGap=" ".repeat(1024);
function literalLine(line:string) {
  if(line.length<4096)return false;
  if(line.includes(largeGap)||/^(?: {0,3}>){32}/.test(line))return true;
  let markers=0,unclosed=0;
  for(let i=0;i<line.length;i++){
    const c=line[i];
    if((c==="_"||c==="*"||c==="~"||c==="`")&&++markers>1024)return true;
    if(c===")"&&unclosed)unclosed--;
    if(c==="("&&line[i-1]==="]"&&++unclosed>128)return true;
  }
  return false;
}

// User turns keep their line breaks and literal fences even for pasted source.
export function userText(source:string) {
  const inCode=codeFences();
  return displayText(source).split("\n").map((line,i)=>{
    let body:Fragment|string=line;
    if(!inCode(line)&&/[`*\[\/]/.test(line)&&!literalLine(line)){
      try{body=inline(Lexer.lexInline(line,syntax.defaults),0,true)}catch{/* Preserve raw text on malformed input. */}
    }
    return html`${i?"\n":""}${body}`;
  });
}

function codeBlock(t:Tokens.Code) {
  const lang=t.lang?.match(/^[a-z0-9][\w.+#-]{0,24}(?=\s|$)/i)?.[0]||"";
  const diff=/^(diff|patch)$/i.test(lang);
  const body=diff&&t.text.length<24000?t.text.split("\n").map((line,i)=>{
    const type=/^(?:@@|--- |\+\+\+ )/.test(line)?"range":line.startsWith("+")?"addition":line.startsWith("-")?"deletion":"";
    return html`${i?"\n":""}${type?html`<span class="${type}">${line}</span>`:line}`;
  }):colorCode(t.text,lang);
  const label=/^(?:plain|plaintext|text|txt)$/i.test(lang)?"":lang;
  return html`<figure class="code-block${diff?" diff":""}">${label&&html`<figcaption>${label}</figcaption>`}<pre><code>${body}</code></pre></figure>`;
}

function table(t:Tokens.Table,depth:number):Fragment {
  // A plain sentence after a table is a paragraph, even without a blank line.
  const lines=t.raw.trimEnd().split("\n");
  const end=lines.findIndex((s,i)=>i>=2&&!hasColumn(s));
  const rows=end<0?t.rows:t.rows.slice(0,end-2);
  const tail=end<0?null:blocks(syntax.lexer(lines.slice(end).join("\n")),depth+1);
  const cell=(c:Tokens.TableCell)=>{
    const align=c.align||"left";
    const content=inline(c.tokens);
    const compact=c.header?c.text.length<=8:/^[-−+¥￥$]?\d[\d,.]*(?:\s?(?:万|千|亿|%|‰|元|天|人|次|分|秒|小时|ms))?$/.test(c.text.replace(/\*\*/g,""))&&c.text.length<=14;
    const style="align-"+align+(compact?" compact":"");
    return c.header?html`<th scope="col" class="${style}">${content}</th>`:html`<td class="${style}">${content}</td>`;
  };
  return html`<div class="table-wrap"><table><thead><tr>${t.header.map(cell)}</tr></thead><tbody>${rows.map(row=>html`<tr>${row.map(cell)}</tr>`)}</tbody></table></div>${tail}`;
}

function list(t:Tokens.List,depth:number):Fragment {
  const items=t.items.map(item=>{
    const children=item.tokens.filter(token=>token.type!=="checkbox");
    const check=item.task?html`<span class="checkmark" role="img" aria-label="${item.checked?"已完成":"未完成"}" data-checked="${String(!!item.checked)}"></span>`:null;
    return html`<li${item.task&&html` class="check-item"`}>${check}${blocks(children,depth+1)}</li>`;
  });
  if(!t.ordered)return html`<ul>${items}</ul>`;
  return html`<ol${typeof t.start==="number"&&t.start!==1&&html` start="${t.start}"`}>${items}</ol>`;
}

function blocks(tokens:Token[],depth=0):Fragment[] {
  if(depth>=18)return [html`<p>${(tokens as MarkedToken[]).map(t=>t.raw)}</p>`];
  const result:Fragment[]=[];
  for(const t of tokens as MarkedToken[]){
    switch(t.type){
      case "space":break;
      case "paragraph":
        result.push(t.text==="〔原始记录在此截断〕"?html`<div class="gap-note">原始记录在此截断</div>`:html`<p>${inline(t.tokens)}</p>`);
        break;
      case "text":result.push(t.tokens?inline(t.tokens):html`${prose(t.text)}`);break;
      case "heading":{
        const body=inline(t.tokens);
        const level=Math.min(6,t.depth+1);
        result.push(html`<h3 class="h${t.depth}" aria-level="${level}">${body}</h3>`);
        break;
      }
      case "hr":result.push(html`<hr>`);break;
      case "list":result.push(list(t,depth));break;
      case "blockquote":result.push(html`<blockquote>${blocks(t.tokens,depth+1)}</blockquote>`);break;
      case "table":result.push(table(t,depth));break;
      case "code":result.push(codeBlock(t));break;
      case "html":result.push(html`<pre class="literal">${t.raw.trimEnd()}</pre>`);break;
      // A line such as "[提示]: 保存后再关闭" looks like a link definition,
      // but dropping it would lose the entire note.
      case "def":
        if(!reference(t.href,true))result.push(html`<p>${prose(t.raw.trimEnd())}</p>`);
        break;
      default:result.push(html`${t.raw}`);break;
    }
  }
  return result;
}

function boundedBlocks(text:string):Fragment[] {
  const parse=(part:string)=>blocks(syntax.lexer(protectTables(part)));
  if(text.length<4096)return parse(text);
  const inCode=codeFences();
  const parts:Fragment[]=[],lines=text.split("\n");
  let start=0;
  for(let i=0;i<lines.length;i++){
    const line=lines[i];
    if(inCode(line)||!literalLine(line))continue;
    if(start<i)parts.push(...parse(lines.slice(start,i).join("\n")));
    parts.push(html`<p class="literal">${line}</p>`);
    start=i+1;
  }
  if(!start)return parse(text);
  if(start<lines.length)parts.push(...parse(lines.slice(start).join("\n")));
  return parts;
}

export function markdown(source:string):Fragment[] {
  const text=displayText(source);
  if(/^\s*(?:<!doctype html|<html[\s>])/i.test(text))
    return [html`<details class="source-code"><summary>HTML 源码</summary><pre>${text}</pre></details>`];
  try{
    const rendered=boundedBlocks(text);
    return rendered.length||!text.trim()?rendered:[html`<p class="literal">${prose(text)}</p>`];
  }catch{
    return [html`<p class="literal">${text}</p>`];
  }
}
