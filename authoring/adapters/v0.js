const unsupported = /from\s+["'](?:next|@radix-ui|shadcn)["']|\b(?:fetch|localStorage|sessionStorage|WebSocket)\s*\(/;
function sourceText(input) { return typeof input === 'string' ? input : input?.input ?? ''; }
function files(source) { return [...source.matchAll(/\[V0_FILE\]tsx:file="([^"]+)"\n([\s\S]*?)(?=\n\[V0_FILE\]|$)/g)].map(match => ({path: match[1], body: match[2].trim()})); }
function chooseComponent(source) { const blocks = files(source); return blocks.length ? blocks.find(file => /\.tsx?$/.test(file.path))?.body ?? '' : source; }
export function adaptV0(input) {
  const source = sourceText(input); const component = chooseComponent(source);
  if (!/from\s+["']react["']/.test(component) || !/<[A-Za-z][\s\S]*>/.test(component)) return {ok: false, code: 'invalid-v0'};
  if (unsupported.test(component)) return {ok: false, code: 'unsupported-v0-surface'};
  const componentName = component.match(/function\s+([A-Z][\w]*)|const\s+([A-Z][\w]*)\s*=/)?.[1] ?? 'App';
  return {ok: true, source: 'v0', formatVersion: '1', parserVersion: '0.1', payload: {tsx: component, componentName, projectFiles: files(source).map(file => file.path), constrained: true}};
}
export default adaptV0;
