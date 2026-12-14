import {byId,engineIcon,html,icon,iconButton,paint} from "./markup";
import {forkTree} from "./forks";
import {engines,relative,sessionBuckets,taxonomy,UNASSIGNED,
  type Dashboard,type Project,type Session,type TreeState} from "./model";

const states={idle:"空闲",running:"运行中",attention:"需要关注"};
function sessionRow(s:Session,selected?:string,expanded=false){
  const members=s.poly?.members.filter(m=>!/:poly-[a-f0-9]{32}$/.test(m.key))||[];
  const owner=members.find(m=>m.key===s.poly?.owner)?.engine||s.engine;
  const agents=[...new Set([owner,...members.map(m=>m.engine)])];
  const assistant=agents.map(id=>engines[id]).join(" · ");
  const state=states[s.live_state]||"";
  const label=[s.title,assistant,s.kind_badge,s.pinned&&"已置顶",s.live_state!=="idle"&&state].filter(Boolean).join("，");
  const updated=relative(s.updated,true);
  return html`<div class="session-row ${s.poly&&"poly-row"}">
    ${s.poly&&members.length>0&&html`<button class="poly-fold" data-action="poly-fold" data-id="${s.key}" aria-expanded="${String(expanded)}" aria-label="${expanded?"收起":"展开"}原生会话">${icon(expanded?"down":"right",13)}</button>`}
    <button class="session" data-action="session" data-id="${s.key}" aria-current="${String(s.key===selected)}"
      aria-label="${label}" title="${s.title}">
      <span class="session-mark" title="${assistant}" aria-hidden="true">
        ${agents.slice(0,2).map(id=>engineIcon(id,16))}
        ${s.live_state!=="idle"&&html`<i class="status ${s.live_state}" title="${s.live_detail||state}"></i>`}
      </span>
      <span class="session-title">${s.pinned&&html`<span class="pin-label" title="已置顶">${icon("pin",12)}</span>`}${s.kind_badge&&html`<span class="kind">${s.kind_badge}</span>`}${s.title}</span>
      <time datetime="${s.updated}" title="${s.updated}">${updated}</time>
    </button>
    <button class="icon-btn session-more" data-action="more-session" data-id="${s.key}" aria-label="会话操作 · ${s.title}"
      aria-controls="session-options" aria-expanded="false" title="会话操作">${icon("dots",16)}</button>
  </div>${expanded&&members.length>0&&html`<div class="poly-children">${members.map(m=>html`<button data-action="poly-native" data-id="${m.key}" data-root="${s.key}" title="${m.label}" aria-current="${String("native/"+m.key===selected)}">${engineIcon(m.engine,14)}<span class="clip">${engines[m.engine]}${members.filter(x=>x.engine===m.engine).length>1?" · "+m.label:""}</span></button>`)}</div>`}`;
}

function sessionRows(id: string, sessions: Session[], state: TreeState, selected?: string) {
  const expanded = state.expandedSessions.has(id);
  const history = !state.activeOnly || state.history.has(id);
  const recent=(s:Session)=>s.is_active || s.pinned || !state.activeOnly;
  const {roots,children}=forkTree(history?sessions:sessions.filter(recent));
  const hasRecent=(s:Session):boolean=>!!recent(s) || !!children.get(s.key)?.some(hasRecent);
  const active=roots.filter(hasRecent);
  // An older child may nest under an active parent when history is expanded.
  // Count actual hidden rows so that the collapse control stays available.
  const olderCount=sessions.filter(s=>!recent(s)).length;
  const older=history?roots.filter(s=>!hasRecent(s)):[];
  function row(s:Session):ReturnType<typeof html>{
    const forks=children.get(s.key);
    const main=sessionRow(s,selected,state.polyOpen?.has(s.key));
    if(!forks)return main;
    return html`${main}<div class="fork-children" role="group" aria-label="${s.title} 的分支">
        ${forks.map(child=>html`<div class="fork-child">${row(child)}</div>`)}
      </div>`;
  }
  const rows = (items: Session[]) => items.map(row);
  return html`<div class="sessions">
    ${!sessions.length && html`<p class="none">暂无会话</p>`}
    ${rows(expanded ? active : active.slice(0, 5))}
    ${active.length > 5 && html`<button class="tree-more" data-action="more" data-id="${id}" aria-expanded="${String(expanded)}">
      ${icon(expanded ? "up" : "down", 13)}${expanded ? "收起" : `更多会话 · ${active.length - 5}`}</button>`}
    ${olderCount > 0 && state.activeOnly && html`<button class="tree-more" data-action="history" data-id="${id}" aria-expanded="${String(history)}">
      ${icon("clock", 13)}${history ? "收起历史会话" : `历史会话 · ${olderCount}`}</button>`}
    ${history && rows(older)}
    ${id === "scheduled" && html`<button class="tree-more pings" data-action="pings" aria-pressed="${String(state.includePings)}">${state.includePings ? "隐藏空轮询记录" : "显示空轮询记录"}</button>`}
  </div>`;
}

