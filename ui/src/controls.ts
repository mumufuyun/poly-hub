import { byId, html, icon, iconButton } from "./markup";
import type { Engine } from "./model";

type Model = { id: string; name: string; levels: string[]; default?: string; variants?: Record<string, string> };
export type Catalog = { models: Model[]; default?: string; note?: string };
export type Choice = { model?: string; reasoning_effort?: string };
const levels: Record<string, string> = {
  none: "关闭", minimal: "最低", low: "低", medium: "中", high: "高", xhigh: "超高",
  max: "最高", ultra: "Ultra · 自动委派", persistent: "持续执行",
};
const models = new Map<Engine, Promise<Catalog>>();
const saved = new Map<string, Choice>();
export function savedChoices(){return new Map(saved)}
export function restoreChoices(choices:Map<string,Choice>){
  for(const [key,value] of choices)saved.set(key,value);
}
const revisions = new WeakMap<HTMLElement, number>();
const catalogs = new WeakMap<HTMLElement, Catalog>();
const retryCatalog = new WeakMap<HTMLElement,()=>Promise<void>>();

// A refresh can remove or disable the chosen native session. Never let the
// browser silently switch to the first item (often “new session”) on submit.
export function keepTarget(select:HTMLSelectElement,value:string) {
  const missing=select.querySelector<HTMLOptionElement>('option[value="__missing__"]');
  if(select.value!==value || select.selectedIndex<0)select.value=value;
  if(value==="__missing__" || select.selectedIndex<0 || select.selectedOptions[0].disabled){
    if(missing)missing.selected=true;
    else select.add(new Option("目标不可用，请重新选择","__missing__",false,true));
  }else missing?.remove();
}

export function retryCatalogs(){
  for(const form of document.querySelectorAll<HTMLElement>("[data-catalog-offline]"))
    void retryCatalog.get(form)?.();
}

export function modelControls() {
  return html`<div class="options row">
    <label class="picker model-picker"><select name="model" aria-label="模型"></select>${icon("down", 13)}</label>
    <label class="picker effort-picker" hidden>${icon("pulse", 14)}<select name="reasoning_effort" aria-label="推理强度"></select>${icon("down", 13)}</label>
    <span class="option-note" hidden></span>
  </div>`;
}

function fields(form: HTMLElement) {
  // Workflow steps have independent selectors and can precede the composer.
  if(form.id==="new-form")form=byId("single-target");
  return {
    model: form.querySelector<HTMLSelectElement>('[name="model"]')!,
    effort: form.querySelector<HTMLSelectElement>('[name="reasoning_effort"]')!,
    note: form.querySelector<HTMLElement>(".option-note")!,
  };
}

// Shorten only the closed picker when the composer is narrow. The native
// menu, hover text and submitted values retain the harness's full choices.
function captions(model:HTMLSelectElement,effort:HTMLSelectElement){
  const title=model.selectedOptions[0]?.text||"模型";
  model.title=title;
  effort.title="推理强度 · "+(effort.selectedOptions[0]?.text||"默认");
  const compact=title.replace(/ Highspeed (\d+(?:\.\d+)?)x Usage Cost$/i," 高速 · $1×用量");
  const level=effort.value==="ultra"?"Ultra":effort.value==="persistent"?"持续":"";
  if(compact!==title)model.parentElement!.dataset.compact=compact;
  else delete model.parentElement!.dataset.compact;
  if(level)effort.parentElement!.dataset.compact=level;
  else delete effort.parentElement!.dataset.compact;
}

function refreshLevels(form: HTMLElement, preferred?: string) {
  const { model, effort } = fields(form);
  const item = catalogs.get(form)?.models.find(m => m.id === model.value);
  const keys = item?.levels || [];
  const implicit = !model.value && !!catalogs.get(form)?.models.some(m=>m.levels.length);
  if(implicit){
    // Keep the harness default until an explicit model has been chosen.
    effort.parentElement!.hidden=false;
    effort.disabled=true;
    effort.replaceChildren(new Option("默认",""));
    effort.parentElement!.title="先选择模型，再调整推理强度";
    return captions(model,effort);
  }
  effort.parentElement!.title="推理强度";
  effort.parentElement!.hidden = effort.disabled = !keys.length;
  effort.replaceChildren(...keys.map(key => new Option(levels[key] || key, key)));
  effort.value = preferred && keys.includes(preferred) ? preferred : item?.default || keys[0] || "";
  captions(model,effort);
}

export function selection(form: HTMLElement): Choice {
  const { model, effort } = fields(form);
  const item = catalogs.get(form)?.models.find(m => m.id === model.value);
  return {
    model: item?.variants?.[effort.value] || item?.id,
    reasoning_effort: effort.value || undefined,
  };
}

export function choiceChanged(form: HTMLElement, name: string, remember=true) {
  if (name === "model") refreshLevels(form);
  else {
    const {model,effort}=fields(form);
    captions(model,effort);
  }
  if(remember)saved.set(form.dataset.choice!, selection(form));
}

