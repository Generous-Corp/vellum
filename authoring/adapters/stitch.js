function sourceText(input) {
  return typeof input === 'string' ? input : input?.input ?? '';
}

function scripts(source) {
  return [...source.matchAll(/<script\b[^>]*\bsrc\s*=\s*["']([^"']+)/gi)]
    .map(match => match[1]);
}

export function adaptStitch(input) {
  const source = sourceText(input);
  const lower = source.toLowerCase();
  if (!/export\s+default/.test(source) || !/\bfrom\s+["']react["']/.test(source)) {
    return {ok: false, code: 'invalid-stitch'};
  }
  if (source.includes('[V0_FILE]') || /next\/|@radix-ui|react-native|mcp__stitch|node_tree|screen_id/.test(lower)) {
    return {ok: false, code: 'unsupported-stitch-wrapper'};
  }
  if (/classname\s*=|tailwind|fetch\(|localstorage|document\.|window\./.test(lower)) {
    return {ok: false, code: 'unsupported-stitch-surface'};
  }
  const tokens = [...source.matchAll(/(?:surface-container|on-primary|[\w-]+):\s*["']?#[0-9a-f]{3,8}/gi)]
    .map(match => match[0].split(':')[0]);
  return {
    ok: true,
    source: 'stitch',
    formatVersion: '2025.04',
    parserVersion: '1.0',
    payload: {tsx: source, static: true, tailwind: false, scripts: scripts(source), tokens: [...new Set(tokens)]},
  };
}

export default adaptStitch;
