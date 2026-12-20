import { byId } from "./markup";

export function focusItem(item?: HTMLElement|null) {
  item?.focus({preventScroll:true});
  item?.scrollIntoView?.({block:"nearest",inline:"nearest"});
}

// Keep ordinary Tab access to project tools. Arrow keys follow the visible
// hierarchy, skipping the inline buttons for adding and editing projects.
export function navigate(event:KeyboardEvent, expand:(id:string)=>void) {
  const target=event.target;
  if(!(target instanceof HTMLButtonElement))return false;
  const grid=target.closest("#engines,#session-kinds");
  const tree=target.closest("#tree");
  if(!grid && (!tree || target.closest(".node-actions,.session-more")))return false;
  const key=event.key;
  if(!["Home","End","ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(key))return false;
  const buttons=[...(grid||byId("tree")).querySelectorAll<HTMLButtonElement>("button:enabled")]
    .filter(b=>!b.closest(".node-actions,.session-more"));
  const i=buttons.indexOf(target);
  if(i<0)return false;
  if(key==="Home")focusItem(buttons[0]);
  else if(key==="End")focusItem(buttons.at(-1));
  else if(grid){
    const columns=window.getComputedStyle(grid).gridTemplateColumns?.split(" ").length||buttons.length;
    const delta=key==="ArrowUp"?-columns:key==="ArrowDown"?columns:key==="ArrowLeft"?-1:1;
    focusItem(buttons[i+delta]);
  }else if(key==="ArrowDown" || key==="ArrowUp"){
    if(key==="ArrowUp" && !i)focusItem(byId("session-search"));
    else focusItem(buttons[i+(key==="ArrowDown"?1:-1)]);
  }else{
    const node=target.closest(".node");
    const project=target.dataset.action==="scope";
    if(project && (target.getAttribute("aria-expanded")==="true")===(key==="ArrowLeft")){
      expand(target.dataset.id!);
    }else if(key==="ArrowLeft"){
      const parent=project?node?.parentElement?.closest(".node"):node;
      focusItem(parent?.querySelector(".project-link"));
    }else if(project && node?.contains(buttons[i+1]??null))focusItem(buttons[i+1]);
  }
  return true;
}
