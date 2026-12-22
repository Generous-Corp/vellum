function sourceText(input) { return typeof input === 'string' ? input : input?.input ?? ''; }
function scripts(source) { return [...source.matchAll(/<script\b[^>]*\bsrc\s*=\s*["']([^"']+)/gi)].map(match => match[1]); }
export function adaptStitch(input) {
  const source = sourceText(input);
  const tailwind = /cdn\.tailwindcss\.com\?plugins=forms,container-queries/i.test(source);
  if (!tailwind && !/data-stitch|stitch/i.test(source)) return {ok: false, code: 'invalid-stitch'};
  if (/\bnext\b|from\s+["']@radix-ui|tailwindcss\/init/i.test(source)) return {ok: false, code: 'unsupported-stitch-wrapper'};
  const tokens = [...source.matchAll(/(?:surface-container|on-primary|[\w-]+):\s*["']?#[0-9a-f]{3,8}/gi)].map(match => match[0].split(':')[0]);
  return {ok: true, source: 'stitch', formatVersion: '2025.04', parserVersion: '1.0', payload: {html: source, static: true, tailwind, scripts: scripts(source), tokens: [...new Set(tokens)]}};
}
export default adaptStitch;
