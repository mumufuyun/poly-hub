import {html, icon} from "./markup";
import {jobStates,promptText,type ForkLink,type Session} from "./model";

// Only names on the visible dashboard are eligible, including user aliases.
const titles=new Map<string,string>();
export function indexSessions(sessions:Session[]){
  titles.clear();
  for(const s of sessions){
    titles.set(s.key,s.title);
    if(s.source_fork_job)titles.set("job/"+s.source_fork_job,s.title);
  }
}
export function sessionTitle(key:string){return titles.get(key)}

export function forkLink(link:ForkLink, prompt="") {
  const state=link.fork_status;
  const label=state && state!=="done" ? jobStates[state] : "";
  const name=sessionTitle("job/"+link.fork_job_id)||promptText(prompt).trim().slice(0,96)||"查看执行记录";
  return html`<button class="fork-link" data-action="view-fork" data-id="${link.fork_job_id}" title="${name}">
    <span class="clip">${name}</span>${label&&html`<small>${label}</small>`}${icon("right",13)}</button>`;
}

// Group only visible siblings. A pin, moved child or search hit must remain
// accessible even when the original session is absent from the current page.
export function forkTree(rows:Session[]) {
  const byKey=new Map(rows.map(s=>[s.key,s]));
  const children=new Map<string,Session[]>();
  const roots=new Set<Session>();
  for(const row of rows){
    let root=row;
    const seen=new Set<string>();
    while(root.fork_parent && !root.pinned){
      const parent=byKey.get(root.fork_parent);
      if(!parent || parent.project_id!==row.project_id || seen.has(parent.key) || parent===root)break;
      seen.add(root.key);
      root=parent;
    }
    if(root===row || seen.has(root.fork_parent||"")){
      roots.add(row);
      continue;
    }
    roots.add(root);
    const key=row.fork_parent!;
    if(!children.has(key))children.set(key,[]);
    children.get(key)!.push(row);
  }
  return {roots:[...roots],children};
}
