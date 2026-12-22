function sourceText(input) {
  return typeof input === 'string' ? input : input?.input ?? '';
}

export function adaptPencil(input) {
  const source = sourceText(input);
  const lower = source.toLowerCase();
  if (!/export\s+default/.test(source) || !/\bfrom\s+["']react["']/.test(source)) {
    return {ok: false, code: 'invalid-pencil'};
  }
  const unsupported = [
    'react-native', 'figma:asset/', '@radix-ui', 'next/', 'classname',
    '--pencil-', 'mcp__pencil', 'mcp_response', 'node_tree', 'batch_get',
    'get_variables', 'get_style_guide', '.pen', '.fig', 'open-pencil export',
  ];
  if (unsupported.some(marker => lower.includes(marker))) {
    return {ok: false, code: 'unsupported-pencil-dependency'};
  }
  if (lower.includes('tailwind') && !/style\s*=/.test(source)) {
    return {ok: false, code: 'unsupported-pencil-surface'};
  }
  return {
    ok: true,
    source: 'pencil',
    formatVersion: '1',
    parserVersion: '0.1',
    payload: {tsx: source, resolvedTokens: true, tokenNames: []},
  };
}

export default adaptPencil;
