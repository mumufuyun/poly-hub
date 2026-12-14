// Build a standalone plugin without copying development dependencies or local state.
import {cp, mkdir, copyFile} from 'node:fs/promises';
import {join} from 'node:path';
const to='build/antigravity';
await mkdir(to,{recursive:true});
for(const file of ['plugin.json','mcp_config.json','LICENSE']) await copyFile(file,join(to,file));
for(const dir of ['server','ui','assets']) await cp(join('build/codex/plugins/agent-hub',dir),join(to,dir),
  {recursive:true,filter:p=>!p.includes('__pycache__')&&!p.endsWith('native.html')});
await cp('skills',join(to,'skills'),{recursive:true});
