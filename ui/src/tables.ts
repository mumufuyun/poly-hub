// GFM uses a pipe as a cell separator, even inside code spans. Messages from
// local assistants sometimes omit the backslash. Protect literal pipes before
// tokenization, never touch a fenced example, and never discard excess cells.
const divider=(line:string)=>{
  if(!line.includes("|")||!line.includes("-"))return 0;
  const cells=line.trim().replace(/^\||\|$/g,"").split("|");
  return cells.every(c=>/^:?-+:?$/.test(c.trim()))?cells.length:0;
};

function row(line:string){
  if(!line.includes("`")&&!line.includes("]("))return line;
  return line.replace(/``[^`\n]+``|`[^`\n]+`|\[[^\]\n]{0,1200}\]\([^)\n]{0,8192}\)/g,
    span=>span.replace(/(?<!\\)\|/g,"\\|"));
}

export function hasColumn(line:string){
  return /(?<!\\)\|/.test(row(line));
}

export function protectTables(text:string){
  if(!text.includes("|")||!text.includes("-"))return text;
  const lines=text.split("\n");
  let fence="";
  for(let i=0;i<lines.length-1;i++){
    const marker=lines[i].match(/^ {0,3}(`{3,}|~{3,})/)?.[1];
    if(marker){
      if(!fence)fence=marker;
      else if(marker.startsWith(fence)&&lines[i].trim()===marker)fence="";
      continue;
    }
    if(fence||!lines[i].includes("|"))continue;
    const columns=divider(lines[i+1]);
    if(!columns)continue;
    const header=row(lines[i]);
    if(header.trim().replace(/^\||(?<!\\)\|$/g,"").split(/(?<!\\)\|/).length!==columns)continue;
    lines[i]=header;
    const start=i++;
    while(i+1<lines.length&&hasColumn(lines[i+1])&&!/^ {0,3}(`{3,}|~{3,})/.test(lines[i+1])){
      const raw=row(lines[++i]);
      const cells=raw.split(/(?<!\\)\|/);
      const first=cells[0].trim()?0:1;
      const last=cells.at(-1)!.trim()?cells.length:cells.length-1;
      if(last-first>columns){
        const from=first+columns-1;
        cells.splice(from,last-from,cells.slice(from,last).join("\\|"));
      }
      lines[i]=cells.join("|");
    }
    // Avoid constructing a rectangular grid of thousands of synthetic empty
    // cells for a malformed log. Its original text remains readable.
    if(columns>60||(i-start)*columns>6000){
      const plain=text.split("\n");
      lines[start]="~~~text\n"+plain[start];
      for(let j=start+1;j<=i;j++)lines[j]=plain[j];
      lines[i]+="\n~~~";
    }
  }
  return lines.join("\n");
}