function navigation(data:Dashboard,state:TreeState,buckets:Map<string,Session[]>,selected?:string) {
  const { groups, children, loose } = taxonomy(data.projects);
  const direct = (id: string) => buckets.get(id) || [];
  const matches = (id: string) => state.activeOnly ? direct(id).filter(s => s.is_active || s.pinned).length : direct(id).length;
  const filtered = !!state.query || state.engineFilter !== "all" || state.pinnedOnly;
  const projectHits = new Set(data.matched_projects);
  const page = data.session_page;
  function node(p?: Project): ReturnType<typeof html> {
    const id = p?.id ?? UNASSIGNED;
    const name = p?.name ?? "未归类";
    const group = p?.kind === "group";
    const kids = group ? children(id) : [];
    const items = direct(id);
    const open = state.expanded.has(id);
    const count = matches(id) + kids.reduce((n, c) => n + matches(c.id), 0);
    if (filtered && !items.length && !projectHits.has(id) &&
        !kids.some(c => projectHits.has(c.id) || direct(c.id).length)) return html``;
    return html`<div class="node ${group ? "space" : "project"}">
      <div class="tree-row row ${state.activeProjectOrSpaceId === id ? "current" : ""}">
        <button class="project-link" data-action="scope" data-id="${id}" title="${name}" aria-expanded="${String(open)}">
          ${icon(open ? "down" : "right", 14)}
          ${group ? icon("folder", 16) : p ? "" : icon("inbox", 16)}<span class="clip">${name}</span>
          <span class="count" ${count===0&&"hidden"} title="${state.activeOnly ? "活跃会话" : "全部会话"}">${count}</span>
        </button>
        ${p && html`<div class="row node-actions">
          ${group ? iconButton("new-project", "新建项目", "plus", id) : iconButton("new-task", "在此项目新建会话", "plus", id)}
          ${iconButton("edit-project", group ? "编辑空间" : "编辑项目规则", "settings", id)}
        </div>`}
      </div>
      ${open && html`<div class="branch">
        ${kids.map(node)}
        ${(!kids.length || items.length > 0) && sessionRows(id, items, state, selected)}
      </div>`}
    </div>`;
  }
  return html`${filtered && !data.sessions.length && !projectHits.size && html`<p class="empty">没有匹配结果 <button data-action="clear">清除筛选</button></p>`}
    ${groups.map(node)}${loose.map(node)}
    ${(projectHits.has(UNASSIGNED) || direct(UNASSIGNED).length > 0 || state.activeProjectOrSpaceId === UNASSIGNED ||
      data.tasks.some(t => !data.projects.some(p => p.id === t.project_id))) && node()}
    ${page && page.matched > data.sessions.length && (data.sessions.length < page.max
      ? html`<button class="tree-more more-page" data-action="more-sessions">载入更多会话 · ${data.sessions.length} / ${page.matched}${icon("down", 13)}</button>`
      : html`<p class="none">已载入 ${page.max} 条，可按助手或项目名缩小范围</p>`)}`;
}

