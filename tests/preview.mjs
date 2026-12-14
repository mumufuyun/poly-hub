import {bundleUI} from "../ui/bundle.mjs";
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
// Synthetic model catalogs keep previews independent of the developer's accounts.
const model=(id,levels=[],def=levels[0])=>({id,name:id,levels,default:def});
const agy=(id,levels)=>({...model(id,levels),variants:Object.fromEntries(levels.map(x=>[x,id+"-"+x]))});
const choices={
  codex:{default:"demo-codex-a",models:[model("demo-codex-a",["low","medium","high","xhigh","persistent"],"xhigh"),model("demo-codex-b",["low","medium","high"])]},
  agy:{models:[agy("demo-agy-a",["low","medium","high","xhigh"]),agy("demo-agy-b",["low","medium","high"]),agy("demo-agy-c",["low","medium","high","xhigh"])]},
  kimi:{default:"demo-kimi",models:[model("demo-kimi")]},deepseek:{models:[]}
};
const {js,css}=await bundleUI({adapter:resolve("tests/preview-host.ts"),
  define:{PREVIEW_MODELS:JSON.stringify(choices)}});
writeFileSync("preview.html",`<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Poly Hub · 交互预览</title><style>${css}
#preview{font:12px/28px -apple-system,sans-serif;text-align:center;color:var(--sub);background:var(--soft);height:28px;overflow:hidden;white-space:nowrap}#app{height:calc(100% - 28px)}</style>
<body><div id="preview">交互预览 · 示例目录与任务，仅在本页模拟执行</div><div id="app"></div><script>${js}</script></body></html>`);
