const scriptTag = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;

function sourceText(input) {
  return typeof input === 'string' ? input : input?.input ?? '';
}

function scriptTypes(source) {
  return [...source.matchAll(scriptTag)]
    .map(match => match[1].match(/\btype\s*=\s*["']([^"']+)["']/i)?.[1]?.trim().toLowerCase())
    .filter(Boolean);
}

export function adaptClaudeDesign(input) {
  const source = sourceText(input);
  const types = scriptTypes(source);
  if (!types.includes('__bundler/template')) {
    return {ok: false, code: 'invalid-claude-design'};
  }
  const root = source.match(/<([a-z][\w-]*)\b[^>]*id\s*=\s*["']root["']/i)?.[1] ?? 'div';
  return {
    ok: true,
    source: 'claude',
    formatVersion: '2024.10',
    parserVersion: '2.1',
    payload: {
      html: source,
      bundled: true,
      hasManifest: types.includes('__bundler/manifest'),
      rootTag: root,
      scriptTypes: types,
    },
  };
}

export default adaptClaudeDesign;
