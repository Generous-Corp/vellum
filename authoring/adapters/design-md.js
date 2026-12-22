function sourceText(input) { return typeof input === 'string' ? input : input?.input ?? ''; }
function parseFrontmatter(source) {
  const match = source.match(/^\s*---\s*\r?\n([\s\S]*?)\r?\n---(?:\s|$)/);
  if (!match) return null;
  const values = {}; for (const line of match[1].split(/\r?\n/)) { const item = line.match(/^\s*([\w-]+)\s*:\s*(.*?)\s*$/); if (item) values[item[1]] = item[2]; }
  return {raw: match[1], values, body: source.slice(match[0].length)};
}
export function adaptDesignMd(input) {
  const source = sourceText(input); const frontmatter = parseFrontmatter(source);
  if (!frontmatter || !Object.hasOwn(frontmatter.values, 'name')) return {ok: false, code: 'invalid-design-md'};
  const groups = ['colors', 'typography', 'rounded', 'spacing', 'components'].filter(key => Object.hasOwn(frontmatter.values, key));
  if (!groups.length) return {ok: false, code: 'missing-design-token-group'};
  return {ok: true, source: 'designmd', formatVersion: 'alpha', parserVersion: '0.1', payload: {markdown: source, frontmatter: frontmatter.values, body: frontmatter.body, tokenGroups: groups}};
}
export default adaptDesignMd;
