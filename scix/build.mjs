import {build} from 'esbuild';
import {readFile, readdir, copyFile, mkdir} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {createHash} from 'node:crypto';
process.chdir(fileURLToPath(new URL('.',import.meta.url)));
const pkg=JSON.parse(await readFile("poly-hub/package.json"));
const origin=path.resolve("../build/codex/plugins/agent-hub");
const source=JSON.parse(await readFile(origin+"/.codex-plugin/plugin.json"));
if(source.version!==pkg.version||source.name!=='agent-hub')throw Error("Wrong Poly Hub build");
const files=['ui/dist/app.html','assets/logo.svg',...(await readdir(origin+'/server')).filter(p=>!p.startsWith('.')&&p!=='__pycache__').sort().map(p=>'server/'+p)];
const checksums={};
for(const name of files){
  const file=path.join(origin,name),dest=path.join('poly-hub/runtime',name);
  await mkdir(path.dirname(dest),{recursive:true});
  await copyFile(file,dest);
  checksums[name]=createHash('sha256').update(await readFile(file)).digest('hex');
}
await copyFile(origin+'/assets/logo.svg','poly-hub/icon.svg');
await copyFile(origin+'/LICENSE','poly-hub/LICENSE');
const meta={version:pkg.version,ui:checksums['ui/dist/app.html'],checksums};
await build({absWorkingDir:process.cwd(),entryPoints:['src/host.mjs'],outfile:'poly-hub/index.js',format:'esm',bundle:true,platform:'node',target:'node22',
  define:{POLY_BUILD:JSON.stringify(meta)},minify:true,legalComments:'inline',
  banner:{js:'import {createRequire as createPolyRequire} from "node:module"; const require = createPolyRequire(import.meta.url);'}});
console.log('Poly Hub SciX',meta.version,files.length,'verified runtime files',meta.ui);
