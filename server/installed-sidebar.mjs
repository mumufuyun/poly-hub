// Codex can keep a thread's original stdio process after the global plugin changes.
// Only follow a completed, matching installation in this user's poly-hub-market.
// No URL, directory or version is taken from an MCP request or a tool result.
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {pathToFileURL} from "node:url";
import {createHash} from "node:crypto";

function newer(version,previous){
  if(typeof version!=="string"||!/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(version))return false;
  const a=version.split(".").map(Number),b=previous.split(".").map(Number);
  for(let i=0;i<3;i++)if(a[i]!==b[i])return a[i]>b[i];
  return false;
}
async function local(file){
  if(await fs.realpath(file)!==file)throw Error("Unexpected link in Poly Hub installation");
  const stat=await fs.lstat(file);
  if(!stat.isFile()||stat.uid!==process.getuid()||(stat.mode&0o022))throw Error("Unexpected Poly Hub file owner or permissions");
  return fs.readFile(file);
}
async function digest(dir){
  const hash=createHash("sha256");
  const names=(await fs.readdir(path.join(dir,"server"))).filter(s=>s!=="__pycache__" && s!==".DS_Store").sort();
  for(const name of [".codex-plugin/plugin.json","ui/dist/app.html","assets/logo.svg",...names.map(s=>"server/"+s)]){
    const bytes=await local(path.join(dir,name));
    hash.update(name).update("\0").update(createHash("sha256").update(bytes).digest());
  }
  return hash.digest("hex");
}
export function installedSidebar(root,original){
  const cache=path.join(os.homedir(),".codex/plugins/cache/poly-hub-market/agent-hub");
  const market=path.join(os.homedir(),".local/share/poly-hub-market/plugins/agent-hub");
  const enabled=original.release && !process.env.AGENT_HUB_APP_HTML &&
    path.resolve(root)===path.join(cache,original.release.version);
  let active=original,checking;
  async function check(){
    const file=path.join(market,".codex-plugin/plugin.json");
    const manifest=await local(file);
    const {name,version}=JSON.parse(manifest);
    if(name!=="agent-hub"||!newer(version,active.release.version))return;
    // The updater publishes the verified cache directory atomically, last.
    const dir=path.join(cache,version);
    if(!((await local(path.join(dir,".codex-plugin/plugin.json"))).equals(manifest)))return;
    const [a,b]=await Promise.all([digest(market),digest(dir)]);
    if(a!==b || !((await local(file)).equals(manifest)))return;
    const url=pathToFileURL(path.join(dir,"server/index.mjs"));
    url.searchParams.set("polyEmbedded","1");
    const {sidebarApi:next}=await import(url.href);
    // The retained connection keeps its original tool schema.  The updater
    // swaps the verified page and dashboard bridge independently, so a new
    // release may add optional tools without forcing a client restart.
    if(next?.release?.version!==version || next.release.format!==original.release.format)return;
    active=next;
  }
  return {
    get current(){return active},
    async latest(){
      if(enabled){
        // A partial install, a missing package or a different API leaves the current pair intact.
        checking??=check().catch(()=>{}).finally(()=>{checking=undefined});
        await checking;
      }
      return active;
    },
  };
}
