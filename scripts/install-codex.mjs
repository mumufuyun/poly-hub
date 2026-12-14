/** Install a local marketplace. Never overwrite an existing package or edit Codex's config. */
import {execFileSync} from 'node:child_process';
import {cp, mkdir, readFile, lstat} from 'node:fs/promises';
import {homedir} from 'node:os';
import {join} from 'node:path';

const target=join(homedir(),'.local/share/poly-hub-market');
const source='build/codex';
const cli=(...args)=>execFileSync('codex',args,{encoding:'utf8'});
const manifest='.agents/plugins/marketplace.json';
const metadata='plugins/agent-hub/.codex-plugin/plugin.json';
const read=async (dir,file)=>JSON.parse(await readFile(join(dir,file),'utf8'));
const {version}=await read(source,metadata);
const installed=JSON.parse(cli('plugin','list','--json')).installed;
if(!Array.isArray(installed))throw Error('Cannot verify installed Codex plugins.');
if(installed.some(item=>item.pluginId?.startsWith('agent-hub@'))) {
  throw Error('An agent-hub plugin is already installed. No changes made. See README for updates.');
}
const stat=await lstat(target).catch(e=>{if(e.code!=='ENOENT')throw e;});
if(stat){
  if(!stat.isDirectory() || (await read(target,manifest)).name!=='poly-hub-market' ||
     (await read(target,metadata)).version!==version)
    throw Error('Existing marketplace at '+target+'. Move it aside before installing.');
  // An interrupted installation can be resumed only with the identical build.
  const {readdir}=await import('node:fs/promises');
  async function verify(relative){
    const paths=[];
    for(const base of [source,target]){
      const entries=await readdir(join(base,relative),{withFileTypes:true});
      if(entries.some(entry=>!entry.isDirectory()&&!entry.isFile()))throw Error('Unexpected link or special file');
      paths.push(entries.map(e=>e.name).sort());
    }
    if(JSON.stringify(paths[0])!==JSON.stringify(paths[1]))throw Error('Existing marketplace contents differ.');
    for(const name of paths[0]){
      const file=join(relative,name);
      if((await lstat(join(source,file))).isDirectory())await verify(file);
      else if(!(await readFile(join(source,file))).equals(await readFile(join(target,file))))
        throw Error('Existing marketplace differs at '+file);
    }
  }
  await verify('.');
}else{
  await mkdir(target,{recursive:true,mode:0o700});
  await cp(source,target,{recursive:true,force:false,errorOnExist:true});
}
cli('plugin','marketplace','add',target);
const info=JSON.parse(cli('plugin','add','agent-hub@poly-hub-market','--json'));
if(info.version!==version)throw Error('Unexpected installed version. Check codex plugin list.');
console.log('Poly Hub '+version+' installed. Open Poly Hub from the Codex sidebar.');
