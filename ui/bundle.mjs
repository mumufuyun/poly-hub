import {build,transform} from "esbuild";
import {readFile} from "node:fs/promises";
import {createRequire} from "node:module";
import {dirname,join} from "node:path";
import {fileURLToPath} from "node:url";

const ui=dirname(fileURLToPath(import.meta.url));
const require=createRequire(import.meta.url);
const license=join(dirname(require.resolve("marked/package.json")),"LICENSE");

// Ship one offline UI with the same stylesheet, notices and escaping in every host.
export async function bundleUI({adapter,define,target="es2022"}={}) {
  // All three documents declare UTF-8. Sending translated strings as-is
  // avoids thousands of escape sequences in each local MCP response.
  const sheets=["styles","reading","composer","first-run"].map(name=>readFile(join(ui,"src",name+".css"),"utf8"));
  const [result,style,notice]=await Promise.all([
    build({entryPoints:[join(ui,"src/main.ts")],bundle:true,format:adapter?"iife":"esm",
      alias:adapter?{"@modelcontextprotocol/ext-apps":adapter}:undefined,
      define,write:false,minify:true,charset:"utf8",target}),
    Promise.all(sheets).then(parts=>transform(parts.join("\n"),{
      loader:"css",charset:"utf8",minifyWhitespace:true,legalComments:"inline"
    })),
    readFile(license,"utf8")
  ]);
  const js=("/*! Marked\n"+notice.replace(/\*\//g,"* /")+"\n*/\n"+result.outputFiles[0].text)
    .replace(/<\/script/gi,"<\\/script");
  return {css:style.code,js};
}
