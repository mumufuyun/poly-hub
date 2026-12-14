import { engineIcon, html, markdown, paint } from "./markup";
import { engines, type TaskLink } from "./model";

// Old one-off replies remain readable. Sending a new message never re-attaches
// these historical results without the user's knowledge.
export function renderReturn(links:TaskLink[], here:string, project:string){
  const link=links.find(t=>t.owner===here && t.project_id===project && t.returned && !t.returned.used);
  const result=link?.returned;
  paint("call-result",link && result ? html`<details class="returned">
    <summary>${engineIcon(link.engine,16)}${engines[link.engine]} · 历史回复</summary>
    ${link.request && html`<article class="user">${link.request}</article>`}
    <div class="prose">${markdown(result.output||"未返回文本")}</div>
  </details>` : html``);
}
