// One tracker per pass. Both fence lines and their contents are literal.
export function codeFences(){
  let fence="";
  return (line:string)=>{
    const marker=line.match(/^\s*(`{3,}|~{3,})/)?.[1];
    if(!marker)return !!fence;
    if(!fence)fence=marker;
    else if(marker.startsWith(fence)&&line.trim()===marker)fence="";
    return true;
  };
}

// Presentation only. Keep transcript offsets, stored messages and model inputs intact.
export function displayText(source:string){
  let text=source.replace(/\r\n?/g,"\n")
    .replace(/\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]/g,"")
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]/g,"");
  const reply=text.trim().match(/^<send_user_message_question_reply>([\s\S]*)<\/send_user_message_question_reply>$/);
  if(reply){
    try{
      const rows=JSON.parse(reply[1]);
      if(Array.isArray(rows)&&rows.length&&rows.every(r=>typeof r?.answer==="string"))
        return rows.map(r=>r.answer).join("\n");
    }catch{/* Preserve unrecognized user content. */}
  }
  // A scheduled instruction or a user-edited block can occupy a whole turn.
  // Partial, unknown and quoted envelopes remain ordinary text.
  const request=text.trim().match(/^<heartbeat>\s*<automation_id>[^<]*<\/automation_id>\s*<current_time_iso>[^<]*<\/current_time_iso>\s*<instructions>([\s\S]*?)<\/instructions>\s*<\/heartbeat>$/);
  const edit=text.trim().match(/^<external_codex_apps_writing_block_edits>([\s\S]*?)<\/external_codex_apps_writing_block_edits>$/);
  const body=(request||edit)?.[1].trim();
  if(body&&!/<\/?(?:external_codex_apps_writing_block_edits|heartbeat)>/.test(body))text=body;
  if(/^\s*<external_codex_apps_open_page>[^<]*<\/external_codex_apps_open_page>\s*$/.test(text))return "";
  if(!/[<\ue200\ue000]|::/.test(text))return text;
  if(text.includes("<heartbeat>")||text.includes("<oai-mem-citation>"))text=receipts(text);
  const inCode=codeFences();
  let writing=false;
  return text.split("\n").map(line=>{
    if(inCode(line))return line;
    if(/^\s*:::writing\{[^}]*\}\s*$/.test(line)){writing=true;return ""}
    if(writing&&/^\s*:::\s*$/.test(line)){writing=false;return ""}
    if(/^\s*::(?:browser-complete|set_thread_archived)\{.*\}\s*$/.test(line))return "";
    return line.replace(/`[^`]*`|<truncated\s+[\d,]+\s+bytes?>|<agent-embed\s+src=["']([^"']+)["'][^>]*>|<\/agent-embed>|\ue200([a-z_]+)\ue202([^\ue201]*)\ue201/gi,
      (raw,src,kind,details)=>{
        if(raw.startsWith("`"))return raw;
        if(src)return "[查看附件](<"+src+">)";
        if(raw.startsWith("<truncated"))return "\n\n〔原始记录在此截断〕\n\n";
        if(kind==="entity"){
          try{const parts=JSON.parse(details);if(Array.isArray(parts)&&typeof parts[1]==="string")return parts[1]}catch{}
        }
        return "";
      });
  }).join("\n");
}

// Only whole receipt blocks outside code count. Scan each block once, so a
// long series of incomplete markers cannot repeatedly scan the rest of a log.
function receipts(text:string){
  const lines=text.split("\n"), kept:string[]=[];
  const inCode=codeFences();
  for(let i=0;i<lines.length;i++){
    const line=lines[i];
    const tag=!inCode(line)&&line.match(/^<(heartbeat|oai-mem-citation)>/)?.[1];
    if(!tag){kept.push(line);continue}
    const close="</"+tag+">";
    let end=i;
    while(end<lines.length&&!lines[end].includes(close)&&!lines[end+1]?.startsWith("<"+tag+">"))end++;
    if(!lines[end]?.trimEnd().endsWith(close)){kept.push(line);continue}
    const raw=lines.slice(i,end+1).join("\n").trimEnd();
    if(tag==="heartbeat"){
      const match=raw.match(/^<heartbeat>\s*<automation_id>[^<]*<\/automation_id>\s*<decision>[^<]*<\/decision>\s*<message>([\s\S]*?)<\/message>\s*<\/heartbeat>$/);
      if(!match){kept.push(line);continue}
      kept.push(match[1].trim()||"本轮暂无更新");
    }else if(!/^<oai-mem-citation>\s*<citation_entries>[^<]*<\/citation_entries>\s*<rollout_ids>[^<]*<\/rollout_ids>\s*<\/oai-mem-citation>$/.test(raw)){
      kept.push(line);continue;
    }
    i=end;
  }
  return kept.join("\n");
}

export type Reference={kind:"web"|"file";target:string;label:string};
function decodeName(s:string){try{return decodeURIComponent(s)}catch{return s}}
export function reference(raw:string,explicit=false):Reference|undefined{
  const target=raw.trim().replace(/\\([()])/g,"$1");
  if(!target||target.length>8192||/[\x00-\x1f\x7f\\<>\u202a-\u202e\u2066-\u2069]/.test(target))return;
  if(/^https?:\/\//i.test(target)){
    let url:URL;
    try{url=new URL(target)}catch{return}
    if(url.username||url.password||!url.hostname)return;
    const isFeishu=/(^|\.)(feishu\.cn|larksuite\.com)$/i.test(url.hostname);
    const section=url.pathname.split("/")[1];
    const titles:Record<string,string>={docx:"飞书文档",docs:"飞书文档",wiki:"飞书知识库",sheets:"飞书表格",
      base:"飞书多维表格",slides:"飞书幻灯片",file:"飞书文件",minutes:"飞书妙记"};
    const label=isFeishu&&Object.hasOwn(titles,section)?titles[section]:target.length>85?url.hostname+" ↗":target;
    return {kind:"web",target:url.href,label};
  }
  const local=/^(?:file:\/\/(?:localhost)?\/(?!\/)|\/(?!\/)|~\/|\.{1,2}\/)/i.test(target);
  if(!local&&(!explicit||/^(?:[a-z][\w+.-]*:|#|\?|\/\/)/i.test(target)||!/\.[a-z0-9]{1,12}(?:#L[\dCL-]+|:\d+(?::\d+)?)?$/i.test(target)))return;
  const tail=target.replace(/\/$/,"").split("/").at(-1)||target;
  return {kind:"file",target,label:decodeName(tail).replace(/#L(\d+).*$/i,":$1")};
}

// Read the destination without guessing the end of a filename at its first parenthesis.
export function destination(line:string,from:number){
  const start=from;
  while(line[from]===" ")from++;
  let depth=0,angle=line[from]==="<";
  for(let i=from;i<Math.min(line.length,start+8195);i++){
    const ch=line[i];
    if(ch==="\n")break;
    if(ch==="\\"){i++;continue}
    if(angle){if(ch===">")angle=false;continue}
    if(ch==="(")depth++;
    if(ch!==")")continue;
    if(depth){depth--;continue}
    const raw=line.slice(from,i).trim().replace(/\s+(?:"[^"]*"|'[^']*')$/,"").trim();
    return {raw:raw.startsWith("<")&&raw.endsWith(">")?raw.slice(1,-1):raw,end:i+1};
  }
}

export function withoutPunctuation(value:string){
  let s=value.replace(/[.,!;:?，。！；：、？“”‘’》】]+$/u,"");
  for(const [l,r] of [["(",")"],["[","]"],["{","}"]]){
    let extra=s.split(r).length-s.split(l).length;
    while(extra-->0&&s.endsWith(r))s=s.slice(0,-1);
  }
  return s;
}
