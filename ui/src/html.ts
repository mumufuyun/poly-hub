// Only templates can produce markup. Even nested lists of server strings are text.
class Markup {
  constructor(readonly value: string) {}
}
const entities: Record<string, string> = {
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
};
function escape(value: unknown): string {
  if (value instanceof Markup) return value.value;
  if (Array.isArray(value)) return value.map(escape).join("");
  if (value == null || value === false) return "";
  return String(value).replace(/[&<>"']/g, c => entities[c]);
}
export function html(parts: TemplateStringsArray, ...values: unknown[]) {
  return new Markup(parts.reduce((out, part, i) => out + escape(values[i - 1]) + part));
}

export type Fragment = ReturnType<typeof html>;