// Selection and relative time are cheap attribute/text updates. Only a change
// to membership, order or expansion requires rebuilding the project hierarchy.
function layout(d:Dashboard,state:TreeState,buckets?:Map<string,Session[]>){
  const ids=new Set(d.projects.map(p=>p.id));
  // Compare the order users actually see. An app may emit sessions in
  // database order, while this sidebar ranks pins and active jobs first.
  const rows=buckets?[...buckets.keys()].sort().flatMap(id=>buckets.get(id)!)
    :[...d.sessions].sort((a,b)=>a.key<b.key?-1:a.key>b.key?1:0);
  return JSON.stringify([
    d.projects.map(p=>[p.id,p.parent_id,p.name,p.kind]),
    rows.map(s=>[s.key,s.project_id,s.fork_parent,s.pinned,state.activeOnly&&s.is_active,
      s.poly&&[s.poly.owner,s.poly.members.map(m=>[m.key,m.label,m.engine])]]),
    d.matched_projects,d.session_page?.matched,d.session_page?.max,
    d.tasks.some(t=>!ids.has(t.project_id))
  ]);
}

function filters(state:TreeState){
  return JSON.stringify([state.activeProjectOrSpaceId,state.query,state.engineFilter,state.activeOnly,
    state.pinnedOnly,state.includePings,[...state.expanded],[...state.expandedSessions],
    [...state.history],[...(state.polyOpen||[])]]);
}

type Visible={button:HTMLButtonElement;time:HTMLTimeElement;session:Session};
type Place={key:string;top:number};

export class SessionTree{
  private root=byId("tree");
  private rows=new Map<string,Visible>();
  private source?:Dashboard;
  private layout="";
  private filters="";
  private selection?:string;

  private place():Place|undefined {
    const active=this.root.querySelector<HTMLElement>('.session-more[aria-expanded="true"],.session:focus,.session-more:focus');
    if(!active&&!this.root.scrollTop)return;
    const {top,bottom}=this.root.getBoundingClientRect();
    const target=active?.dataset.id && this.rows.get(active.dataset.id);
    if(target){
      const pos=target.button.getBoundingClientRect();
      if(pos.top<bottom&&pos.bottom>top)return {key:target.session.key,top:pos.top};
    }
    if(!this.root.scrollTop)return;
    const rows=Array.from(this.rows.values());
    let lo=0,hi=rows.length;
    while(lo<hi){
      const mid=(lo+hi)>>1;
      if(rows[mid].button.getBoundingClientRect().bottom>top)hi=mid;
      else lo=mid+1;
    }
    if(lo===rows.length)return;
    const row=rows[lo],pos=row.button.getBoundingClientRect();
    if(pos.top<bottom)return {key:row.session.key,top:pos.top};
  }

  private restore(place?:Place){
    if(!place)return;
    const button=this.rows.get(place.key)?.button;
    if(button)this.root.scrollTop+=button.getBoundingClientRect().top-place.top;
  }

  private collect(data:Dashboard){
    this.rows.clear();
    const sessions=new Map(data.sessions.map(s=>[s.key,s]));
    for(const button of this.root.querySelectorAll<HTMLButtonElement>(".session")){
      const session=sessions.get(button.dataset.id!);
      if(session)this.rows.set(session.key,{button,time:button.querySelector("time")!,session});
    }
  }

