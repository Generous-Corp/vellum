function sourceText(input) { return typeof input === 'string' ? input : input?.input ?? ''; }
function tokenNames(source) { return [...source.matchAll(/--pencil-([\w-]+)/gi)].map(match => match[1]); }
export function adaptPencil(input) {
  const source = sourceText(input);
  if (!/pencil|openpencil|--pencil-/i.test(source) || !/from\s+["']react["']/.test(source)) return {ok: false, code: 'invalid-pencil'};
  if (/from\s+["'](?:@?pencil|@?openpencil)["']|\.pen\b|\.fig\b|from\s+["']@radix-ui/i.test(source)) return {ok: false, code: 'unsupported-pencil-dependency'};
  const unresolved = [...source.matchAll(/className\s*=\s*["'][^"']*--pencil-/gi)].length;
  return {ok: true, source: 'pencil', formatVersion: '1', parserVersion: '0.1', payload: {tsx: source, resolvedTokens: unresolved === 0, tokenNames: [...new Set(tokenNames(source))]}};
}
export default adaptPencil;
