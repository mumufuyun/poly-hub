import {bundleUI} from "../ui/bundle.mjs";
import {createHash} from "node:crypto";
import {execFileSync} from "node:child_process";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {copyFile,writeFile,mkdir,mkdtemp,rm,readFile,readdir} from "node:fs/promises";

export async function buildWindow(source,plugin,version,iconFile){
  const bundle=join(plugin,"Poly Hub.app"),contents=join(bundle,"Contents");
  const resource=join(contents,"Resources");
  const executable=join(contents,"MacOS/PolyHub");
  await mkdir(join(contents,"MacOS"),{recursive:true});
  await mkdir(resource,{recursive:true});
  const {js,css}=await bundleUI({adapter:join(source,"codex/WebKitHost.ts"),target:"safari17"});
  const hash=createHash("sha256").update(js).digest("base64");
  const html=`<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; script-src 'sha256-${hash}'; style-src 'unsafe-inline'; img-src data:">
    <meta name="viewport" content="width=device-width,initial-scale=1.0"><title>Poly Hub</title>
    <style data-poly>${css}</style></head>
    <body><div id="app"></div><script>${js}</script></body></html>`;
  await writeFile(join(plugin,"ui/dist/native.html"),html);
  // UI payloads are interchangeable only when the local transport, worker
  // code, native adapter, and bootstrap protocol have identical bytes.
  const sha=b=>createHash("sha256").update(b).digest("hex");
  const host=["NativeRelease.swift","Window.swift","WebKitHost.ts","app.mjs"];
  const runtimeFiles=[];
  for (const name of host) runtimeFiles.push([name,sha(await readFile(join(source,"codex",name)))]);
  for (const name of ["bin/agent-hub",".mcp.json",...(await readdir(join(plugin,"server")))
      .filter(n=>n!=="__pycache__"&&n!==".DS_Store").sort().map(n=>"server/"+n)]) {
    runtimeFiles.push([name,sha(await readFile(join(plugin,name)))]);
  }
  const runtime=sha(JSON.stringify(runtimeFiles));
  await writeFile(join(plugin,"ui/dist/native-release.json"),JSON.stringify({format:1,version,sha256:sha(html),runtime})+"\n");
  const plist={PolyRuntime:runtime,CFBundleName:"Poly Hub",CFBundleDisplayName:"Poly Hub",CFBundleExecutable:"PolyHub",CFBundlePackageType:"APPL",
    CFBundleIdentifier:"io.github.mumufuyun.polyhub",CFBundleIconFile:"PolyHub.icns",CFBundleShortVersionString:version,
    CFBundleVersion:version,NSHighResolutionCapable:true,LSMinimumSystemVersion:"14.0"};
  const tmp=await mkdtemp(join(tmpdir(),"poly-build-"));
  const run=(c,args)=>execFileSync(c,args,{stdio:["ignore","pipe","inherit"]});
  try{
    if(iconFile) {
      await copyFile(iconFile,join(resource,"PolyHub.icns"));
    } else {
      const icons=join(tmp,"PolyHub.iconset");
      await mkdir(icons);
      for (const size of [16,32,128,256,512])for(const zoom of [1,2])
        run("/usr/bin/sips",["-s","format","png","-Z",String(size*zoom),join(source,"assets/logo.svg"),"--out",
          join(icons,`icon_${size}x${size}${zoom===2?"@2x":""}.png`)]);
      run("/usr/bin/iconutil",["--convert","icns",icons,"-o",join(resource,"PolyHub.icns")]);
    }
    const manifest=join(tmp,"Info.json");
    await writeFile(manifest,JSON.stringify(plist));
    run("/usr/bin/plutil",["-convert","xml1","-o",join(contents,"Info.plist"),manifest]);
    const main=join(tmp,"main.swift");
    await copyFile(join(source,"codex/Window.swift"),main);
    // Keep the Mach-O deployment target in sync with LSMinimumSystemVersion.
    const arch=process.arch==="arm64"?"arm64":"x86_64";
    const buildFor=(a,file)=>run("/usr/bin/swiftc",["-target",a+"-apple-macosx14.0",
      "-swift-version","5","-O",main,join(source,"codex/NativeRelease.swift"),"-o",file]);
    if(process.env.POLY_HUB_UNIVERSAL==="1"){
      for(const a of ["arm64","x86_64"])buildFor(a,join(tmp,a));
      run("/usr/bin/lipo",["-create",join(tmp,"arm64"),join(tmp,"x86_64"),"-output",executable]);
    }else buildFor(arch,executable);
    run("/usr/bin/codesign",["--force","--sign","-","--timestamp=none",bundle]);
    run("/usr/bin/codesign",["--verify","--strict",bundle]);
  }finally{await rm(tmp,{recursive:true,force:true})}
}