  // A job starting or completing often only promotes one row. Reuse flat
  // lists if the visible set is unchanged. Let the full tree builder handle
  // history separators, newly revealed rows and nested conversations.
  private reorder(data:Dashboard,state:TreeState,buckets:Map<string,Session[]>,selected?:string){
    if(!this.source||layout(data,state)!==layout(this.source,state))return false;
    const previous=sessionBuckets(this.source);
    const moves:HTMLElement[][]=[];
    for(const [id,list] of buckets){
      const old=previous.get(id)!;
      if(list.every((s,i)=>s.key===old[i].key)||!list.some(s=>this.rows.has(s.key)))continue;
      if(list.some(s=>s.poly||s.fork_parent)||state.activeOnly&&state.history.has(id))return false;
      const active=state.activeOnly?list.filter(s=>s.is_active||s.pinned):list;
      const visible=state.expandedSessions.has(id)?active:active.slice(0,5);
      const nodes=visible.map(s=>this.rows.get(s.key)?.button.parentElement);
      if(!nodes.length||!nodes.every(node=>!!node))return false;
      moves.push(nodes as HTMLElement[]);
    }
    const place=this.place();
    const focus=document.activeElement;
    for(const nodes of moves){
      const list=nodes[0].parentElement!;
      let cursor=list.firstElementChild;
      for(const node of nodes){
        if(cursor===node)cursor=node.nextElementSibling;
        else list.insertBefore(node,cursor);
      }
    }
    if(focus instanceof HTMLButtonElement&&this.root.contains(focus)&&focus!==document.activeElement)
      focus.focus({preventScroll:true});
    this.refresh(data,selected,true);
    if(moves.length)this.collect(data);
    this.restore(place);
    return true;
  }

  private refresh(data:Dashboard,selected?:string,reordering=false){
    let place:Place|undefined;
    for(const s of data.sessions){
      const row=this.rows.get(s.key);
      if(!row)continue;
      const {button,session:old}=row;
      if(old.title!==s.title||old.engine!==s.engine||old.kind_badge!==s.kind_badge||old.live_state!==s.live_state){
        if(!reordering)place??=this.place();
        const template=document.createElement("template");
        template.innerHTML=sessionRow(s,selected).value;
        const next=template.content.querySelector<HTMLButtonElement>(".session")!;
        button.title=s.title;
        button.setAttribute("aria-label",next.getAttribute("aria-label")!);
        button.replaceChildren(...next.childNodes);
        row.time=button.querySelector("time")!;
        button.nextElementSibling?.setAttribute("aria-label","会话操作 · "+s.title);
        const siblings=button.parentElement?.nextElementSibling;
        if(siblings?.matches(".fork-children"))siblings.setAttribute("aria-label",s.title+" 的分支");
      }else{
        if(old.live_detail!==s.live_detail){
          const status=button.querySelector<HTMLElement>(".status");
          if(status)status.title=s.live_detail||states[s.live_state];
        }
        const time=relative(s.updated,true);
        if(row.time.dateTime!==s.updated)row.time.dateTime=row.time.title=s.updated;
        if(row.time.textContent!==time)row.time.textContent=time;
      }
      row.session=s;
    }
    this.restore(place);
  }

  render(data:Dashboard,state:TreeState,selected?:string){
    const view=filters(state);
    if(data!==this.source||view!==this.filters){
      const buckets=sessionBuckets(data);
      const shape=layout(data,state,buckets);
      if(view===this.filters&&shape===this.layout)this.refresh(data,selected);
      else if(view!==this.filters||!this.reorder(data,state,buckets,selected)){
        const place=view===this.filters?this.place():undefined;
        paint("tree",navigation(data,state,buckets,selected),true);
        this.collect(data);
        this.restore(place);
        this.selection=selected;
      }
      this.filters=view;
      this.layout=shape;
      this.source=data;
    }
    if(this.selection!==selected){
      for(const active of this.root.querySelectorAll("[aria-current=true]"))active.setAttribute("aria-current","false");
      const button=selected?.startsWith("native/")
        ?Array.from(this.root.querySelectorAll<HTMLButtonElement>(".poly-children button")).find(b=>"native/"+b.dataset.id===selected)
        :this.rows.get(selected||"")?.button;
      button?.setAttribute("aria-current","true");
      this.selection=selected;
    }
  }
}