// An accepted send consumes only the exact override used for that send.
// Never clear an edit made while the receipt was in flight.
export function consumeChoice(form:HTMLElement){
  const key=form.dataset.choice;
  const value=key&&saved.get(key);
  return ()=>{
    if(!key||!value||saved.get(key)!==value)return false;
    saved.delete(key);
    return form.dataset.choice===key;
  };
}

export async function configure(form: HTMLElement, engine: Engine, key: string,
                                fetch: () => Promise<Catalog>, original?: Choice, defaultChoice?: Choice) {
  const revision = (revisions.get(form) || 0) + 1;
  delete form.dataset.catalogOffline;
  retryCatalog.delete(form);
  revisions.set(form, revision);
  form.dataset.choice = key + "/" + engine;
  const { model, effort, note } = fields(form);
  catalogs.delete(form);
  model.disabled = effort.disabled = effort.parentElement!.hidden = note.hidden = true;
  model.replaceChildren(new Option("正在读取模型…", ""));
  effort.replaceChildren();
  captions(model,effort);
  form.dataset.loading = "true";
  if (!models.has(engine)) models.set(engine, fetch().catch(() => {
    models.delete(engine);
    return { models: [], note: "模型列表不可用，继续使用当前默认值" };
  }));
  const catalog = (await models.get(engine))!;
  // An inactive collaboration tab keeps its controls in a DocumentFragment.
  if ((!form.isConnected && !(form.getRootNode() instanceof DocumentFragment)) || revisions.get(form) !== revision) return;
  if(!models.has(engine)){
    form.dataset.catalogOffline="true";
    retryCatalog.set(form,()=>configure(form,engine,key,fetch,original,defaultChoice));
  }
  catalogs.set(form, catalog);
  delete form.dataset.loading;
  const pref = saved.get(form.dataset.choice) || defaultChoice || original;
  const match = catalog.models.find(m => m.id === pref?.model ||
    (pref?.model && Object.values(m.variants || {}).includes(pref.model)));
  const variant = Object.entries(match?.variants || {}).find(([, id]) => id === pref?.model)?.[0];
  const options = catalog.models.map(m => new Option(m.name, m.id));
  options.unshift(new Option("默认模型", ""));
  model.replaceChildren(...options);
  model.disabled = !catalog.models.length;
  model.value = match?.id || "";
  if (model.selectedIndex < 0) model.selectedIndex = 0;
  note.hidden = !catalog.note;
  note.textContent = catalog.note || "";
  model.parentElement!.title=catalog.note||"模型";
  refreshLevels(form, variant || (match ? pref?.reasoning_effort : undefined));
}

export function directoryEditor(id: string, paths: string[] = []) {
  return html`<div class="folders" id="${id}">
    <div class="spread"><strong>工作目录</strong>
      <button type="button" class="add" data-action="pick" data-id="${id}">${icon("folder", 15)}选择文件夹</button>
    </div>
    <div class="folder-list">${folderRows(paths)}</div>
    <div class="row folder-input">
      <input type="text" aria-label="文件夹路径" placeholder="也可粘贴绝对路径" spellcheck="false" autocomplete="off">
      <button type="button" data-action="add-path" data-id="${id}">添加</button>
    </div>
    <div class="suggestions row"></div>
  </div>`;
}

function folderRows(paths: string[]) {
  return paths.map((path, i) => html`<div class="folder-item row" data-path="${path}">
    ${i === 0 ? html`<span class="main-dir">主目录</span>` : iconButton("primary-folder", "设为主目录", "up", String(i))}
    <span class="path" title="${path}">${path}</span>${iconButton("remove-folder", "移除目录", "close", String(i))}
  </div>`);
}

export function directories(editor: HTMLElement, includeInput = true) {
  const paths = Array.from(editor.querySelectorAll<HTMLElement>("[data-path]"), row => row.dataset.path!);
  const input = editor.querySelector("input")!.value.trim();
  if (includeInput && input) paths.push(input);
  return [...new Set(paths.map(p => p.trim().replace(/\/+$/, "") || "/"))];
}

export function setDirectories(editor: HTMLElement, values: string[], suggested: string[] = []) {
  const paths = [...new Set(values.filter(Boolean).map(p => p.trim().replace(/\/+$/, "") || "/"))];
  editor.querySelector(".folder-list")!.innerHTML = html`${folderRows(paths)}`.value;
  editor.querySelector("input")!.value = "";
  const remaining = suggested.filter(p => !paths.includes(p));
  editor.querySelector(".suggestions")!.innerHTML = html`${remaining.map(p => html`<button type="button" data-action="suggest" data-id="${p}" title="${p}">${icon("plus", 13)}<span class="clip">${p.split("/").pop() || p}</span></button>`)}`.value;
}
