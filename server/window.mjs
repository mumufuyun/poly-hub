import {z} from "zod";

// This interface is navigation only. No message, file path or executable is
// accepted from the caller. Keep the unscoped action a normal app activation.
export const windowSchema=z.object({
  project_id:z.string().regex(/^[\p{L}\p{N}_.:-]{1,160}$/u).optional().describe("Existing project or space ID"),
  engine:z.enum(["all","agy","codex","kimi","deepseek"]).optional().describe("Session list filter"),
  tab:z.enum(["sessions","tasks","records","handoff","workflow"]).optional(),
}).strict();

export function windowArguments(bundle,request){
  const options=windowSchema.parse(request);
  const args=Object.entries(options).filter(([,v])=>!!v).map(([key,value])=>`--hub-${key}=${value}`);
  // Launch Services ignores argv on reactivation. Use a new window for a
  // requested view, leaving ongoing edits in the current one alone.
  return args.length?["-n",bundle,"--args",...args]:[bundle];
}
