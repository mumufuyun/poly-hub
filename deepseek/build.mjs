import {build} from '../node_modules/esbuild/lib/main.js';
import {readFile,writeFile,copyFile,cp,mkdir} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {createHash} from 'node:crypto';
process.chdir(fileURLToPath(new URL('.',import.meta.url)));
const pkg=JSON.parse(await readFile("poly-hub/package.json"));
const origin=path.resolve("../build/codex/plugins/agent-hub");
const source=JSON.parse(await readFile(origin+"/.codex-plugin/plugin.json"));
if(source.version!==pkg.version||source.name!=='agent-hub')throw Error("Wrong Poly Hub build");
for(const sub of ['server','assets','ui/dist']){
  await mkdir('poly-hub/runtime/'+sub,{recursive:true});
}
await cp(origin+'/server','poly-hub/runtime/server',{recursive:true,filter:p=>!p.includes('__pycache__')});
for(const name of ['assets/logo.svg','ui/dist/app.html']){
  await copyFile(origin+'/'+name,'poly-hub/runtime/'+name);
}
await copyFile(origin+'/assets/logo.svg','poly-hub/icon.svg');
await copyFile(origin+'/LICENSE','poly-hub/LICENSE');
const hash=async file=>createHash('sha256').update(await readFile(file)).digest('hex');
const meta={version:pkg.version,ui:await hash(origin+'/ui/dist/app.html'),server:await hash(origin+'/server/index.mjs')};
await build({absWorkingDir:process.cwd(),entryPoints:["src/host.mjs"],outfile:"poly-hub/index.js",format:"esm",bundle:true,platform:"node",target:"node22",
  nodePaths:[path.resolve('../node_modules')],define:{POLY_BUILD:JSON.stringify(meta)},
  banner:{js:'import {createRequire as createPolyRequire} from "node:module"; const require = createPolyRequire(import.meta.url);'}});
console.log(meta);
